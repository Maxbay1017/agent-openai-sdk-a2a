from __future__ import annotations

import asyncio
import io
import logging
import tarfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from agents import Agent, Runner, RunConfig
from agents.result import RunResult, RunResultStreaming
from agents.run_config import SandboxRunConfig
from agents.run_state import RunState
from agents.sandbox.session.base_sandbox_session import BaseSandboxSession
from agents.sandbox.session.sandbox_session_state import SandboxSessionState
from openai.types.responses import ResponseInputItemParam

from app.agents.client import CustomModelProvider, get_model_provider
from app.agents.providers.base import SandboxProvider
from app.agents.providers.docker import docker_provider
from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


@dataclass
class _ContextSandboxEntry:
    session: BaseSandboxSession
    run_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class AgentRuntime:
    """Assemble model provider + sandbox into a reusable Agents SDK Runner facade."""

    settings: Settings
    model_provider: CustomModelProvider
    sandbox_provider: SandboxProvider | None = None  # Creates fresh or resumed sessions.
    # Live SandboxSession to inject into SandboxRunConfig for this runtime.
    sandbox_session: BaseSandboxSession | None = None
    # Serialized session state to resume when no live session is supplied.
    sandbox_session_state: SandboxSessionState | None = None
    _context_sandboxes: dict[str, _ContextSandboxEntry] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )
    _context_sandboxes_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock,
        init=False,
        repr=False,
    )

    @classmethod
    def create(
        cls,
        settings: Settings | None = None,
        *,
        enable_sandbox: bool = True,
        model_provider: CustomModelProvider | None = None,
        sandbox_session: BaseSandboxSession | None = None,
        sandbox_session_state: SandboxSessionState | None = None,
    ) -> AgentRuntime:
        settings = settings or get_settings()
        sandbox_provider = None
        if enable_sandbox:
            try:
                sandbox_provider = docker_provider(settings)
            except Exception:
                # A missing/unreachable Docker daemon must not prevent the
                # agent service (and its A2A endpoints) from starting.
                logger.warning(
                    "Docker sandbox unavailable; continuing without sandbox",
                    exc_info=True,
                )
        return cls(
            settings=settings,
            model_provider=model_provider or get_model_provider(settings),
            sandbox_provider=sandbox_provider,
            sandbox_session=sandbox_session,
            sandbox_session_state=sandbox_session_state,
        )

    def build_run_config(self, *, run_id: str | None = None) -> RunConfig:
        sandbox_cfg: SandboxRunConfig | None = None
        if (
            self.sandbox_provider is not None
            or self.sandbox_session is not None
            or self.sandbox_session_state is not None
        ):
            client = self.sandbox_provider.client if self.sandbox_provider is not None else None
            options = self.sandbox_provider.options if self.sandbox_provider is not None else None
            snapshot = None
            if (
                run_id is not None
                and self.sandbox_provider is not None
                and self.sandbox_session is None
                and self.sandbox_session_state is None
            ):
                snapshot = self.sandbox_provider.snapshot_for_run(run_id)
            sandbox_cfg = SandboxRunConfig(
                client=client,
                options=options,
                session=self.sandbox_session,
                session_state=self.sandbox_session_state,
                snapshot=snapshot,
            )

        return self._make_run_config(sandbox_cfg)

    def _make_run_config(
        self,
        sandbox_cfg: SandboxRunConfig | None,
    ) -> RunConfig:
        return RunConfig(
            model=self.settings.openai_model,
            model_provider=self.model_provider,
            sandbox=sandbox_cfg,
            tracing_disabled=True,
            workflow_name="ai-schedule-a2a",
        )

    @asynccontextmanager
    async def context_sandbox_run_config(
        self,
        agent: Agent[Any],
        *,
        context_id: str,
        run_id: str | None = None,
    ) -> AsyncIterator[RunConfig]:
        """Yield a run config backed by one live Sandbox per A2A context.

        The default provider path creates the session once, serializes all
        Runner executions within that Context, and keeps the live environment
        until :meth:`aclose`. Explicit global ``session`` / ``session_state``
        configurations retain their caller-defined behavior.
        """

        if (
            self.sandbox_provider is None
            or self.sandbox_session is not None
            or self.sandbox_session_state is not None
        ):
            yield self.build_run_config(run_id=run_id)
            return

        context_id = _normalize_context_sandbox_key(context_id)
        entry = await self._get_or_create_context_sandbox(agent, context_id)
        async with entry.run_lock:
            try:
                yield self._make_run_config(
                    SandboxRunConfig(session=entry.session)
                )
            finally:
                # ``stop`` checkpoints snapshot-backed workspace contents but
                # deliberately keeps the live Session available for the next
                # Task in this Context.
                await entry.session.stop()

    async def _get_or_create_context_sandbox(
        self,
        agent: Agent[Any],
        context_id: str,
    ) -> _ContextSandboxEntry:
        async with self._context_sandboxes_lock:
            existing = self._context_sandboxes.get(context_id)
            if existing is not None:
                return existing

            provider = self.sandbox_provider
            if provider is None:  # Guarded by context_sandbox_run_config.
                raise RuntimeError("Sandbox provider is unavailable")
            session = await provider.client.create(
                snapshot=provider.snapshot_for_run(context_id),
                manifest=getattr(agent, "default_manifest", None),
                options=provider.options,
            )
            try:
                # A client-created session has a running backend, but its
                # workspace/manifest lifecycle has not run yet. Because this
                # session is injected explicitly into Runner, the SDK will
                # otherwise treat it as caller-managed and skip start().
                await session.start()
            except BaseException:
                await provider.client.delete(session)
                raise
            entry = _ContextSandboxEntry(session=session)
            self._context_sandboxes[context_id] = entry
            return entry

    async def run(
        self,
        agent: Agent[Any],
        input: str | list[ResponseInputItemParam] | RunState[Any],
        *,
        run_id: str | None = None,
        **kwargs: Any,
    ) -> RunResult:
        run_id = run_id or uuid4().hex
        run_config = kwargs.pop("run_config", None) or self.build_run_config(run_id=run_id)
        return await Runner.run(agent, input, run_config=run_config, **kwargs)

    def run_sync(
        self,
        agent: Agent[Any],
        input: str | list[ResponseInputItemParam] | RunState[Any],
        *,
        run_id: str | None = None,
        **kwargs: Any,
    ) -> RunResult:
        run_id = run_id or uuid4().hex
        run_config = kwargs.pop("run_config", None) or self.build_run_config(run_id=run_id)
        return Runner.run_sync(agent, input, run_config=run_config, **kwargs)

    def run_streamed(
        self,
        agent: Agent[Any],
        input: str | list[ResponseInputItemParam] | RunState[Any],
        *,
        run_id: str | None = None,
        **kwargs: Any,
    ) -> RunResultStreaming:
        run_id = run_id or uuid4().hex
        run_config = kwargs.pop("run_config", None) or self.build_run_config(run_id=run_id)
        return Runner.run_streamed(agent, input, run_config=run_config, **kwargs)

    async def read_sandbox_artifacts(
        self,
        run_id: str,
        paths: list[str],
        *,
        sandbox_session: BaseSandboxSession | None = None,
    ) -> dict[str, bytes]:
        """Read Agent-declared files from the run's live session or snapshot."""

        normalized = [_normalize_sandbox_artifact_path(path) for path in paths]
        if len(set(normalized)) != len(normalized):
            raise ValueError("Agent declared the same artifact path more than once")

        live_session = sandbox_session or self.sandbox_session
        if live_session is not None:
            normalized_contents: dict[str, bytes] = {}
            for normalized_path in normalized:
                stream = await live_session.read(Path(normalized_path))
                try:
                    normalized_contents[normalized_path] = await asyncio.to_thread(
                        stream.read
                    )
                finally:
                    stream.close()
            return {
                original: normalized_contents[normalized_path]
                for original, normalized_path in zip(paths, normalized, strict=True)
            }

        if self.sandbox_provider is None:
            raise RuntimeError(
                "Agent declared artifacts, but no Sandbox session or provider is configured"
            )
        snapshot = self.sandbox_provider.snapshot_for_run(run_id)
        if snapshot is None or not await snapshot.restorable():
            raise RuntimeError(
                "Agent declared artifacts, but the Sandbox snapshot is unavailable"
            )
        archive = await snapshot.restore()
        try:
            normalized_contents = await asyncio.to_thread(
                _read_snapshot_artifacts,
                archive,
                normalized,
            )
            return {
                original: normalized_contents[normalized_path]
                for original, normalized_path in zip(paths, normalized, strict=True)
            }
        finally:
            archive.close()

    async def aclose(self) -> None:
        async with self._context_sandboxes_lock:
            entries = list(self._context_sandboxes.values())
            self._context_sandboxes.clear()

        provider = self.sandbox_provider
        try:
            for entry in entries:
                async with entry.run_lock:
                    try:
                        await entry.session.aclose()
                    finally:
                        if provider is not None:
                            await provider.client.delete(entry.session)
        finally:
            await self.model_provider.aclose()

    async def __aenter__(self) -> AgentRuntime:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()


