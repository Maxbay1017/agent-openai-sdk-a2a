"""Executable tests for the A2A 1.0 Remote Agent contract."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.a2a.artifacts import AgentArtifact, AgentExecutionResult, AgentInputRequest
from app.a2a.executor import (
    KnowledgeAgentExecutor,
    _extract_streamed_output_text,
    _reasoning_entries_text,
)
from app.agents.knowledge_response import build_knowledge_response_agent
from app.a2a.setup import build_a2a_handler, mount_a2a_routes
from app.api.routes.log import router as log_router
from app.config import Settings
from app.service.logs import AgentLogService

PUBLIC_BASE_URL = "http://10.64.106.5:8024"
AGENT_NAME = "knowledge-extractor"


def make_settings(tmp_path: Path, *, agent_name: str = AGENT_NAME) -> Settings:
    return Settings(
        openai_base_url="http://localhost:1/v1",
        openai_api_key="test-key",
        openai_model="test-model",
        a2a_public_base_url=PUBLIC_BASE_URL,
        a2a_agent_name=agent_name,
        a2a_workspace_root=tmp_path,
    )


async def _fake_text(
    self, query: str, *, run_id: str, cancel_key: str, **_kwargs: Any
) -> str:
    return f"result for: {query}"


async def _fake_artifact(
    self, query: str, *, run_id: str, cancel_key: str, **_kwargs: Any
):
    return AgentExecutionResult(
        text=f"result for: {query}",
        artifacts=(
            AgentArtifact(
                content={"answer": "artifact output", "query": query},
                filename="result.json",
            ),
        ),
    )


def test_knowledge_agent_reasoning_effort_config():
    default_agent = build_knowledge_response_agent()
    assert default_agent.model_settings.reasoning.effort == "none"

    thinking_agent = build_knowledge_response_agent(reasoning_effort="high")
    assert thinking_agent.model_settings.reasoning.effort == "high"


def test_knowledge_agent_without_sandbox_builds_plain_agent():
    from agents.sandbox import SandboxAgent

    sandbox_agent = build_knowledge_response_agent()
    assert isinstance(sandbox_agent, SandboxAgent)

    plain_agent = build_knowledge_response_agent(sandbox=False)
    assert not isinstance(plain_agent, SandboxAgent)
    assert plain_agent.output_type.__name__ == "KnowledgeAgentOutput"


async def _fake_input_request(
    self, query: str, *, run_id: str, cancel_key: str, **_kwargs: Any
):
    return AgentExecutionResult(
        text="",
        input_request=AgentInputRequest(prompt="请补充要分析的模块范围。"),
    )


@pytest.fixture
def a2a_app(tmp_path: Path):
    settings = make_settings(tmp_path)
    handler, card = build_a2a_handler(object(), settings=settings)
    handler.agent_executor._run_agent = _fake_text.__get__(handler.agent_executor)
    app = FastAPI()
    mount_a2a_routes(
        app,
        handler,
        card,
        agent_name=AGENT_NAME,
        settings=settings,
    )
    return app, handler, settings


@pytest.fixture
def app(a2a_app):
    return a2a_app[0]


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def parse_sse(text: str) -> list[dict[str, Any]]:
    return [
        json.loads(line[6:])
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


def frame_states(frames: list[dict[str, Any]]) -> list[str]:
    states: list[str] = []
    for frame in frames:
        if "task" in frame:
            states.append(frame["task"]["status"]["state"])
        elif "statusUpdate" in frame:
            states.append(frame["statusUpdate"]["status"]["state"])
    return states


async def wait_for_task_id(client) -> str:
    for _ in range(50):
        await asyncio.sleep(0.02)
        tasks = (await client.get(f"/{AGENT_NAME}/tasks")).json().get("tasks", [])
        if tasks:
            return tasks[0]["id"]
    raise AssertionError("Task was not created")


async def wait_for_task_status_message(client, task_id: str) -> dict[str, Any]:
    for _ in range(50):
        task = (await client.get(f"/{AGENT_NAME}/tasks/{task_id}")).json()
        if task.get("status", {}).get("message", {}).get("parts"):
            return task
        await asyncio.sleep(0.02)
    raise AssertionError("Task did not publish a status message")


async def wait_for_task_message_text(
    client, task_id: str, expected_text: str
) -> dict[str, Any]:
    for _ in range(50):
        task = (await client.get(f"/{AGENT_NAME}/tasks/{task_id}")).json()
        parts = task.get("status", {}).get("message", {}).get("parts", [])
        if any(part.get("text") == expected_text for part in parts):
            return task
        await asyncio.sleep(0.02)
    raise AssertionError(f"Task did not stream expected text delta: {expected_text!r}")


def assert_consistent_task(frames: list[dict[str, Any]], task_id: str, context_id: str):
    for frame in frames:
        event = frame.get("task") or frame.get("statusUpdate") or frame.get("artifactUpdate")
        assert event["id" if "task" in frame else "taskId"] == task_id
        assert event["contextId"] == context_id


def direct_request(*, context_id: str, with_artifact_dir: bool = True) -> dict[str, Any]:
    ai_schedule: dict[str, Any] = {"executionScope": "standalone_remote_delegation"}
    if with_artifact_dir:
        ai_schedule["artifactOutputDirectory"] = (
            f"workspace/{context_id}/artifact/{AGENT_NAME}"
        )
    return {
        "message": {
            "messageId": f"message-{context_id}",
            "contextId": context_id,
            "role": "ROLE_USER",
            "parts": [{"text": "处理这个任务"}],
        },
        "metadata": {"aiSchedule": ai_schedule},
    }


def workflow_request(context_id: str = "context-coder-001") -> dict[str, Any]:
    return {
        "message": {
            "messageId": "message-workflow-001",
            "contextId": context_id,
            "role": "ROLE_USER",
            "parts": [
                {"text": "执行 analyzer Stage，并返回结构化 Stage Artifact。"},
                {
                    "data": {
                        "workflow_task": {
                            "objective": "完成项目代码分析",
                            "task_summary": "扫描项目并形成分析结果",
                            "constraints": [],
                            "acceptance_criteria": [],
                        }
                    },
                    "mediaType": "application/json",
                },
            ],
        },
        "metadata": {
            "aiSchedule": {
                "executionScope": "workflow_stage",
                "workflowStage": "analyzer",
                "stageAttemptId": "workflow-session-001:analyzer:revision-0",
                "artifactOutputDirectory": f"workspace/{context_id}/artifact/analyzer-agent",
            }
        },
    }


def continuation_request(
    *,
    message_id: str,
    task_id: str,
    context_id: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    return {
        "message": {
            "messageId": message_id,
            "taskId": task_id,
            "contextId": context_id,
            "role": "ROLE_USER",
            "parts": [{"text": "审核处理"}, {"data": data, "mediaType": "application/json"}],
        },
        "metadata": {
            "aiSchedule": {
                "executionScope": "workflow_stage",
                "workflowStage": "analyzer",
                "stageAttemptId": "workflow-session-001:analyzer:revision-1",
                "artifactOutputDirectory": f"workspace/{context_id}/artifact/analyzer-agent",
            }
        },
    }


async def test_agent_card_and_endpoint(client):
    response = await client.get("/.well-known/agent-card.json")
    assert response.status_code == 200
    card = response.json()
    assert card["supportedInterfaces"][0]["url"] == f"{PUBLIC_BASE_URL}/{AGENT_NAME}"
    assert card["supportedInterfaces"][0]["protocolVersion"] == "1.0"
    assert card["defaultInputModes"] == ["text/plain"]
    assert card["defaultOutputModes"] == ["text/plain", "application/json"]
    assert card["skills"][0]["inputModes"] == ["text/plain"]
    assert card["skills"][0]["outputModes"] == [
        "text/plain",
        "application/json",
    ]
    assert (await client.get(f"/{AGENT_NAME}/.well-known/agent-card.json")).json() == card


async def test_primary_endpoint_requires_task_lifecycle_fields(client):
    response = await client.post(
        f"/{AGENT_NAME}/message:stream",
        json={
            "message": {
                "messageId": "message-missing-context",
                "role": "ROLE_USER",
                "parts": [{"text": "你好"}],
            },
            "metadata": {
                "aiSchedule": {
                    "executionScope": "standalone_remote_delegation",
                }
            },
        },
    )
    assert response.status_code == 400
    assert "contextId" in response.text


async def test_server_owns_first_task_id_and_artifact_is_task_scoped(
    client, a2a_app, tmp_path
):
    _, handler, _ = a2a_app
    handler.agent_executor._run_agent = _fake_artifact.__get__(handler.agent_executor)
    body = direct_request(context_id="context-a2a-001")
    body["metadata"]["aiSchedule"]["frontendTaskId"] = "frontend-only-id"

    response = await client.post(f"/{AGENT_NAME}/message:stream", json=body)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = parse_sse(response.text)
    task_id = frames[0]["task"]["id"]
    assert task_id != "frontend-only-id"
    assert frame_states(frames) == [
        "TASK_STATE_SUBMITTED",
        "TASK_STATE_WORKING",
        "TASK_STATE_COMPLETED",
    ]
    artifact = next(frame["artifactUpdate"] for frame in frames if "artifactUpdate" in frame)
    assert artifact.get("append", False) is False
    assert artifact.get("lastChunk", False) is True
    assert artifact["artifact"]["parts"][0]["url"] == (
        f"workspace/context-a2a-001/artifact/{AGENT_NAME}/{task_id}/result.json"
    )
    path = (
        tmp_path
        / "workspace"
        / "context-a2a-001"
        / "artifact"
        / AGENT_NAME
        / task_id
        / "result.json"
    )
    assert json.loads(path.read_text(encoding="utf-8"))["answer"] == "artifact output"
    assert_consistent_task(frames, task_id, "context-a2a-001")


async def test_artifact_directory_does_not_force_artifact_output(client, tmp_path):
    request_task = asyncio.create_task(client.post(
        f"/{AGENT_NAME}/message:stream",
        json=direct_request(context_id="context-no-artifact"),
    ))
    task_id = await wait_for_task_id(client)
    task = await client.get(f"/{AGENT_NAME}/tasks/{task_id}")
    assert task.json()["status"]["state"] == "TASK_STATE_WORKING"
    await client.post(f"/{AGENT_NAME}/tasks/{task_id}:cancel")
    response = await asyncio.wait_for(request_task, timeout=3)
    frames = parse_sse(response.text)
    assert "TASK_STATE_WORKING" in frame_states(frames)
    assert frame_states(frames)[-1] == "TASK_STATE_CANCELED"
    assert not any("artifactUpdate" in frame for frame in frames)
    working_message = next(
        frame["statusUpdate"]["status"]["message"]["parts"][0]["text"]
        for frame in frames
        if frame.get("statusUpdate", {}).get("status", {}).get("state")
        == "TASK_STATE_WORKING"
        and "message" in frame["statusUpdate"]["status"]
    )
    assert "result for:" in working_message
    assert not (
        tmp_path
        / "workspace"
        / "context-no-artifact"
        / "artifact"
        / AGENT_NAME
    ).exists()


async def test_invalid_artifact_directory_is_not_consumed_without_artifact(
    client, tmp_path
):
    body = direct_request(context_id="context-ignore-artifact-dir")
    body["metadata"]["aiSchedule"]["artifactOutputDirectory"] = "../../outside"
    request_task = asyncio.create_task(
        client.post(f"/{AGENT_NAME}/message:stream", json=body)
    )
    task_id = await wait_for_task_id(client)
    task = await client.get(f"/{AGENT_NAME}/tasks/{task_id}")
    assert task.json()["status"]["state"] == "TASK_STATE_WORKING"
    await client.post(f"/{AGENT_NAME}/tasks/{task_id}:cancel")
    response = await asyncio.wait_for(request_task, timeout=3)
    assert frame_states(parse_sse(response.text))[-1] == "TASK_STATE_CANCELED"
    assert not (tmp_path / "outside").exists()


async def test_artifact_path_is_rejected_when_agent_produces_file(client, a2a_app, tmp_path):
    a2a_app[1].agent_executor._run_agent = _fake_artifact.__get__(
        a2a_app[1].agent_executor
    )
    body = direct_request(context_id="context-unsafe")
    body["metadata"]["aiSchedule"]["artifactOutputDirectory"] = (
        "workspace/context-unsafe/artifact/knowledge-agent/extra"
    )
    response = await client.post(f"/{AGENT_NAME}/message:stream", json=body)
    frames = parse_sse(response.text)
    assert frame_states(frames)[-1] == "TASK_STATE_FAILED"
    assert "artifactOutputDirectory" in frames[-1]["statusUpdate"]["status"]["message"]["parts"][0]["text"]
    assert not (tmp_path / "workspace" / "context-unsafe" / "artifact").exists()


async def test_artifact_requires_output_directory(client, a2a_app, tmp_path):
    a2a_app[1].agent_executor._run_agent = _fake_artifact.__get__(
        a2a_app[1].agent_executor
    )
    response = await client.post(
        f"/{AGENT_NAME}/message:stream",
        json=direct_request(context_id="context-no-output-dir", with_artifact_dir=False),
    )
    frames = parse_sse(response.text)
    assert frame_states(frames)[-1] == "TASK_STATE_FAILED"
    assert "artifactOutputDirectory is missing" in response.text
    assert not (tmp_path / "workspace" / "context-no-output-dir" / "artifact").exists()


async def test_availability_absolute_workspace_alias_is_accepted(
    client, a2a_app, tmp_path
):
    a2a_app[1].agent_executor._run_agent = _fake_artifact.__get__(
        a2a_app[1].agent_executor
    )
    context_id = "availability-context"
    response = await client.post(
        f"/{AGENT_NAME}/message:stream",
        json={
            "message": {
                "messageId": "availability-message",
                "contextId": context_id,
                "role": "ROLE_USER",
                "parts": [{"text": "执行一次正常业务可用性检查"}, {"data": {}}],
            },
            "metadata": {
                "artifactOutputDirectory": (
                    f"/workspace/{context_id}/artifact/{AGENT_NAME}"
                ),
                "aiSchedule": {
                    "artifactOutputDirectory": (
                        f"/workspace/{context_id}/artifact/{AGENT_NAME}"
                    )
                },
                "agentRegistryAvailabilityTest": True,
            },
        },
    )
    frames = parse_sse(response.text)
    assert frame_states(frames)[-1] == "TASK_STATE_COMPLETED"
    artifact = next(frame["artifactUpdate"] for frame in frames if "artifactUpdate" in frame)
    assert artifact["artifact"]["parts"][0]["url"].startswith(
        f"workspace/{context_id}/artifact/{AGENT_NAME}/"
    )
    assert (tmp_path / artifact["artifact"]["parts"][0]["url"]).is_file()


async def test_explicit_agent_question_uses_input_required(client, a2a_app):
    a2a_app[1].agent_executor._run_agent = _fake_input_request.__get__(
        a2a_app[1].agent_executor
    )
    response = await client.post(
        f"/{AGENT_NAME}/message:stream",
        json=direct_request(context_id="context-input-required"),
    )
    frames = parse_sse(response.text)
    assert frame_states(frames) == [
        "TASK_STATE_SUBMITTED",
        "TASK_STATE_WORKING",
        "TASK_STATE_INPUT_REQUIRED",
    ]
    status = frames[-1]["statusUpdate"]
    assert status["metadata"] == {"aiSchedule": {"inputPurpose": "user_input"}}
    assert "请补充" in status["status"]["message"]["parts"][0]["text"]
    assert not any("artifactUpdate" in frame for frame in frames)


async def test_plain_text_question_is_promoted_to_input_required(client, a2a_app):
    async def _question(
        self, query: str, *, run_id: str, cancel_key: str, **_kwargs: Any
    ) -> str:
        return (
            "你好！我是你的智能编程助手，可以帮助分析和修改代码。"
            "有什么需要帮忙的吗？😊"
        )

    a2a_app[1].agent_executor._run_agent = _question.__get__(
        a2a_app[1].agent_executor
    )
    request_task = asyncio.create_task(
        client.post(
            f"/{AGENT_NAME}/message:stream",
            json=direct_request(context_id="context-plain-question"),
        )
    )
    task_id = await wait_for_task_id(client)
    task = await wait_for_task_status_message(client, task_id)
    observed_state = task["status"]["state"]

    if observed_state == "TASK_STATE_WORKING":
        await client.post(f"/{AGENT_NAME}/tasks/{task_id}:cancel")
    response = await asyncio.wait_for(request_task, timeout=3)

    assert observed_state == "TASK_STATE_INPUT_REQUIRED"
    frames = parse_sse(response.text)
    assert frames[-1]["statusUpdate"]["metadata"] == {
        "aiSchedule": {"inputPurpose": "user_input"}
    }


async def test_runner_text_deltas_are_forwarded_as_working_updates(client, a2a_app):
    async def _streaming_text(
        self,
        query: str,
        *,
        run_id: str,
        cancel_key: str,
        context_id: str | None = None,
        on_text_delta=None,
        on_reasoning_delta=None,
    ) -> str:
        assert context_id == "context-streaming-deltas"
        assert on_text_delta is not None
        await on_text_delta("你")
        await on_text_delta("好")
        return "你好"

    a2a_app[1].agent_executor._run_agent = _streaming_text.__get__(
        a2a_app[1].agent_executor
    )
    request_task = asyncio.create_task(
        client.post(
            f"/{AGENT_NAME}/message:stream",
            json=direct_request(context_id="context-streaming-deltas"),
        )
    )
    task_id = await wait_for_task_id(client)
    task = await wait_for_task_message_text(client, task_id, "好")
    assert task["status"]["state"] == "TASK_STATE_WORKING"
    await client.post(f"/{AGENT_NAME}/tasks/{task_id}:cancel")
    response = await asyncio.wait_for(request_task, timeout=3)

    frames = parse_sse(response.text)
    assert not any("artifactUpdate" in frame for frame in frames)
    streamed_messages = [
        frame["statusUpdate"]["status"]["message"]["parts"][0]["text"]
        for frame in frames
        if frame.get("statusUpdate", {}).get("status", {}).get("state")
        == "TASK_STATE_WORKING"
        and "message" in frame["statusUpdate"]["status"]
    ]
    assert streamed_messages[-2:] == ["你", "好"]
    assert "你好" not in streamed_messages


def test_structured_runner_deltas_expose_only_the_growing_text_field():
    assert _extract_streamed_output_text('{"text":"你') == "你"
    assert _extract_streamed_output_text('{"text":"你好","artifacts":[') == "你好"
    assert _extract_streamed_output_text('{"artifacts":[') is None
    assert _extract_streamed_output_text("plain text") == "plain text"


async def test_working_direct_task_accepts_user_input_continuation(
    client, a2a_app
):
    calls: list[str] = []

    async def _text_then_artifact(
        self, query: str, *, run_id: str, cancel_key: str, **_kwargs: Any
    ):
        calls.append(query)
        if len(calls) == 1:
            return "第一轮是普通文本，Task 继续工作。"
        return await _fake_artifact(
            self,
            query,
            run_id=run_id,
            cancel_key=cancel_key,
        )

    a2a_app[1].agent_executor._run_agent = _text_then_artifact.__get__(
        a2a_app[1].agent_executor
    )
    context_id = "context-direct-continuation"
    first_request = asyncio.create_task(
        client.post(
            f"/{AGENT_NAME}/message:stream",
            json=direct_request(context_id=context_id),
        )
    )
    task_id = await wait_for_task_id(client)

    continuation = direct_request(context_id=context_id)
    continuation["message"]["messageId"] = "message-direct-continuation-002"
    continuation["message"]["taskId"] = task_id
    continuation["message"]["parts"] = [
        {"text": "这是补充输入，请继续。"},
        {"data": {"continuation": "user_input"}},
    ]
    second = await asyncio.wait_for(
        client.post(f"/{AGENT_NAME}/message:stream", json=continuation),
        timeout=3,
    )
    first = await asyncio.wait_for(first_request, timeout=3)

    assert second.status_code == 200
    assert frame_states(parse_sse(second.text))[-1] == "TASK_STATE_COMPLETED"
    assert len(calls) == 2
    assert "补充输入" in calls[1]
    assert "TASK_STATE_WORKING" in frame_states(parse_sse(first.text))


async def test_connectivity_probe_does_not_call_agent(client, a2a_app):
    async def _should_not_run(
        self, query: str, *, run_id: str, cancel_key: str, **_kwargs: Any
    ) -> str:
        raise AssertionError("connectivity probe must not call the business Agent")

    a2a_app[1].agent_executor._run_agent = _should_not_run.__get__(
        a2a_app[1].agent_executor
    )
    request_task = asyncio.create_task(client.post(
        f"/{AGENT_NAME}/message:stream",
        json={
            "message": {
                "messageId": "probe-message-001",
                "contextId": "probe-context-001",
                "role": "ROLE_USER",
                "parts": [{"text": "A2A connectivity check only."}],
            },
            "metadata": {
                "agentRegistryConnectivityCheck": True,
                "contractVersion": "4",
            },
        },
    ))
    task_id = await wait_for_task_id(client)
    await client.post(f"/{AGENT_NAME}/tasks/{task_id}:cancel")
    response = await asyncio.wait_for(request_task, timeout=3)
    frames = parse_sse(response.text)
    assert "TASK_STATE_WORKING" in frame_states(frames)
    assert frame_states(frames)[-1] == "TASK_STATE_CANCELED"


async def test_status_messages_do_not_repeat_task_or_context(client):
    request_task = asyncio.create_task(client.post(
        f"/{AGENT_NAME}/message:stream",
        json=direct_request(context_id="context-status-message"),
    ))
    task_id = await wait_for_task_id(client)
    await client.post(f"/{AGENT_NAME}/tasks/{task_id}:cancel")
    response = await asyncio.wait_for(request_task, timeout=3)
    frames = parse_sse(response.text)
    messages = [
        frame["statusUpdate"]["status"]["message"]
        for frame in frames
        if "statusUpdate" in frame and "message" in frame["statusUpdate"]["status"]
    ]
    assert messages
    for message in messages:
        assert "taskId" not in message
        assert "contextId" not in message
        assert message["role"] == "ROLE_AGENT"


async def test_unknown_task_id_is_rejected(client):
    body = direct_request(context_id="context-unknown")
    body["message"]["taskId"] = "does-not-exist"
    response = await client.post(f"/{AGENT_NAME}/message:stream", json=body)
    assert response.status_code == 404


async def test_workflow_stage_review_accept_and_revision(client, a2a_app, tmp_path):
    _, handler, _ = a2a_app
    handler.agent_executor._run_agent = _fake_artifact.__get__(handler.agent_executor)

    first = await client.post(f"/{AGENT_NAME}/message:stream", json=workflow_request())
    first_frames = parse_sse(first.text)
    task_id = first_frames[0]["task"]["id"]
    artifact_id = next(
        frame["artifactUpdate"]["artifact"]["artifactId"]
        for frame in first_frames
        if "artifactUpdate" in frame
    )
    assert frame_states(first_frames) == [
        "TASK_STATE_SUBMITTED",
        "TASK_STATE_WORKING",
        "TASK_STATE_INPUT_REQUIRED",
    ]
    paused = first_frames[-1]["statusUpdate"]
    assert paused["metadata"] == {"aiSchedule": {"inputPurpose": "stage_review"}}
    assert "taskId" not in paused["status"]["message"]

    # A revision is a new sealed Artifact and never overwrites the first one.
    revised = await client.post(
        f"/{AGENT_NAME}/message:stream",
        json=continuation_request(
            message_id="message-workflow-revision-003",
            task_id=task_id,
            context_id="context-coder-001",
            data={
                "continuation": "revision",
                "candidate_artifact_id": artifact_id,
                "revision": {
                    "feedback": "补充风险分析",
                    "source_artifact_id": artifact_id,
                },
            },
        ),
    )
    revised_frames = parse_sse(revised.text)
    revised_update = next(
        frame["artifactUpdate"] for frame in revised_frames if "artifactUpdate" in frame
    )
    assert revised_update["artifact"]["artifactId"] != artifact_id
    assert revised_update["artifact"]["metadata"] == {
        "aiSchedule": {"supersedesArtifactId": artifact_id}
    }
    assert len(
        list(
            (
                tmp_path
                / "workspace"
                / "context-coder-001"
                / "artifact"
                / "analyzer-agent"
                / task_id
            ).glob("result*.json")
        )
    ) == 2

    revised_artifact_id = revised_update["artifact"]["artifactId"]
    accepted = await client.post(
        f"/{AGENT_NAME}/message:stream",
        json=continuation_request(
            message_id="message-workflow-accept-004",
            task_id=task_id,
            context_id="context-coder-001",
            data={
                "continuation": "accept",
                "candidate_artifact_id": revised_artifact_id,
            },
        ),
    )
    accepted_frames = parse_sse(accepted.text)
    assert "task" not in accepted_frames[0]
    assert frame_states(accepted_frames) == ["TASK_STATE_WORKING", "TASK_STATE_COMPLETED"]


async def test_workflow_rejects_context_mismatch_and_duplicate_message_id(
    client, a2a_app
):
    a2a_app[1].agent_executor._run_agent = _fake_artifact.__get__(
        a2a_app[1].agent_executor
    )
    first = await client.post(
        f"/{AGENT_NAME}/message:stream",
        json=workflow_request(),
    )
    frames = parse_sse(first.text)
    task_id = frames[0]["task"]["id"]
    artifact_id = next(
        frame["artifactUpdate"]["artifact"]["artifactId"]
        for frame in frames
        if "artifactUpdate" in frame
    )

    mismatch = continuation_request(
        message_id="message-context-mismatch",
        task_id=task_id,
        context_id="different-context",
        data={
            "continuation": "accept",
            "candidate_artifact_id": artifact_id,
        },
    )
    response = await client.post(f"/{AGENT_NAME}/message:stream", json=mismatch)
    assert response.status_code == 400
    assert "contextId does not match" in response.text

    duplicate = continuation_request(
        message_id="message-workflow-001",
        task_id=task_id,
        context_id="context-coder-001",
        data={
            "continuation": "accept",
            "candidate_artifact_id": artifact_id,
        },
    )
    response = await client.post(f"/{AGENT_NAME}/message:stream", json=duplicate)
    assert response.status_code == 400
    assert "messageId must be new" in response.text


async def test_workflow_rejects_empty_or_legacy_input_artifact_fields(client):
    empty = workflow_request(context_id="context-empty-artifacts")
    empty["message"]["parts"][1]["data"]["input_artifacts"] = []
    response = await client.post(f"/{AGENT_NAME}/message:stream", json=empty)
    assert response.status_code == 400
    assert "must be omitted" in response.text

    legacy = workflow_request(context_id="context-legacy-artifact-ids")
    legacy["message"]["parts"][1]["data"]["input_artifact_ids"] = [
        "artifact-upstream"
    ]
    response = await client.post(f"/{AGENT_NAME}/message:stream", json=legacy)
    assert response.status_code == 400
    assert "input_artifact_ids" in response.text


async def test_workflow_revision_requires_new_attempt_and_matching_source(
    client, a2a_app
):
    a2a_app[1].agent_executor._run_agent = _fake_artifact.__get__(
        a2a_app[1].agent_executor
    )
    first = await client.post(
        f"/{AGENT_NAME}/message:stream",
        json=workflow_request(),
    )
    frames = parse_sse(first.text)
    task_id = frames[0]["task"]["id"]
    artifact_id = next(
        frame["artifactUpdate"]["artifact"]["artifactId"]
        for frame in frames
        if "artifactUpdate" in frame
    )

    same_attempt = continuation_request(
        message_id="message-same-attempt",
        task_id=task_id,
        context_id="context-coder-001",
        data={
            "continuation": "revision",
            "candidate_artifact_id": artifact_id,
            "revision": {
                "feedback": "补充分析",
                "source_artifact_id": artifact_id,
            },
        },
    )
    same_attempt["metadata"]["aiSchedule"]["stageAttemptId"] = (
        "workflow-session-001:analyzer:revision-0"
    )
    response = await client.post(f"/{AGENT_NAME}/message:stream", json=same_attempt)
    assert response.status_code == 400
    assert "new aiSchedule.stageAttemptId" in response.text

    wrong_source = continuation_request(
        message_id="message-wrong-source",
        task_id=task_id,
        context_id="context-coder-001",
        data={
            "continuation": "revision",
            "candidate_artifact_id": artifact_id,
            "revision": {
                "feedback": "补充分析",
                "source_artifact_id": "another-artifact",
            },
        },
    )
    response = await client.post(f"/{AGENT_NAME}/message:stream", json=wrong_source)
    assert response.status_code == 400
    assert "source_artifact_id must match" in response.text


async def test_downstream_stage_receives_input_artifact_url(client, a2a_app, tmp_path):
    captured: list[str] = []

    async def _capture(
        self, query: str, *, run_id: str, cancel_key: str, **_kwargs: Any
    ) -> str:
        captured.append(query)
        return "downstream text"

    a2a_app[1].agent_executor._run_agent = _capture.__get__(a2a_app[1].agent_executor)
    context_id = "context-downstream"
    body = {
        "message": {
            "messageId": "message-downstream-001",
            "contextId": context_id,
            "role": "ROLE_USER",
            "parts": [
                {"text": "执行 coder Stage"},
                {
                    "data": {
                        "workflow_task": {
                            "objective": "实现代码",
                            "task_summary": "根据上游分析实现代码",
                            "constraints": [],
                            "acceptance_criteria": [],
                        },
                        "input_artifacts": [
                            {
                                "artifact_id": "artifact-analyzer-001",
                                "artifact_payload": {
                                    "url": "workspace/context-upstream/artifact/analyzer/task-1/analysis.json"
                                },
                            }
                        ],
                    },
                    "mediaType": "application/json",
                },
            ],
        },
        "metadata": {
            "aiSchedule": {
                "executionScope": "workflow_stage",
                "workflowStage": "coder",
                "stageAttemptId": "workflow-session-002:coder:revision-0",
                "artifactOutputDirectory": f"workspace/{context_id}/artifact/coder-agent",
            }
        },
    }
    request_task = asyncio.create_task(
        client.post(f"/{AGENT_NAME}/message:stream", json=body)
    )
    task_id = await wait_for_task_id(client)
    await client.post(f"/{AGENT_NAME}/tasks/{task_id}:cancel")
    response = await asyncio.wait_for(request_task, timeout=3)
    assert response.status_code == 200
    frames = parse_sse(response.text)
    assert "TASK_STATE_WORKING" in frame_states(frames)
    assert frame_states(frames)[-1] == "TASK_STATE_CANCELED"
    assert "artifact-analyzer-001" in captured[0]
    assert "workspace/context-upstream/artifact/analyzer/task-1/analysis.json" in captured[0]
    assert not (tmp_path / "workspace" / context_id / "artifact").exists()


async def test_log_api_returns_all_lines_and_empty_missing_context(tmp_path):
    app = FastAPI()
    settings = make_settings(tmp_path)
    app.state.agent_log_service = AgentLogService(
        workspace_root=tmp_path,
        agent_name=AGENT_NAME,
    )
    app.include_router(log_router)
    log_file = tmp_path / "workspace" / "ctx-log" / "log" / "roles" / f"{AGENT_NAME}.log"
    log_file.parent.mkdir(parents=True)
    log_file.write_text("line 1\nline 2\n", encoding="utf-8")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/log/ctx-log")
        assert response.json() == {
            "status": "success",
            "data": {AGENT_NAME: ["line 1", "line 2"]},
        }
        missing = await client.get("/api/log/no-such-context")
        assert missing.json() == {"status": "success", "data": {AGENT_NAME: []}}


async def test_legacy_message_only_compatibility(client):
    response = await client.post(
        "/a2a/rest/message:stream",
        json={
            "message": {
                "messageId": "message-plain-001",
                "role": "ROLE_USER",
                "parts": [{"text": "你好"}],
            }
        },
    )
    frames = parse_sse(response.text)
    assert len(frames) == 1
    assert set(frames[0]) == {"message"}


class _FakeStreamed:
    """Minimal RunResultStreaming stand-in yielding canned stream events."""

    def __init__(self, events: list[Any], final_output: str):
        self._events = events
        self.final_output = final_output

    async def stream_events(self):
        for event in self._events:
            yield event


class _FakeRuntime:
    """Runtime stand-in for exercising the executor's event loop directly."""

    def __init__(self, streamed: _FakeStreamed):
        self._streamed = streamed

    @asynccontextmanager
    async def context_sandbox_run_config(
        self, agent, *, context_id: str, run_id: str
    ):
        yield None

    def run_streamed(self, agent, query, *, run_id: str, run_config=None):
        return self._streamed


