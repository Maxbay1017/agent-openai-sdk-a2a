"""Process-local ChatKit store adapter for the minimal chat example."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TypeVar

from chatkit.store import NotFoundError, Store
from chatkit.types import Attachment, Page, ThreadItem, ThreadMetadata


@dataclass(frozen=True, slots=True)
class ChatKitRequestContext:
    """Identity propagated through one ChatKit request."""

    user_id: str


T = TypeVar("T")


class InMemoryChatKitStore(Store[ChatKitRequestContext]):
    """In-memory Store adapter with per-user thread isolation.

    This is intentionally suitable only for the minimal local example. Data is
    cleared whenever the backend process restarts.
    """

    def __init__(self) -> None:
        self._threads: dict[str, dict[str, ThreadMetadata]] = defaultdict(dict)
        self._items: dict[tuple[str, str], list[ThreadItem]] = defaultdict(list)
        self._attachments: dict[str, dict[str, Attachment]] = defaultdict(dict)

    async def load_thread(
        self, thread_id: str, context: ChatKitRequestContext
    ) -> ThreadMetadata:
        thread = self._threads[context.user_id].get(thread_id)
        if thread is None:
            raise NotFoundError(f"Thread {thread_id} was not found")
        return thread

    async def save_thread(
        self, thread: ThreadMetadata, context: ChatKitRequestContext
    ) -> None:
        self._threads[context.user_id][thread.id] = thread

    async def load_threads(
        self,
        limit: int,
        after: str | None,
        order: str,
        context: ChatKitRequestContext,
    ) -> Page[ThreadMetadata]:
        return self._page(
            list(self._threads[context.user_id].values()),
            after=after,
            limit=limit,
            order=order,
            sort_key=lambda thread: thread.created_at,
            cursor_key=lambda thread: thread.id,
        )

    async def load_thread_items(
        self,
        thread_id: str,
        after: str | None,
        limit: int,
        order: str,
        context: ChatKitRequestContext,
    ) -> Page[ThreadItem]:
        await self.load_thread(thread_id, context)
        return self._page(
            self._items[(context.user_id, thread_id)],
            after=after,
            limit=limit,
            order=order,
            sort_key=lambda item: item.created_at,
            cursor_key=lambda item: item.id,
        )

    async def add_thread_item(
        self,
        thread_id: str,
        item: ThreadItem,
        context: ChatKitRequestContext,
    ) -> None:
        await self.load_thread(thread_id, context)
        self._items[(context.user_id, thread_id)].append(item)

    async def save_item(
        self,
        thread_id: str,
        item: ThreadItem,
        context: ChatKitRequestContext,
    ) -> None:
        await self.load_thread(thread_id, context)
        items = self._items[(context.user_id, thread_id)]
        for index, existing in enumerate(items):
            if existing.id == item.id:
                items[index] = item
                return
        items.append(item)

    async def load_item(
        self,
        thread_id: str,
        item_id: str,
        context: ChatKitRequestContext,
    ) -> ThreadItem:
        await self.load_thread(thread_id, context)
        for item in self._items[(context.user_id, thread_id)]:
            if item.id == item_id:
                return item
        raise NotFoundError(f"Item {item_id} was not found in thread {thread_id}")

    async def delete_thread(
        self, thread_id: str, context: ChatKitRequestContext
    ) -> None:
        await self.load_thread(thread_id, context)
        del self._threads[context.user_id][thread_id]
        self._items.pop((context.user_id, thread_id), None)

    async def delete_thread_item(
        self,
        thread_id: str,
        item_id: str,
        context: ChatKitRequestContext,
    ) -> None:
        await self.load_thread(thread_id, context)
        items = self._items[(context.user_id, thread_id)]
        self._items[(context.user_id, thread_id)] = [
            item for item in items if item.id != item_id
        ]

    async def save_attachment(
        self, attachment: Attachment, context: ChatKitRequestContext
    ) -> None:
        self._attachments[context.user_id][attachment.id] = attachment

    async def load_attachment(
        self, attachment_id: str, context: ChatKitRequestContext
    ) -> Attachment:
        attachment = self._attachments[context.user_id].get(attachment_id)
        if attachment is None:
            raise NotFoundError(f"Attachment {attachment_id} was not found")
        return attachment

    async def delete_attachment(
        self, attachment_id: str, context: ChatKitRequestContext
    ) -> None:
        self._attachments[context.user_id].pop(attachment_id, None)

    @staticmethod
    def _page(
        rows: Sequence[T],
        *,
        after: str | None,
        limit: int,
        order: str,
        sort_key: Callable[[T], object],
        cursor_key: Callable[[T], str],
    ) -> Page[T]:
        ordered = sorted(rows, key=sort_key, reverse=order == "desc")
        start = 0
        if after is not None:
            start = next(
                (
                    index + 1
                    for index, row in enumerate(ordered)
                    if cursor_key(row) == after
                ),
                len(ordered),
            )

        data = ordered[start : start + limit]
        has_more = start + limit < len(ordered)
        next_after = cursor_key(data[-1]) if has_more and data else None
        return Page(data=data, has_more=has_more, after=next_after)
