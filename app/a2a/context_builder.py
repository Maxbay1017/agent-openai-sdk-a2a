"""RequestContext builder for the protocol's server-owned Task IDs."""

from __future__ import annotations

from google.protobuf.json_format import MessageToDict

from a2a.server.agent_execution import RequestContext
from a2a.server.agent_execution.simple_request_context_builder import (
    SimpleRequestContextBuilder,
)
from a2a.server.context import ServerCallContext
from a2a.types.a2a_pb2 import Role, SendMessageRequest, Task, TaskState
from a2a.utils.errors import InvalidParamsError

from app.a2a.rest_context import STRICT_TASK_LIFECYCLE_KEY
from app.a2a.workspace import WorkspacePathError, validate_workspace_segment

# Keys stored on ServerCallContext.state for the executor.
CLIENT_PROVIDED_TASK_ID_KEY = "client_provided_task_id"
CLIENT_PROVIDED_CONTEXT_ID_KEY = "client_provided_context_id"
AISCHEDULE_METADATA_KEY = "ai_schedule_metadata"
REQUEST_METADATA_KEY = "request_metadata"

EXECUTION_SCOPE_DIRECT = "standalone_remote_delegation"
EXECUTION_SCOPE_WORKFLOW = "workflow_stage"
ALLOWED_CONTINUATIONS = {"user_input", "accept", "revision"}
FORBIDDEN_DATA_FIELDS = {"file_dir", "input_artifact_ids"}


def extract_ai_schedule_metadata(
    params: SendMessageRequest | None,
) -> dict:
    """Return the ``metadata.aiSchedule`` object of a SendMessageRequest.

    The contract (docs/a2a-minimal-api-contract.zh - 初稿1.2.md) puts the business
    extension fields (artifactOutputDirectory, executionScope, ...) under
    ``metadata.aiSchedule``; ``metadata`` itself is a protobuf Struct so the
    nested object survives JSON parsing untouched.
    """
    if params is None:
        return {}
    metadata = MessageToDict(params.metadata)
    ai_schedule = metadata.get("aiSchedule") or {}
    if not isinstance(ai_schedule, dict):
        ai_schedule = {}

    # The availability probe repeats this field at metadata's top level.  It
    # remains a compatibility input, while the canonical location is still
    # metadata.aiSchedule.artifactOutputDirectory.
    if (
        "artifactOutputDirectory" not in ai_schedule
        and isinstance(metadata.get("artifactOutputDirectory"), str)
    ):
        ai_schedule = {
            **ai_schedule,
            "artifactOutputDirectory": metadata["artifactOutputDirectory"],
        }
    return ai_schedule


