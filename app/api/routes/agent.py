"""Agent streaming endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.service.agent_run import AgentRunService

router = APIRouter(prefix="/agent", tags=["agent"])


class RunStreamRequest(BaseModel):
    message: str = Field(min_length=1, description="User message sent to the agent")
    run_id: str | None = Field(
        default=None,
        description="Optional sandbox run id; reuse to restore the same snapshot",
    )


def get_agent_run_service(request: Request) -> AgentRunService:
    return request.app.state.agent_run_service


@router.post("/run/stream")
async def run_stream(
    body: RunStreamRequest,
    service: Annotated[AgentRunService, Depends(get_agent_run_service)],
) -> StreamingResponse:
    """Stream agent output to the frontend via Server-Sent Events."""

    async def event_source():
        async for event in service.run_stream(body.message, run_id=body.run_id):
            yield event.encode()

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
