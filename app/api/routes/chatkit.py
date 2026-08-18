"""HTTP adapter for the ChatKit server protocol."""

from __future__ import annotations

from typing import Annotated

from chatkit.server import StreamingResult
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse

from app.chatkit import ChatKitService

router = APIRouter(tags=["chatkit"])


def get_chatkit_service(request: Request) -> ChatKitService:
    return request.app.state.chatkit_service


@router.post("/chatkit", response_model=None)
async def chatkit_endpoint(
    request: Request,
    service: Annotated[ChatKitService, Depends(get_chatkit_service)],
) -> Response:
    user_id = request.headers.get("x-user-id", "local-browser-user")
    result = await service.process(await request.body(), user_id=user_id)
    if isinstance(result, StreamingResult):
        return StreamingResponse(result, media_type="text/event-stream")
    return Response(content=result.json, media_type="application/json")