def _normalize_sandbox_artifact_path(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\\" in value:
        raise ValueError("Sandbox artifact path must be a non-empty POSIX path")
    path = PurePosixPath(value.strip())
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("Sandbox artifact path must be workspace-relative")
    return path.as_posix()


def _normalize_context_sandbox_key(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
        or ":" in value
        or "\x00" in value
    ):
        raise ValueError("contextId is not safe for Sandbox persistence")
    return value


def _read_snapshot_artifacts(
    archive: io.IOBase,
    paths: list[str],
) -> dict[str, bytes]:
    requested = set(paths)
    contents: dict[str, bytes] = {}
    with tarfile.open(fileobj=archive, mode="r|*") as tar:
        for member in tar:
            normalized_name = member.name.removeprefix("./")
            if normalized_name not in requested:
                continue
            if not member.isfile():
                raise ValueError(
                    f"Declared Sandbox artifact is not a regular file: {normalized_name}"
                )
            stream = tar.extractfile(member)
            if stream is None:
                raise ValueError(
                    f"Unable to read declared Sandbox artifact: {normalized_name}"
                )
            contents[normalized_name] = stream.read()
    missing = requested.difference(contents)
    if missing:
        raise FileNotFoundError(
            f"Declared Sandbox artifacts do not exist: {', '.join(sorted(missing))}"
        )
    return contents