class ClientIdTrackingRequestContextBuilder(SimpleRequestContextBuilder):
    """Remember whether task_id / context_id came from the client before SDK fills defaults.

    The SDK generates a server-owned Task ID when the first message omits
    ``message.taskId``.  Frontend task identifiers are intentionally ignored.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._workflow_attempt_ids: dict[str, str] = {}

    async def build(
        self,
        context: ServerCallContext,
        params: SendMessageRequest | None = None,
        task_id: str | None = None,
        context_id: str | None = None,
        task: Task | None = None,
    ) -> RequestContext:
        metadata = MessageToDict(params.metadata) if params is not None else {}
        strict_task_lifecycle = bool(
            context.state.get(STRICT_TASK_LIFECYCLE_KEY, False)
        )
        # DefaultRequestHandlerV2 deliberately passes ``task=None`` here even for
        # continuations; its ActiveTask loads the Task separately.  Strict
        # protocol validation still needs the persisted state, so obtain a
        # read-only snapshot without changing what is handed to the SDK builder.
        validation_task = task
        if validation_task is None and task_id and self._task_store is not None:
            validation_task = await self._task_store.get(task_id, context)
        workflow_attempt_id = None
        if strict_task_lifecycle:
            workflow_attempt_id = _validate_strict_request(
                params,
                task=validation_task,
                task_id=task_id,
                metadata=metadata,
                known_workflow_attempt_ids=self._workflow_attempt_ids,
                current_message_already_in_history=task is not None,
            )

        context.state[CLIENT_PROVIDED_TASK_ID_KEY] = bool(task_id)
        context.state[CLIENT_PROVIDED_CONTEXT_ID_KEY] = bool(context_id)
        context.state[AISCHEDULE_METADATA_KEY] = extract_ai_schedule_metadata(params)
        context.state[REQUEST_METADATA_KEY] = metadata

        request_context = await super().build(
            context=context,
            params=params,
            task_id=task_id,
            context_id=context_id,
            task=task,
        )
        if workflow_attempt_id:
            self._workflow_attempt_ids[request_context.task_id] = workflow_attempt_id
        return request_context


def _validate_strict_request(
    params: SendMessageRequest | None,
    *,
    task: Task | None,
    task_id: str | None,
    metadata: dict,
    known_workflow_attempt_ids: dict[str, str],
    current_message_already_in_history: bool,
) -> str | None:
    if params is None:
        raise InvalidParamsError(message="A2A request body is required")

    message = params.message
    if not message.message_id:
        raise InvalidParamsError(message="message.messageId is required")
    if not message.context_id:
        raise InvalidParamsError(message="message.contextId is required")
    try:
        validate_workspace_segment(message.context_id, name="contextId")
    except WorkspacePathError as exc:
        raise InvalidParamsError(message=str(exc)) from exc
    if message.role != Role.ROLE_USER:
        raise InvalidParamsError(message="message.role must be ROLE_USER")
    if not message.parts:
        raise InvalidParamsError(message="message.parts must not be empty")

    if task is not None:
        if task.context_id != message.context_id:
            raise InvalidParamsError(
                message="message.contextId does not match the existing Task"
            )
        occurrences = sum(
            1 for item in task.history if item.message_id == message.message_id
        )
        allowed_occurrences = 1 if current_message_already_in_history else 0
        if occurrences > allowed_occurrences:
            raise InvalidParamsError(
                message="message.messageId must be new for every continuation"
            )

    raw_ai_schedule = metadata.get("aiSchedule")
    if raw_ai_schedule is not None and not isinstance(raw_ai_schedule, dict):
        raise InvalidParamsError(message="metadata.aiSchedule must be an object")
    ai_schedule = raw_ai_schedule or {}
    execution_scope = ai_schedule.get("executionScope")
    is_registry_probe = bool(metadata.get("agentRegistryConnectivityCheck"))
    is_availability_test = bool(metadata.get("agentRegistryAvailabilityTest"))
    if execution_scope is not None and execution_scope not in {
        EXECUTION_SCOPE_DIRECT,
        EXECUTION_SCOPE_WORKFLOW,
    }:
        raise InvalidParamsError(message="Unsupported aiSchedule.executionScope")
    if (
        execution_scope is None
        and not is_registry_probe
        and not is_availability_test
    ):
        raise InvalidParamsError(
            message="metadata.aiSchedule.executionScope is required"
        )

    data = _merge_data_parts(message)
    forbidden = sorted(FORBIDDEN_DATA_FIELDS.intersection(data))
    if forbidden:
        raise InvalidParamsError(
            message=f"Unsupported Data Part fields: {', '.join(forbidden)}"
        )
    _validate_input_artifacts(data, execution_scope=execution_scope)

    continuation = data.get("continuation")
    if continuation is not None and continuation not in ALLOWED_CONTINUATIONS:
        raise InvalidParamsError(message="Unsupported continuation value")

    if execution_scope == EXECUTION_SCOPE_WORKFLOW:
        return _validate_workflow_request(
            message=message,
            task=task,
            task_id=task_id,
            ai_schedule=ai_schedule,
            data=data,
            continuation=continuation,
            known_workflow_attempt_ids=known_workflow_attempt_ids,
        )

    if continuation not in {None, "user_input"}:
        raise InvalidParamsError(
            message="Direct Tasks only support continuation=user_input"
        )
    if continuation == "user_input" and not _has_nonempty_text(message):
        raise InvalidParamsError(
            message="continuation=user_input requires a non-empty Text Part"
        )
    return None


def _validate_workflow_request(
    *,
    message,
    task: Task | None,
    task_id: str | None,
    ai_schedule: dict,
    data: dict,
    continuation: object,
    known_workflow_attempt_ids: dict[str, str],
) -> str:
    workflow_stage = ai_schedule.get("workflowStage")
    stage_attempt_id = ai_schedule.get("stageAttemptId")
    if not isinstance(workflow_stage, str) or not workflow_stage.strip():
        raise InvalidParamsError(message="aiSchedule.workflowStage is required")
    if not isinstance(stage_attempt_id, str) or not stage_attempt_id.strip():
        raise InvalidParamsError(message="aiSchedule.stageAttemptId is required")

    if task is None:
        if continuation is not None:
            raise InvalidParamsError(
                message="A new Workflow Stage must not include continuation"
            )
        _validate_workflow_task(data.get("workflow_task"))
        return stage_attempt_id

    if continuation not in ALLOWED_CONTINUATIONS:
        raise InvalidParamsError(
            message="A Workflow continuation must declare continuation"
        )
    task_metadata = MessageToDict(task.metadata)
    input_purpose = (task_metadata.get("aiSchedule") or {}).get("inputPurpose")
    previous_attempt_id = known_workflow_attempt_ids.get(task_id or "")
    if continuation == "user_input":
        if not _has_nonempty_text(message):
            raise InvalidParamsError(
                message="continuation=user_input requires a non-empty Text Part"
            )
        if (
            task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
            and input_purpose != "user_input"
        ):
            raise InvalidParamsError(
                message="continuation=user_input requires inputPurpose=user_input"
            )
        return stage_attempt_id

    if task.status.state != TaskState.TASK_STATE_INPUT_REQUIRED:
        raise InvalidParamsError(
            message="Stage review continuation requires TASK_STATE_INPUT_REQUIRED"
        )
    if input_purpose != "stage_review":
        raise InvalidParamsError(
            message="Stage review continuation requires inputPurpose=stage_review"
        )

    candidate_id = data.get("candidate_artifact_id")
    if not isinstance(candidate_id, str) or not candidate_id:
        raise InvalidParamsError(
            message=f"continuation={continuation} requires candidate_artifact_id"
        )
    artifact_ids = {artifact.artifact_id for artifact in task.artifacts}
    if candidate_id not in artifact_ids:
        raise InvalidParamsError(
            message="candidate_artifact_id is not a reported Task Artifact"
        )

    if continuation == "revision":
        revision = data.get("revision")
        if not isinstance(revision, dict):
            raise InvalidParamsError(message="continuation=revision requires revision")
        feedback = revision.get("feedback")
        source_id = revision.get("source_artifact_id")
        if not isinstance(feedback, str) or not feedback.strip():
            raise InvalidParamsError(message="revision.feedback is required")
        if source_id != candidate_id:
            raise InvalidParamsError(
                message="revision.source_artifact_id must match candidate_artifact_id"
            )
        if previous_attempt_id == stage_attempt_id:
            raise InvalidParamsError(
                message="A revision requires a new aiSchedule.stageAttemptId"
            )
    elif previous_attempt_id and previous_attempt_id != stage_attempt_id:
        raise InvalidParamsError(
            message="continuation=accept must use the current aiSchedule.stageAttemptId"
        )
    return stage_attempt_id


def _validate_workflow_task(value: object) -> None:
    if not isinstance(value, dict):
        raise InvalidParamsError(message="workflow_task is required")
    for field in ("objective", "task_summary"):
        if not isinstance(value.get(field), str) or not value[field].strip():
            raise InvalidParamsError(message=f"workflow_task.{field} is required")
    for field in ("constraints", "acceptance_criteria"):
        if not isinstance(value.get(field), list):
            raise InvalidParamsError(message=f"workflow_task.{field} must be an array")


def _validate_input_artifacts(data: dict, *, execution_scope: object) -> None:
    if "input_artifacts" not in data:
        return
    if execution_scope != EXECUTION_SCOPE_WORKFLOW:
        raise InvalidParamsError(
            message="input_artifacts is only valid for Workflow Stages"
        )
    artifacts = data["input_artifacts"]
    if not isinstance(artifacts, list) or not artifacts:
        raise InvalidParamsError(
            message="input_artifacts must be omitted when there are no artifacts"
        )
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            raise InvalidParamsError(message="Each input_artifact must be an object")
        artifact_id = artifact.get("artifact_id")
        payload = artifact.get("artifact_payload")
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            raise InvalidParamsError(message="input_artifact.artifact_id is required")
        url = payload.get("url") if isinstance(payload, dict) else None
        if not isinstance(url, str) or not url.strip():
            raise InvalidParamsError(
                message="input_artifact.artifact_payload.url is required"
            )


def _has_nonempty_text(message) -> bool:
    return any(
        part.text.strip()
        for part in message.parts
        if part.HasField("text")
    )


def _merge_data_parts(message) -> dict:
    merged: dict = {}
    for part in message.parts:
        if not part.HasField("data"):
            continue
        value = MessageToDict(part.data)
        if isinstance(value, dict):
            merged.update(value)
    return merged
