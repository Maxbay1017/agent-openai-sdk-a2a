"""ChatKit protocol module backed by the application's AgentRuntime."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from agents import Agent
from chatkit.agents import AgentContext, simple_to_agent_input, stream_agent_response
from chatkit.server import ChatKitServer, NonStreamingResult, StreamingResult
from chatkit.types import (
    AssistantMessageContentPartAdded,
    AssistantMessageContentPartDone,
    AssistantMessageContentPartTextDelta,
    AssistantMessageItem,
    ThreadItemAddedEvent,
    ThreadItemDoneEvent,
    ThreadItemUpdatedEvent,
    ThreadMetadata,
    ThreadStreamEvent,
    UserMessageItem,
)

from app.agents.runtime import AgentRuntime
from app.chatkit.store import ChatKitRequestContext, InMemoryChatKitStore


def _structured_output_text(value: str) -> str:
    """Return the user-facing text from a structured Agent output payload."""

    try:
        payload = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return value

    if isinstance(payload, dict) and isinstance(payload.get("text"), str):
        return payload["text"]
    return value


async def _normalize_chatkit_events(
    events: AsyncIterator[ThreadStreamEvent],
) -> AsyncIterator[ThreadStreamEvent]:
    """Adapt structured Agent output to the plain text ChatKit renders."""

    raw_text_by_part: dict[tuple[str, int], str] = {}

    async for event in events:
        if isinstance(event, ThreadItemAddedEvent) and isinstance(
            event.item, AssistantMessageItem
        ):
            content = []
            for content_index, part in enumerate(event.item.content):
                raw_text_by_part[(event.item.id, content_index)] = part.text
                content.append(part.model_copy(update={"text": ""}))
            yield event.model_copy(
                update={"item": event.item.model_copy(update={"content": content})}
            )
            continue

        if isinstance(event, ThreadItemUpdatedEvent):
            update = event.update
            part_key = (event.item_id, getattr(update, "content_index", 0))

            if isinstance(update, AssistantMessageContentPartAdded):
                if update.content.text:
                    raw_text_by_part[part_key] = update.content.text
                else:
                    raw_text_by_part.setdefault(part_key, "")
                empty_content = update.content.model_copy(update={"text": ""})
                yield event.model_copy(
                    update={
                        "update": update.model_copy(update={"content": empty_content})
                    }
                )
                continue

            if isinstance(update, AssistantMessageContentPartTextDelta):
                raw_text_by_part[part_key] = (
                    raw_text_by_part.get(part_key, "") + update.delta
                )
                continue

            if isinstance(update, AssistantMessageContentPartDone):
                raw_text = raw_text_by_part.pop(part_key, "") or update.content.text
                display_text = _structured_output_text(raw_text)
                if display_text:
                    yield ThreadItemUpdatedEvent(
                        item_id=event.item_id,
                        update=AssistantMessageContentPartTextDelta(
                            content_index=update.content_index,
                            delta=display_text,
                        ),
                    )
                yield event.model_copy(
                    update={
                        "update": update.model_copy(
                            update={
                                "content": update.content.model_copy(
                                    update={"text": display_text}
                                )
                            }
                        )
                    }
                )
                continue

        if isinstance(event, ThreadItemDoneEvent) and isinstance(
            event.item, AssistantMessageItem
        ):
            content = []
            for content_index, part in enumerate(event.item.content):
                raw_text = raw_text_by_part.pop((event.item.id, content_index), part.text)
                content.append(
                    part.model_copy(update={"text": _structured_output_text(raw_text)})
                )
            yield event.model_copy(
                update={"item": event.item.model_copy(update={"content": content})}
            )
            continue

        yield event


class _ScheduleChatKitServer(ChatKitServer[ChatKitRequestContext]):
    """Translate ChatKit threads to Agents SDK runs."""

    def __init__(self, runtime: AgentRuntime, agent: Agent[Any]) -> None:
        super().__init__(InMemoryChatKitStore())
        self._runtime = runtime
        self._agent = agent

    async def respond(
        self,
        thread: ThreadMetadata,
        input_user_message: UserMessageItem | None,
        context: ChatKitRequestContext,
    ) -> AsyncIterator[ThreadStreamEvent]:
        items_page = await self.store.load_thread_items(
            thread.id,
            after=None,
            limit=20,
            order="desc",
            context=context,
        )
        input_items = await simple_to_agent_input(list(reversed(items_page.data)))
        agent_context = AgentContext(
            thread=thread,
            store=self.store,
            request_context=context,
        )
        result = self._runtime.run_streamed(
            self._agent,
            input_items,
            context=agent_context,
            run_id=thread.id,
        )
        async for event in _normalize_chatkit_events(
            stream_agent_response(agent_context, result)
        ):
            yield event


class ChatKitService:
    """Backend interface for processing ChatKit protocol requests."""

    def __init__(self, runtime: AgentRuntime, agent: Agent[Any]) -> None:
        self._server = _ScheduleChatKitServer(runtime, agent)

    async def process(
        self,
        body: str | bytes | bytearray,
        *,
        user_id: str,
    ) -> StreamingResult | NonStreamingResult:
        context = ChatKitRequestContext(user_id=user_id)
        return await self._server.process(body, context)
