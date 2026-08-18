"""Wire A2A request handler and FastAPI routes.

Endpoint layout follows ``docs/a2a-minimal-api-contract.zh - 初稿1.2.md``:

- New convention: ``POST {baseurl}/message:stream`` where ``{baseurl}`` is
  ``http://host:port/<agent-name>`` (no ``/a2a`` segment). The Agent Card is
  additionally served at ``/<agent-name>/.well-known/agent-card.json`` so the
  official SDK client can resolve it from the interface URL.
- Legacy mounts (``/a2a/rest``, ``/a2a/jsonrpc``) stay available for existing
  clients that still advertise the old card URL.
"""

from __future__ import annotations

from typing import Any

from agents import Agent
from fastapi import FastAPI
from starlette.routing import Mount

from a2a.server.routes import (
    add_a2a_routes_to_fastapi,
    create_agent_card_routes,
    create_jsonrpc_routes,
    create_rest_routes,
)
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCard

from app.a2a.card import build_agent_card
from app.a2a.context_builder import ClientIdTrackingRequestContextBuilder
from app.a2a.executor import KnowledgeAgentExecutor
from app.a2a.handler import PersistentWorkingRequestHandler
from app.a2a.rest_context import DefaultVersionServerCallContextBuilder
from app.agents.knowledge_response import build_knowledge_response_agent
from app.agents.runtime import AgentRuntime
from app.config import Settings, get_settings

AGENT_CARD_WELL_KNOWN_PATH = "/.well-known/agent-card.json"


def build_a2a_handler(
    runtime: AgentRuntime,
    *,
    settings: Settings | None = None,
    agent: Agent[Any] | None = None,
) -> tuple[PersistentWorkingRequestHandler, AgentCard]:
    settings = settings or get_settings()
    agent = agent if agent is not None else build_knowledge_response_agent()
    agent_card = build_agent_card(
        public_base_url=settings.a2a_public_base_url,
        agent_name=settings.a2a_agent_name,
    )
    task_store = InMemoryTaskStore()
    handler = PersistentWorkingRequestHandler(
        agent_executor=KnowledgeAgentExecutor(
            runtime,
            workspace_root=settings.a2a_workspace_root,
            agent_name=settings.a2a_agent_name,
            agent=agent,
        ),
        task_store=task_store,
        agent_card=agent_card,
        request_context_builder=ClientIdTrackingRequestContextBuilder(
            should_populate_referred_tasks=False,
            task_store=task_store,
        ),
    )
    return handler, agent_card


def mount_a2a_routes(
    app: FastAPI,
    handler: PersistentWorkingRequestHandler,
    agent_card: AgentCard,
    *,
    agent_name: str | None = None,
    settings: Settings | None = None,
) -> None:
    settings = settings or get_settings()
    agent_name = agent_name or settings.a2a_agent_name

    add_a2a_routes_to_fastapi(
        app,
        # Card at the well-known root path and under the agent prefix, so
        # both <host>/.well-known/agent-card.json and
        # <host>/<agent-name>/.well-known/agent-card.json resolve.
        agent_card_routes=create_agent_card_routes(agent_card=agent_card)
        + create_agent_card_routes(
            agent_card=agent_card,
            card_url=f"/{agent_name}{AGENT_CARD_WELL_KNOWN_PATH}",
        ),
        jsonrpc_routes=create_jsonrpc_routes(
            request_handler=handler,
            rpc_url="/a2a/jsonrpc",
        ),
        rest_routes=_rest_routes_without_tenant_mounts(
            # New convention: <agent-name> as HTTP path prefix.
            create_rest_routes(
                request_handler=handler,
                path_prefix=f"/{agent_name}",
                context_builder=DefaultVersionServerCallContextBuilder(),
            )
            +
            # Legacy mount kept for existing clients.
            create_rest_routes(
                request_handler=handler,
                path_prefix="/a2a/rest",
                context_builder=DefaultVersionServerCallContextBuilder(),
            )
        ),
    )


def _rest_routes_without_tenant_mounts(routes):
    """Drop the ``/{tenant}`` Mounts created by ``create_rest_routes``.

    Starlette >= 1.0 returns Match.FULL from Mount.matches as soon as the
    mount prefix matches, so two mounts with the same ``/{tenant}`` path (one
    per REST prefix) shadow each other's routes: the first mount swallows the
    other prefix's requests. The tenant-scoped URLs are not used by this
    project, so only the concrete prefixed routes are registered.
    """
    return [route for route in routes if not isinstance(route, Mount)]