def _raw_event(payload_type: str, **fields: Any) -> SimpleNamespace:
    return SimpleNamespace(
        type="raw_response_event",
        data=SimpleNamespace(type=payload_type, **fields),
    )


def _reasoning_run_item(raw_item: Any) -> SimpleNamespace:
    return SimpleNamespace(
        type="run_item_stream_event",
        name="reasoning_item_created",
        item=SimpleNamespace(raw_item=raw_item),
    )


def _reasoning_item(
    item_id: str,
    *,
    content: list[str] | None = None,
    summary: list[str] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        type="reasoning",
        id=item_id,
        content=[SimpleNamespace(text=t) for t in (content or [])],
        summary=[SimpleNamespace(text=t) for t in (summary or [])],
    )


async def _run_fake_stream(
    executor: KnowledgeAgentExecutor, events: list[Any]
) -> tuple[list[str], list[str]]:
    reasoning: list[str] = []
    text_deltas: list[str] = []

    async def on_reasoning(delta: str) -> None:
        reasoning.append(delta)

    async def on_text(delta: str) -> None:
        text_deltas.append(delta)

    await executor._run_agent(
        "query",
        run_id="run-1",
        cancel_key="cancel-1",
        context_id="context-1",
        on_text_delta=on_text,
        on_reasoning_delta=on_reasoning,
    )
    return reasoning, text_deltas


