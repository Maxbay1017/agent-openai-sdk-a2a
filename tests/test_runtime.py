"""Smoke script: requires a running Docker daemon and a live model API.

Run manually with ``python tests/test_runtime.py``. pytest imports this module
during collection, so the script body is guarded by ``__main__`` to avoid
needing Docker or hitting the network in tests.
"""

from __future__ import annotations

import io
import tarfile
from types import SimpleNamespace

import pytest

from app.agents.knowledge_response import build_knowledge_response_agent
from app.agents.runtime import AgentRuntime
from app.agents.providers.base import SandboxProvider
from app.config import Settings


def _snapshot_archive(files: dict[str, bytes]) -> bytes:
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return archive.getvalue()


class _FakeSnapshot:
    def __init__(self, archive: bytes) -> None:
        self.archive = archive

    async def restorable(self) -> bool:
        return True

    async def restore(self) -> io.BytesIO:
        return io.BytesIO(self.archive)


class _FakeProvider:
    client = None
    options = None

    def __init__(self, snapshot: _FakeSnapshot) -> None:
        self.snapshot = snapshot

    def snapshot_for_run(self, run_id: str) -> _FakeSnapshot:
        assert run_id == "run-artifact"
        return self.snapshot


class _ClosableModelProvider:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class _LiveSession:
    def __init__(self, key: str) -> None:
        self.key = key
        self.closed = False
        self.checkpoints = 0
        self.started = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.checkpoints += 1

    async def aclose(self) -> None:
        self.closed = True


class _LiveSessionClient:
    def __init__(self) -> None:
        self.created: list[tuple[str, _LiveSession]] = []
        self.deleted: list[_LiveSession] = []

    async def create(self, *, snapshot, manifest, options) -> _LiveSession:
        session = _LiveSession(snapshot.id)
        self.created.append((snapshot.id, session))
        return session

    async def delete(self, session: _LiveSession) -> _LiveSession:
        self.deleted.append(session)
        return session


def _settings() -> Settings:
    return Settings(
        openai_base_url="http://localhost:1/v1",
        openai_api_key="test-key",
        openai_model="test-model",
    )


async def test_declared_artifacts_are_read_from_sandbox_snapshot():
    snapshot = _FakeSnapshot(
        _snapshot_archive(
            {
                "outputs/report.json": b'{"ok": true}',
                "temporary/cache.txt": b"must not be returned",
            }
        )
    )
    runtime = AgentRuntime(
        settings=_settings(),
        model_provider=object(),
        sandbox_provider=_FakeProvider(snapshot),
    )

    result = await runtime.read_sandbox_artifacts(
        "run-artifact",
        ["outputs/report.json"],
    )

    assert result == {"outputs/report.json": b'{"ok": true}'}


async def test_declared_sandbox_artifact_paths_are_confined_to_workspace():
    snapshot = _FakeSnapshot(_snapshot_archive({"outputs/report.json": b"ok"}))
    runtime = AgentRuntime(
        settings=_settings(),
        model_provider=object(),
        sandbox_provider=_FakeProvider(snapshot),
    )

    with pytest.raises(ValueError, match="workspace-relative"):
        await runtime.read_sandbox_artifacts("run-artifact", ["../outside.txt"])

    with pytest.raises(FileNotFoundError, match="do not exist"):
        await runtime.read_sandbox_artifacts("run-artifact", ["outputs/missing.txt"])


async def test_context_id_reuses_one_live_sandbox_session_until_runtime_close():
    client = _LiveSessionClient()
    provider = SandboxProvider(
        name="fake-live",
        client=client,
        options={"image": "test"},
        snapshot_for_run=lambda key: SimpleNamespace(id=key),
    )
    model_provider = _ClosableModelProvider()
    runtime = AgentRuntime(
        settings=_settings(),
        model_provider=model_provider,
        sandbox_provider=provider,
    )
    agent = SimpleNamespace(default_manifest=None)

    async with runtime.context_sandbox_run_config(
        agent,
        context_id="context-shared",
        run_id="task-one",
    ) as first:
        first_session = first.sandbox.session
    async with runtime.context_sandbox_run_config(
        agent,
        context_id="context-shared",
        run_id="task-two",
    ) as second:
        second_session = second.sandbox.session
    async with runtime.context_sandbox_run_config(
        agent,
        context_id="context-other",
        run_id="task-three",
    ) as third:
        third_session = third.sandbox.session

    assert first_session is second_session
    assert third_session is not first_session
    assert first_session.started is True
    assert third_session.started is True
    assert [key for key, _ in client.created] == [
        "context-shared",
        "context-other",
    ]
    assert first_session.checkpoints == 2
    assert third_session.checkpoints == 1

    await runtime.aclose()

    assert first_session.closed is True
    assert third_session.closed is True
    assert client.deleted == [first_session, third_session]
    assert model_provider.closed is True


def _smoke() -> None:
    runtime = AgentRuntime.create()  # 默认启用 docker sandbox
    agent = build_knowledge_response_agent()
    result = runtime.run_sync(agent, "你好")
    print(result.final_output)


if __name__ == "__main__":
    _smoke()
