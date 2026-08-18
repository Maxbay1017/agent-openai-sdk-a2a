"""A2A AgentExecutor and the Remote Agent task lifecycle."""

from __future__ import annotations

import json
import logging
import unicodedata
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from google.protobuf.json_format import MessageToDict
from pydantic_core import from_json
from agents import Agent
from agents.sandbox import SandboxAgent

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import Message, Part, Role, Task, TaskState, TaskStatus

from app.a2a.artifacts import AgentArtifact, AgentExecutionResult, AgentInputRequest
from app.a2a.context_builder import (
    AISCHEDULE_METADATA_KEY,
    CLIENT_PROVIDED_CONTEXT_ID_KEY,
    CLIENT_PROVIDED_TASK_ID_KEY,
    REQUEST_METADATA_KEY,
)
from app.a2a.rest_context import STRICT_TASK_LIFECYCLE_KEY
from app.a2a.workspace import (
    WorkspacePathError,
    append_log,
    task_artifact_directory,
)
from app.agents.knowledge_response import build_knowledge_response_agent
from app.agents.output import KnowledgeAgentOutput
from app.agents.runtime import AgentRuntime

logger = logging.getLogger(__name__)

INPUT_PURPOSE_USER_INPUT = "user_input"
INPUT_PURPOSE_STAGE_REVIEW = "stage_review"

# Message-level marker for the Agent's chain-of-thought stream (contract 3.7).
MESSAGE_KIND_REASONING = "reasoning"


