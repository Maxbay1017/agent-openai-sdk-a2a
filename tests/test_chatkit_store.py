from datetime import UTC, datetime, timedelta

import pytest
from chatkit.store import NotFoundError
from chatkit.types import ThreadMetadata

from app.chatkit.store import ChatKitRequestContext, InMemoryChatKitStore


def make_thread(thread_id: str, minute: int = 0) -> ThreadMetadata:
    return ThreadMetadata(
        id=thread_id,
        created_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=minute),
    )


@pytest.mark.asyncio
async def test_threads_are_isolated_by_user() -> None:
    store = InMemoryChatKitStore()
    alice = ChatKitRequestContext("alice")
    bob = ChatKitRequestContext("bob")
    thread = make_thread("thr_shared")

    await store.save_thread(thread, alice)

    assert await store.load_thread(thread.id, alice) == thread
    with pytest.raises(NotFoundError):
        await store.load_thread(thread.id, bob)


@pytest.mark.asyncio
async def test_thread_pagination_uses_cursor_and_order() -> None:
    store = InMemoryChatKitStore()
    context = ChatKitRequestContext("local-user")
    for minute in range(3):
        await store.save_thread(make_thread(f"thr_{minute}", minute), context)

    first_page = await store.load_threads(2, None, "desc", context)
    second_page = await store.load_threads(2, first_page.after, "desc", context)

    assert [thread.id for thread in first_page.data] == ["thr_2", "thr_1"]
    assert first_page.has_more is True
    assert first_page.after == "thr_1"
    assert [thread.id for thread in second_page.data] == ["thr_0"]
    assert second_page.has_more is False