def test_reasoning_entries_text_joins_text_entries():
    assert _reasoning_entries_text(None) == ""
    assert _reasoning_entries_text([]) == ""
    assert _reasoning_entries_text(
        [SimpleNamespace(text="第一段"), SimpleNamespace(text="第二段")]
    ) == "第一段\n第二段"


async def test_reasoning_deltas_forwarded_and_summary_suppressed(tmp_path):
    events = [
        _raw_event("response.reasoning_text.delta", delta="思考一", item_id="rs-1"),
        _raw_event(
            "response.reasoning_summary_text.delta",
            delta="摘要",
            item_id="rs-1",
            summary_index=0,
        ),
        _raw_event("response.output_text.delta", delta="正文"),
    ]
    executor = KnowledgeAgentExecutor(
        runtime=_FakeRuntime(_FakeStreamed(events, final_output="正文")),
        workspace_root=tmp_path,
    )
    reasoning, text = await _run_fake_stream(executor, events)
    assert reasoning == ["思考一"]
    assert text == ["正文"]


async def test_summary_streams_only_when_no_reasoning_content(tmp_path):
    events = [
        _raw_event(
            "response.reasoning_summary_text.delta",
            delta="摘",
            item_id="rs-1",
            summary_index=0,
        ),
        _raw_event(
            "response.reasoning_summary_text.delta",
            delta="要",
            item_id="rs-1",
            summary_index=0,
        ),
        _raw_event(
            "response.reasoning_summary_text.done",
            text="摘要",
            item_id="rs-1",
            summary_index=0,
        ),
        _raw_event(
            "response.reasoning_summary_part.added",
            part=SimpleNamespace(text=""),
            item_id="rs-1",
            summary_index=0,
        ),
        _raw_event("response.output_text.delta", delta="正文"),
    ]
    executor = KnowledgeAgentExecutor(
        runtime=_FakeRuntime(_FakeStreamed(events, final_output="正文")),
        workspace_root=tmp_path,
    )
    reasoning, _ = await _run_fake_stream(executor, events)
    assert reasoning == ["摘", "要"]


