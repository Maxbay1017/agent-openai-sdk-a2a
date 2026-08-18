"""Agent run service wrapping AgentRuntime streaming."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from agents import Agent

from app.agents.knowledge_response import build_knowledge_response_agent
from app.agents.runtime import AgentRuntime


@dataclass(frozen=True)
class StreamEvent:
    """One SSE-ready event produced by ``AgentRunService.run_stream``."""

    event: str
    data: dict[str, Any]

    def encode(self) -> str:
        payload = json.dumps(self.data, ensure_ascii=False, default=str)
        return f"event: {self.event}\ndata: {payload}\n\n"


class AgentRunService:
    """Facade over ``AgentRuntime.run_streamed`` for API consumers."""

    def __init__(self, runtime: AgentRuntime) -> None:
        self.runtime = runtime

    async def run_stream(
        self,
        message: str,
        *,
        run_id: str | None = None,
        agent: Agent[Any] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Stream agent progress as SSE-friendly events.

        Events:
        - ``run_started``: run id assigned
        - ``delta``: incremental text from the model
        - ``tool_called`` / ``tool_output``: tool activity (when present)
        - ``done``: final output
        - ``error``: failure payload
        """
        run_id = run_id or uuid4().hex
        agent = agent or build_knowledge_response_agent(
            reasoning_effort=self.runtime.settings.openai_reasoning_effort,
            sandbox=self.runtime.sandbox_provider is not None,
        )

        yield StreamEvent(event="run_started", data={"run_id": run_id})

        streamed = self.runtime.run_streamed(agent, message, run_id=run_id)
        try:
            async for event in streamed.stream_events():
                mapped = _map_stream_event(event)
                if mapped is not None:
                    yield mapped

            yield StreamEvent(
                event="done",
                data={
                    "run_id": run_id,
                    "final_output": streamed.final_output,
                },
            )
        except Exception as exc:
            yield StreamEvent(
                event="error",
                data={"run_id": run_id, "message": str(exc)},
            )


def _map_stream_event(event: Any) -> StreamEvent | None:
    if event.type == "raw_response_event":
        data = event.data
        if getattr(data, "type", None) == "response.output_text.delta":
            delta = getattr(data, "delta", None)
            if delta:
                return StreamEvent(event="delta", data={"text": delta})
        return None

    if event.type == "run_item_stream_event":
        name = getattr(event, "name", None)
        if name == "tool_called":
            item = getattr(event, "item", None)
            raw = getattr(item, "raw_item", None)
            return StreamEvent(
                event="tool_called",
                data={
                    "tool_name": getattr(raw, "name", None),
                    "call_id": getattr(raw, "call_id", None),
                    "arguments": getattr(raw, "arguments", None),
                },
            )
        if name == "tool_output":
            item = getattr(event, "item", None)
            return StreamEvent(
                event="tool_output",
                data={"output": getattr(item, "output", None)},
            )
        return None

    return None
