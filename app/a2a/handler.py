"""A2A request handler extensions required by the local streaming contract."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import cast

from a2a.server.context import ServerCallContext
from a2a.server.events import Event
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.request_handlers.request_handler import (
    validate,
    validate_request_params,
)
from a2a.types import SendMessageRequest, Task, TaskState
from a2a.utils.errors import InvalidParamsError
from a2a.utils.task import apply_history_length

from app.a2a.rest_context import STRICT_TASK_LIFECYCLE_KEY


class PersistentWorkingRequestHandler(DefaultRequestHandler):
    """Keep strict SSE streams subscribed while their Task remains WORKING.

    ``DefaultRequestHandlerV2`` ends a request subscription as soon as
    ``AgentExecutor.execute`` returns. Blocking inside the executor would keep
    that HTTP response open, but it would also block the SDK's per-Task producer
    and prevent a continuation request from running. This handler switches the
    completed request subscription to a passive Task subscription instead.
    """

    @validate_request_params
    @validate(
        lambda self: self._agent_card.capabilities.streaming,
        "Streaming is not supported by the agent",
    )
    async def on_message_send_stream(
        self,
        params: SendMessageRequest,
        context: ServerCallContext,
    ) -> AsyncGenerator[Event, None]:
        active_task, request_context = await self._setup_active_task(params, context)
        task_id = cast(str, request_context.task_id)

        async for event in active_task.subscribe(
            request=request_context,
            include_initial_task=False,
        ):
            yield self._prepare_event(task_id, event, params)

        if not context.state.get(STRICT_TASK_LIFECYCLE_KEY, False):
            return

        task = await active_task.get_task()
        if task.status.state != TaskState.TASK_STATE_WORKING:
            return

        try:
            async for event in active_task.subscribe(
                request=None,
                include_initial_task=False,
            ):
                yield self._prepare_event(task_id, event, params)
        except InvalidParamsError:
            # A terminal event can race with the passive subscription setup.
            # In that case the Task is already finished and the stream may end.
            return

    def _prepare_event(
        self,
        task_id: str,
        event: Event,
        params: SendMessageRequest,
    ) -> Event:
        if isinstance(event, Task):
            self._validate_task_id_match(task_id, event.id)
            return apply_history_length(event, params.configuration)
        return event
