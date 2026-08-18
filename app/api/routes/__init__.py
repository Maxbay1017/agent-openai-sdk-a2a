"""API route aggregation."""

from fastapi import APIRouter

from app.api.routes.agent import router as agent_router
from app.api.routes.chatkit import router as chatkit_router
from app.api.routes.log import router as log_router

api_router = APIRouter()
api_router.include_router(agent_router)
api_router.include_router(chatkit_router)
api_router.include_router(log_router)
