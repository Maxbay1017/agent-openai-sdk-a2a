"""FastAPI application factory."""

from __future__ import annotations

from contextlib import asynccontextmanager
from collections.abc import AsyncIterator

from fastapi import FastAPI

from app.a2a import build_a2a_handler, mount_a2a_routes
from app.agents.knowledge_response import build_knowledge_response_agent
from app.agents.runtime import AgentRuntime
from app.api.routes import api_router
from app.chatkit import ChatKitService
from app.config import Settings, get_settings
from app.service.agent_run import AgentRunService
from app.service.logs import AgentLogService


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    runtime = AgentRuntime.create(settings=settings)
    knowledge_agent = build_knowledge_response_agent(
        reasoning_effort=settings.openai_reasoning_effort,
        sandbox=runtime.sandbox_provider is not None,
    )
    chatkit_service = ChatKitService(runtime, knowledge_agent)
    a2a_handler, agent_card = build_a2a_handler(
        runtime,
        settings=settings,
        agent=knowledge_agent,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.runtime = runtime
        app.state.agent_run_service = AgentRunService(runtime)
        app.state.a2a_handler = a2a_handler
        app.state.chatkit_service = chatkit_service
        try:
            yield
        finally:
            await a2a_handler.aclose()
            await runtime.aclose()

    app = FastAPI(title="ai-schedule-openai-a2a", lifespan=lifespan)
    app.state.settings = settings
    app.state.agent_log_service = AgentLogService(
        workspace_root=settings.a2a_workspace_root,
        agent_name=settings.a2a_agent_name,
    )
    app.include_router(api_router)
    mount_a2a_routes(
        app,
        a2a_handler,
        agent_card,
        agent_name=settings.a2a_agent_name,
        settings=settings,
    )
    return app