async def test_completed_reasoning_item_forwards_content_once(tmp_path):
    item = _reasoning_item(
        "rs-1", content=["完整思考"], summary=["完整摘要"]
    )
    events = [
        _raw_event("response.output_item.added", item=item),
        _reasoning_run_item(item),
        _raw_event(
            "response.reasoning_text.done", text="完整思考", item_id="rs-1"
        ),
        _raw_event("response.output_text.delta", delta="正文"),
    ]
    executor = KnowledgeAgentExecutor(
        runtime=_FakeRuntime(_FakeStreamed(events, final_output="正文")),
        workspace_root=tmp_path,
    )
    reasoning, _ = await _run_fake_stream(executor, events)
    assert reasoning == ["完整思考"]


async def test_reasoning_done_falls_back_without_deltas(tmp_path):
    events = [
        _raw_event(
            "response.reasoning_text.done", text="完整思考", item_id="rs-2"
        ),
        _raw_event("response.output_text.delta", delta="正文"),
    ]
    executor = KnowledgeAgentExecutor(
        runtime=_FakeRuntime(_FakeStreamed(events, final_output="正文")),
        workspace_root=tmp_path,
    )
    reasoning, _ = await _run_fake_stream(executor, events)
    assert reasoning == ["完整思考"]


async def test_summary_part_done_falls_back_without_deltas(tmp_path):
    events = [
        _raw_event(
            "response.reasoning_summary_part.done",
            part=SimpleNamespace(text="完整摘要"),
            item_id="rs-1",
            summary_index=0,
        ),
        _raw_event("response.output_text.delta", delta="正文"),
    ]
    executor = KnowledgeAgentExecutor(
        runtime=_FakeRuntime(_FakeStreamed(events, final_output="正文")),
        workspace_root=tmp_path,
    )
    reasoning, _ = await _run_fake_stream(executor, events)
    assert reasoning == ["完整摘要"]


