"""Remote Agent Log API."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.service.logs import AgentLogService

router = APIRouter(prefix="/api/log", tags=["log"])


def get_log_service(request: Request) -> AgentLogService:
    return request.app.state.agent_log_service


@router.get("/{context_id}")
async def get_context_log(
    context_id: str,
    service: Annotated[AgentLogService, Depends(get_log_service)],
) -> dict:
    """Return all role-log lines for one A2A context."""

    return service.get_context_logs(context_id)