class KnowledgeAgentExecutor(AgentExecutor):
    """Bridge the Agents SDK runtime into A2A Task and Artifact events."""

    def __init__(
        self,
        runtime: AgentRuntime,
        *,
        workspace_root: Path,
        agent_name: str = "knowledge-agent",
        agent: SandboxAgent | Agent[Any] | None = None,
    ) -> None:
        self.runtime = runtime
        self.workspace_root = workspace_root
        self.agent_name = agent_name
        self.agent = (
            agent if agent is not None else build_knowledge_response_agent()
        )
        self._cancelled_tasks: set[str] = set()
        self._sealed_artifact_ids: dict[str, set[str]] = {}

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        task_id = context.task_id or ""
        if task_id:
            self._cancelled_tasks.add(task_id)

        if context.current_task is None:
            return

        updater = TaskUpdater(
            event_queue=event_queue,
            task_id=task_id,
            context_id=context.context_id or "",
        )
        await updater.cancel(message=self._status_message("Task 已取消。"))
        self._log(context.context_id, f"Task {task_id} canceled")

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        user_message = context.message
        if not user_message:
            logger.warning("Skipping execute: missing message")
            return

        ai_schedule = context.call_context.state.get(AISCHEDULE_METADATA_KEY) or {}
        request_metadata = context.call_context.state.get(REQUEST_METADATA_KEY) or {}
        if not ai_schedule:
            candidate = request_metadata.get("aiSchedule") or {}
            ai_schedule = candidate if isinstance(candidate, dict) else {}

        client_provided_task_id = bool(
            context.call_context.state.get(CLIENT_PROVIDED_TASK_ID_KEY, False)
        )
        client_provided_context_id = bool(
            context.call_context.state.get(CLIENT_PROVIDED_CONTEXT_ID_KEY, False)
        )

        strict_task_lifecycle = bool(
            context.call_context.state.get(STRICT_TASK_LIFECYCLE_KEY, False)
        )
        # The primary /<agent>/ endpoint always uses Task lifecycle. Legacy
        # mounts may still return Message-only responses for old clients.
        if (
            strict_task_lifecycle
            or ai_schedule
            or client_provided_task_id
            or client_provided_context_id
        ):
            await self._execute_as_task(
                context,
                event_queue,
                ai_schedule=ai_schedule,
                request_metadata=request_metadata,
            )
        else:
            await self._execute_as_message(context, event_queue)

    async def _execute_as_message(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        """Compatibility path for legacy Message-only clients."""

        task_id = context.task_id or ""
        run_id = context.context_id if context.context_id else uuid4().hex
        try:
            result = _coerce_execution_result(
                await self._run_agent(
                    context.get_user_input(),
                    run_id=run_id,
                    cancel_key=task_id,
                    context_id=context.context_id or run_id,
                )
            )
            if task_id in self._cancelled_tasks:
                return
            await event_queue.enqueue_event(
                Message(
                    role=Role.ROLE_AGENT,
                    message_id=uuid4().hex,
                    parts=[Part(text=result.text)],
                )
            )
        except Exception as exc:
            logger.exception("A2A message-only execute failed")
            if task_id not in self._cancelled_tasks:
                await event_queue.enqueue_event(
                    Message(
                        role=Role.ROLE_AGENT,
                        message_id=uuid4().hex,
                        parts=[Part(text=f"Agent failed: {exc}")],
                    )
                )
        finally:
            self._cancelled_tasks.discard(task_id)

    async def _execute_as_task(
        self,
        context: RequestContext,
        event_queue: EventQueue,
        *,
        ai_schedule: dict,
        request_metadata: dict,
    ) -> None:
        user_message = context.message
        task_id = context.task_id
        context_id = context.context_id

        if not user_message or not task_id or not context_id:
            logger.warning(
                "Skipping task execute: missing message/task_id/context_id "
                "(message=%s task_id=%s context_id=%s)",
                bool(user_message),
                task_id,
                context_id,
            )
            return

        is_new_task = context.current_task is None
        self._log(context_id, f"Task {task_id} {'created' if is_new_task else 'continued'}")
        if is_new_task:
            # The SDK has generated this id because the first request omitted
            # message.taskId.  It is deliberately not frontendTaskId.
            await event_queue.enqueue_event(
                Task(
                    id=task_id,
                    context_id=context_id,
                    status=TaskStatus(state=TaskState.TASK_STATE_SUBMITTED),
                    history=[user_message],
                )
            )

        updater = TaskUpdater(
            event_queue=event_queue,
            task_id=task_id,
            context_id=context_id,
        )
        await updater.start_work()
        self._log(context_id, f"Task {task_id} state=TASK_STATE_WORKING")

        execution_scope = ai_schedule.get("executionScope")
        data_part = _get_data_part_dict(user_message)
        continuation = data_part.get("continuation")

        try:
            if request_metadata.get("agentRegistryConnectivityCheck"):
                await updater.update_status(
                    TaskState.TASK_STATE_WORKING,
                    message=self._status_message("A2A connectivity check acknowledged."),
                )
                self._log(context_id, f"Task {task_id} remains open after connectivity check")
                return

            if execution_scope == "workflow_stage" and continuation == "accept":
                candidate_id = data_part.get("candidate_artifact_id")
                if not isinstance(candidate_id, str) or not candidate_id:
                    raise ValueError(
                        "continuation=accept requires candidate_artifact_id"
                    )
                if not self._task_has_sealed_artifact(
                    task_id,
                    artifact_id=candidate_id,
                    current_task=context.current_task,
                ):
                    raise ValueError(
                        "continuation=accept requires a previously sealed Artifact"
                    )
                await self._complete_task(
                    updater,
                    message=self._status_message("Stage Artifact 已通过审核。"),
                    current_task=context.current_task,
                )
                self._log(context_id, f"Task {task_id} completed after accepting {candidate_id}")
                return

            query = self._augment_query(
                context.get_user_input(), user_message=user_message, data_part=data_part
            )
            text_delta_sent = False

            async def forward_text_delta(delta: str) -> None:
                nonlocal text_delta_sent
                if not delta or task_id in self._cancelled_tasks:
                    return
                text_delta_sent = True
                await updater.update_status(
                    TaskState.TASK_STATE_WORKING,
                    message=self._status_message(delta),
                )

            async def forward_reasoning_delta(delta: str) -> None:
                if not delta or task_id in self._cancelled_tasks:
                    return
                await updater.update_status(
                    TaskState.TASK_STATE_WORKING,
                    message=self._status_message(
                        delta,
                        message_kind=MESSAGE_KIND_REASONING,
                    ),
                )

            result = _coerce_execution_result(
                await self._run_agent(
                    query,
                    run_id=task_id,
                    cancel_key=task_id,
                    context_id=context_id,
                    on_text_delta=forward_text_delta,
                    on_reasoning_delta=forward_reasoning_delta,
                )
            )
            if task_id in self._cancelled_tasks:
                return

            # Structured output is authoritative, but retain a deterministic
            # protocol fallback for models that put a user-facing question in
            # ``text`` and forget to populate ``input_request``. A terminal
            # question means the Agent is waiting for the user's answer, not
            # merely publishing progress.
            if (
                result.input_request is None
                and not result.artifacts
                and _ends_with_user_question(result.text)
            ):
                result = AgentExecutionResult(
                    text=result.text,
                    input_request=AgentInputRequest(prompt=result.text),
                )

            artifacts = result.artifacts

            if result.input_request is not None and artifacts:
                raise ValueError(
                    "AgentExecutionResult cannot request input and report artifacts together"
                )

            artifact_stored = False
            if artifacts:
                await self._report_artifact(
                    updater,
                    artifacts=artifacts,
                    ai_schedule=ai_schedule,
                    user_message=user_message,
                    context_id=context_id,
                )
                artifact_stored = True

            if result.input_request is not None:
                if not result.input_request.prompt.strip():
                    raise ValueError("Agent input request prompt must not be empty")
                await self.requires_input(
                    updater,
                    prompt=result.input_request.prompt,
                    purpose=result.input_request.purpose,
                )
                self._log(context_id, f"Task {task_id} state=TASK_STATE_INPUT_REQUIRED")
            elif execution_scope == "workflow_stage" and artifact_stored:
                workflow_stage = ai_schedule.get("workflowStage") or "stage"
                await self.requires_input(
                    updater,
                    prompt=f"{workflow_stage} Stage Artifact 已生成，请审核！",
                    purpose=INPUT_PURPOSE_STAGE_REVIEW,
                )
                self._log(context_id, f"Task {task_id} state=TASK_STATE_INPUT_REQUIRED")
            elif artifact_stored:
                await self._complete_task(
                    updater,
                    message=self._status_message(result.text),
                )
                self._log(context_id, f"Task {task_id} state=TASK_STATE_COMPLETED")
            else:
                if not text_delta_sent:
                    await updater.update_status(
                        TaskState.TASK_STATE_WORKING,
                        message=self._status_message(result.text),
                    )
                self._log(
                    context_id,
                    f"Task {task_id} remains TASK_STATE_WORKING without Artifact; SSE stays open",
                )
        except Exception as exc:
            logger.exception("A2A execute failed for task %s", task_id)
            self._log(context_id, f"Task {task_id} state=TASK_STATE_FAILED: {exc}")
            if task_id not in self._cancelled_tasks:
                await updater.failed(message=self._status_message(f"Agent failed: {exc}"))
        finally:
            self._cancelled_tasks.discard(task_id)

    async def _report_artifact(
        self,
        updater: TaskUpdater,
        *,
        artifacts: tuple[AgentArtifact, ...],
        ai_schedule: dict,
        user_message: Message,
        context_id: str,
    ) -> str:
        """Persist explicitly produced artifacts and emit one sealed update."""

        artifact_output_dir = ai_schedule.get("artifactOutputDirectory")
        if not isinstance(artifact_output_dir, str) or not artifact_output_dir.strip():
            raise WorkspacePathError(
                "Agent produced an artifact but artifactOutputDirectory is missing"
            )

        logical_task_dir, local_task_dir = task_artifact_directory(
            artifact_output_dir,
            task_id=updater.task_id,
            workspace_root=self.workspace_root,
            context_id=context_id,
        )
        local_task_dir.mkdir(parents=True, exist_ok=True)

        artifact_id = uuid4().hex
        parts: list[Part] = []
        for artifact in artifacts:
            logical_file, local_file = _next_artifact_file(
                logical_task_dir,
                local_task_dir,
                artifact.filename,
            )
            _write_artifact(local_file, artifact)
            parts.append(Part(url=logical_file, media_type=artifact.media_type))

        artifact_metadata = None
        data_part = _get_data_part_dict(user_message)
        candidate_id = data_part.get("candidate_artifact_id")
        if data_part.get("continuation") == "revision" and candidate_id:
            artifact_metadata = {
                "aiSchedule": {"supersedesArtifactId": candidate_id}
            }

        await updater.add_artifact(
            parts=parts,
            artifact_id=artifact_id,
            metadata=artifact_metadata,
            append=False,
            last_chunk=True,
        )
        self._sealed_artifact_ids.setdefault(updater.task_id, set()).add(artifact_id)
        return artifact_id

    async def _complete_task(
        self,
        updater: TaskUpdater,
        *,
        message: Message | None = None,
        current_task: Task | None = None,
    ) -> None:
        if not self._task_has_sealed_artifact(
            updater.task_id,
            current_task=current_task,
        ):
            raise ValueError(
                "TASK_STATE_COMPLETED requires at least one sealed Artifact"
            )
        await updater.complete(message=message)

    def _task_has_sealed_artifact(
        self,
        task_id: str,
        *,
        artifact_id: str | None = None,
        current_task: Task | None = None,
    ) -> bool:
        sealed_ids = self._sealed_artifact_ids.get(task_id, set())
        artifacts = getattr(current_task, "artifacts", None) or ()
        if artifact_id is None:
            return bool(sealed_ids or artifacts)
        if artifact_id in sealed_ids:
            return True
        # InMemoryTaskStore and this executor share a lifecycle. This fallback
        # also supports a future persistent store restored after process state.
        return any(
            getattr(artifact, "artifact_id", None) == artifact_id
            for artifact in artifacts
        )

    async def requires_input(
        self,
        updater: TaskUpdater,
        *,
        prompt: str,
        purpose: str = INPUT_PURPOSE_USER_INPUT,
    ) -> None:
        if purpose not in {INPUT_PURPOSE_USER_INPUT, INPUT_PURPOSE_STAGE_REVIEW}:
            raise ValueError(f"Unsupported inputPurpose: {purpose}")
        await updater.update_status(
            TaskState.TASK_STATE_INPUT_REQUIRED,
            message=self._status_message(prompt),
            metadata={"aiSchedule": {"inputPurpose": purpose}},
        )

    def _augment_query(
        self,
        query: str,
        *,
        user_message: Message,
        data_part: dict,
    ) -> str:
        sections = [query] if query else []

        urls = [part.url for part in user_message.parts if part.HasField("url")]
        if urls:
            sections.append("输入文件 URL（请按约定读取，不要将其当作产物）：\n" + "\n".join(f"- {url}" for url in urls))

        workflow_task = data_part.get("workflow_task")
        if isinstance(workflow_task, dict):
            sections.append(
                "Workflow Task：\n"
                + json.dumps(workflow_task, ensure_ascii=False, indent=2)
            )

        input_artifacts = data_part.get("input_artifacts")
        if isinstance(input_artifacts, list):
            lines: list[str] = []
            for artifact in input_artifacts:
                if not isinstance(artifact, dict) or not artifact.get("artifact_id"):
                    continue
                payload = artifact.get("artifact_payload")
                url = payload.get("url") if isinstance(payload, dict) else None
                lines.append(
                    f"- {artifact['artifact_id']}" + (f" ({url})" if url else "")
                )
            if lines:
                sections.append("已验收的上游 Stage Artifact（input_artifacts）：\n" + "\n".join(lines))

        return "\n\n".join(sections)

    def _status_message(
        self,
        text: str,
        *,
        message_kind: str | None = None,
    ) -> Message:
        # Do not use TaskUpdater.new_agent_message here: the SDK helper adds
        # taskId/contextId inside Message, while the contract keeps those only
        # on the outer statusUpdate.
        metadata = None
        if message_kind:
            metadata = {"aiSchedule": {"messageKind": message_kind}}
        return Message(
            role=Role.ROLE_AGENT,
            message_id=uuid4().hex,
            parts=[Part(text=text)],
            metadata=metadata,
        )

    def _log(self, context_id: str | None, message: str) -> None:
        if not context_id:
            return
        try:
            append_log(
                workspace_root=self.workspace_root,
                context_id=context_id,
                agent_name=self.agent_name,
                message=message,
            )
        except Exception:
            logger.warning("Unable to append A2A log", exc_info=True)

    async def _run_agent(
        self,
        query: str,
        *,
        run_id: str,
        cancel_key: str,
        context_id: str,
        on_text_delta: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> AgentExecutionResult | str:
        async with self.runtime.context_sandbox_run_config(
            self.agent,
            context_id=context_id,
            run_id=run_id,
        ) as run_config:
            streamed = self.runtime.run_streamed(
                self.agent,
                query,
                run_id=run_id,
                run_config=run_config,
            )

            chunks: list[str] = []
            emitted_text = ""
            # Contract 3.7: the model's chain-of-thought is forwarded as
            # reasoning-marked status messages. Dedup bookkeeping makes the
            # same content stream correctly across providers that emit
            # deltas, completed items, or both.
            reasoning_seen_ids: set[str] = set()
            # Summary dedup is per (item, part): deltas and the completed
            # part carry the same content, so whichever arrives first wins.
            summary_delta_keys: set[tuple[str, int]] = set()
            summary_full_keys: set[tuple[str, int]] = set()
            reasoning_content_seen = False

            async def emit_reasoning(text: str) -> None:
                if on_reasoning_delta is not None:
                    await on_reasoning_delta(text)

            async def emit_completed_reasoning_item(item: Any) -> None:
                nonlocal reasoning_content_seen
                item_id = getattr(item, "id", "")
                if not item_id or item_id in reasoning_seen_ids:
                    return
                content_text = _reasoning_entries_text(
                    getattr(item, "content", None)
                )
                if content_text:
                    reasoning_seen_ids.add(item_id)
                    reasoning_content_seen = True
                    await emit_reasoning(content_text)
                    return
                # Summaries are only the fallback: a condensed CoT must not
                # duplicate the full reasoning content already streamed.
                if reasoning_content_seen:
                    return
                summary_text = _reasoning_entries_text(
                    getattr(item, "summary", None)
                )
                if summary_text:
                    await emit_reasoning(summary_text)

            async for event in streamed.stream_events():
                if cancel_key in self._cancelled_tasks:
                    break
                if event.type == "raw_response_event":
                    data = event.data
                    raw_type = getattr(data, "type", None)

                    if raw_type == "response.output_text.delta":
                        delta = getattr(data, "delta", None)
                        if not delta:
                            continue
                        chunks.append(delta)
                        partial_text = _extract_streamed_output_text("".join(chunks))
                        if (
                            on_text_delta is not None
                            and partial_text is not None
                            and partial_text.startswith(emitted_text)
                            and len(partial_text) > len(emitted_text)
                        ):
                            await on_text_delta(partial_text[len(emitted_text) :])
                            emitted_text = partial_text
                        continue

                    if raw_type == "response.reasoning_text.delta":
                        item_id = getattr(data, "item_id", "")
                        delta = getattr(data, "delta", None)
                        if delta and item_id not in reasoning_seen_ids:
                            reasoning_seen_ids.add(item_id)
                            reasoning_content_seen = True
                            await emit_reasoning(delta)
                        continue

                    if raw_type == "response.reasoning_text.done":
                        item_id = getattr(data, "item_id", "")
                        text = getattr(data, "text", None)
                        if text and item_id and item_id not in reasoning_seen_ids:
                            reasoning_seen_ids.add(item_id)
                            reasoning_content_seen = True
                            await emit_reasoning(text)
                        continue

                    if raw_type == "response.reasoning_summary_text.delta":
                        key = (
                            getattr(data, "item_id", ""),
                            getattr(data, "summary_index", 0),
                        )
                        delta = getattr(data, "delta", None)
                        if (
                            delta
                            and not reasoning_content_seen
                            and key not in summary_full_keys
                        ):
                            summary_delta_keys.add(key)
                            await emit_reasoning(delta)
                        continue

                    if raw_type == "response.reasoning_summary_text.done":
                        key = (
                            getattr(data, "item_id", ""),
                            getattr(data, "summary_index", 0),
                        )
                        text = getattr(data, "text", None)
                        if (
                            text
                            and not reasoning_content_seen
                            and key not in summary_delta_keys
                            and key not in summary_full_keys
                        ):
                            summary_full_keys.add(key)
                            await emit_reasoning(text)
                        continue

                    if raw_type == "response.reasoning_summary_part.added":
                        part = getattr(data, "part", None)
                        key = (
                            getattr(data, "item_id", ""),
                            getattr(data, "summary_index", 0),
                        )
                        text = getattr(part, "text", None)
                        if (
                            text
                            and not reasoning_content_seen
                            and key not in summary_delta_keys
                            and key not in summary_full_keys
                        ):
                            summary_full_keys.add(key)
                            await emit_reasoning(text)
                        continue

                    if raw_type == "response.reasoning_summary_part.done":
                        part = getattr(data, "part", None)
                        key = (
                            getattr(data, "item_id", ""),
                            getattr(data, "summary_index", 0),
                        )
                        text = getattr(part, "text", None)
                        if (
                            text
                            and not reasoning_content_seen
                            and key not in summary_delta_keys
                            and key not in summary_full_keys
                        ):
                            summary_full_keys.add(key)
                            await emit_reasoning(text)
                        continue

                    if raw_type == "response.output_item.added":
                        item = getattr(data, "item", None)
                        if getattr(item, "type", None) == "reasoning":
                            await emit_completed_reasoning_item(item)
                        continue
                    continue

                if (
                    event.type == "run_item_stream_event"
                    and event.name == "reasoning_item_created"
                ):
                    await emit_completed_reasoning_item(
                        getattr(event.item, "raw_item", None)
                    )

            final = streamed.final_output
            if isinstance(final, KnowledgeAgentOutput):
                if (
                    on_text_delta is not None
                    and final.text.startswith(emitted_text)
                    and len(final.text) > len(emitted_text)
                ):
                    await on_text_delta(final.text[len(emitted_text) :])
                live_session = (
                    run_config.sandbox.session
                    if run_config.sandbox is not None
                    else None
                )
                artifact_contents = (
                    await self.runtime.read_sandbox_artifacts(
                        run_id,
                        [artifact.path for artifact in final.artifacts],
                        sandbox_session=live_session,
                    )
                    if final.artifacts
                    else {}
                )
                artifacts = tuple(
                    AgentArtifact(
                        content=artifact_contents[artifact.path],
                        filename=artifact.filename
                        or PurePosixPath(artifact.path).name,
                        media_type=artifact.media_type,
                    )
                    for artifact in final.artifacts
                )
                input_request = (
                    AgentInputRequest(prompt=final.input_request.prompt)
                    if final.input_request is not None
                    else None
                )
                return AgentExecutionResult(
                    text=final.text,
                    artifacts=artifacts,
                    input_request=input_request,
                )
            if chunks:
                return "".join(chunks)
            if isinstance(final, str):
                return final
            if final is not None:
                return str(final)
            return ""


def _coerce_execution_result(value: AgentExecutionResult | str) -> AgentExecutionResult:
    if isinstance(value, AgentExecutionResult):
        return value
    return AgentExecutionResult(text=value if isinstance(value, str) else str(value))


def _ends_with_user_question(text: str) -> bool:
    """Return whether the final meaningful character asks for user input."""

    remaining = text.rstrip()
    while remaining:
        final = remaining[-1]
        if final in {"?", "？"}:
            return True
        if (
            final.isspace()
            or unicodedata.category(final) in {"Cf", "Sk", "So"}
            or final in "\"'”’」』】）》}]*_`~"
        ):
            remaining = remaining[:-1].rstrip()
            continue
        return False
    return False


def _extract_streamed_output_text(raw_output: str) -> str | None:
    """Extract the growing ``text`` field from structured output JSON."""

    stripped = raw_output.lstrip()
    if not stripped:
        return ""
    if not stripped.startswith(("{", "[")):
        return raw_output
    try:
        partial = from_json(raw_output, allow_partial="trailing-strings")
    except ValueError:
        return None
    if not isinstance(partial, dict):
        return None
    text = partial.get("text")
    return text if isinstance(text, str) else None


def _reasoning_entries_text(entries: Any) -> str:
    """Join reasoning ``content``/``summary`` entries into one text or ''."""

    if not entries:
        return ""
    texts: list[str] = []
    for entry in entries:
        text = getattr(entry, "text", None)
        if isinstance(text, str) and text:
            texts.append(text)
    return "\n".join(texts)


def _next_artifact_file(
    logical_task_dir: str,
    local_task_dir: Path,
    filename: str,
) -> tuple[str, Path]:
    normalized = filename.replace("\\", "/")
    parts = PurePosixPath(normalized).parts
    if (
        not parts
        or any(part in {"", ".", ".."} for part in parts)
        or normalized.startswith("/")
        or ":" in parts[0]
    ):
        raise WorkspacePathError("Artifact filename must be relative to the Task directory")

    relative = Path(*parts)
    candidate = local_task_dir / relative
    stem = candidate.stem
    suffix = candidate.suffix
    counter = 1
    while candidate.exists():
        counter += 1
        candidate = candidate.with_name(f"{stem}-{counter}{suffix}")
    logical_name = candidate.relative_to(local_task_dir).as_posix()
    return f"{logical_task_dir}/{logical_name}", candidate


def _write_artifact(path: Path, artifact: AgentArtifact) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(artifact.content, bytes):
        with path.open("xb") as stream:
            stream.write(artifact.content)
        return
    if isinstance(artifact.content, str):
        with path.open("x", encoding="utf-8") as stream:
            stream.write(artifact.content)
        return
    with path.open("x", encoding="utf-8") as stream:
        stream.write(
            json.dumps(artifact.content, ensure_ascii=False, indent=2, default=str)
        )


def _get_data_part_dict(message: Message) -> dict:
    """Merge Data Parts into one plain dictionary."""

    merged: dict = {}
    for part in message.parts:
        if part.HasField("data"):
            value = MessageToDict(part.data)
            if isinstance(value, dict):
                merged.update(value)
    return merged
