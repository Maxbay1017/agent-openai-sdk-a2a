"""Tests for the ChatKit endpoint owned by the main backend service."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
from chatkit.server import NonStreamingResult
from chatkit.types import (
    AssistantMessageContent,
    AssistantMessageContentPartDone,
    AssistantMessageContentPartTextDelta,
    AssistantMessageItem,
    ThreadItemDoneEvent,
    ThreadItemUpdatedEvent,
)
from fastapi import FastAPI

from app.a2a.setup import build_a2a_handler
from app.agents.knowledge_response import build_knowledge_response_agent
from app.api.routes import api_router
from app.chatkit.service import ChatKitService, _normalize_chatkit_events
from app.config import Settings


class FakeChatKitService:
    def __init__(self) -> None:
        self.body: bytes | None = None
        self.user_id: str | None = None

    async def process(
        self,
        body: str | bytes | bytearray,
        *,
        user_id: str,
    ) -> NonStreamingResult:
        self.body = bytes(body)
        self.user_id = user_id
        return NonStreamingResult(b'{"ok":true}')


def test_chatkit_and_a2a_receive_the_same_agent_instance(tmp_path) -> None:
    settings = Settings(
        openai_base_url="http://localhost:1/v1",
        openai_api_key="test-key",
        openai_model="test-model",
        a2a_public_base_url="http://test",
        a2a_workspace_root=tmp_path,
    )
    agent = build_knowledge_response_agent()
    handler, _ = build_a2a_handler(object(), settings=settings, agent=agent)
    chatkit_service = ChatKitService(object(), agent)

    assert handler.agent_executor.agent is agent
    assert chatkit_service._server._agent is agent


@pytest.mark.asyncio
async def test_chatkit_unwraps_knowledge_agent_output_text() -> None:
    raw_output = '{"text":"排序完成\\n\\n```python\\nprint(1)\\n```","artifacts":[],"input_request":null}'
    assistant_item = AssistantMessageItem(
        id="msg_1",
        thread_id="thr_1",
        created_at=datetime.now(UTC),
        content=[AssistantMessageContent(text=raw_output)],
    )

    async def source() -> AsyncIterator:
        yield ThreadItemUpdatedEvent(
            item_id="msg_1",
            update=AssistantMessageContentPartTextDelta(
                content_index=0,
                delta=raw_output,
            ),
        )
        yield ThreadItemUpdatedEvent(
            item_id="msg_1",
            update=AssistantMessageContentPartDone(
                content_index=0,
                content=AssistantMessageContent(text=raw_output),
            ),
        )
        yield ThreadItemDoneEvent(item=assistant_item)

    events = [event async for event in _normalize_chatkit_events(source())]

    deltas = [
        event.update.delta
        for event in events
        if isinstance(event, ThreadItemUpdatedEvent)
        and isinstance(event.update, AssistantMessageContentPartTextDelta)
    ]
    done_item = next(
        event.item for event in events if isinstance(event, ThreadItemDoneEvent)
    )

    assert deltas == ["排序完成\n\n```python\nprint(1)\n```"]
    assert isinstance(done_item, AssistantMessageItem)
    assert done_item.content[0].text == deltas[0]


@pytest.mark.asyncio
async def test_main_api_chatkit_endpoint_delegates_to_app_service() -> None:
    service = FakeChatKitService()
    app = FastAPI()
    app.state.chatkit_service = service
    app.include_router(api_router)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chatkit",
            content=b'{"type":"threads.list"}',
            headers={"x-user-id": "browser-user"},
        )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert service.body == b'{"type":"threads.list"}'
    assert service.user_id == "browser-user"