async def test_reasoning_deltas_are_marked_as_thinking(client, a2a_app):
    async def _streaming_with_reasoning(
        self,
        query: str,
        *,
        run_id: str,
        cancel_key: str,
        context_id: str | None = None,
        on_text_delta=None,
        on_reasoning_delta=None,
    ) -> str:
        assert on_reasoning_delta is not None
        await on_reasoning_delta("[思考-Stage1功能收集阶段] 用户明确了工具类型")
        await on_text_delta("正文")
        return "正文"

    a2a_app[1].agent_executor._run_agent = _streaming_with_reasoning.__get__(
        a2a_app[1].agent_executor
    )
    request_task = asyncio.create_task(
        client.post(
            f"/{AGENT_NAME}/message:stream",
            json=direct_request(context_id="context-reasoning"),
        )
    )
    task_id = await wait_for_task_id(client)
    await client.post(f"/{AGENT_NAME}/tasks/{task_id}:cancel")
    response = await asyncio.wait_for(request_task, timeout=3)

    frames = parse_sse(response.text)
    marked = [
        frame["statusUpdate"]["status"]["message"]
        for frame in frames
        if frame.get("statusUpdate", {})
        .get("status", {})
        .get("message", {})
        .get("metadata")
    ]
    assert len(marked) == 1
    assert marked[0]["metadata"] == {"aiSchedule": {"messageKind": "reasoning"}}
    assert marked[0]["parts"][0]["text"].startswith("[思考")
    assert marked[0]["role"] == "ROLE_AGENT"

    plain = [
        frame["statusUpdate"]["status"]["message"]
        for frame in frames
        if frame.get("statusUpdate", {})
        .get("status", {})
        .get("state")
        == "TASK_STATE_WORKING"
        and "message" in frame["statusUpdate"]["status"]
        and "metadata" not in frame["statusUpdate"]["status"]["message"]
    ]
    assert any(message["parts"][0]["text"] == "正文" for message in plain)
    for message in plain:
        assert "taskId" not in message
        assert "contextId" not in message
