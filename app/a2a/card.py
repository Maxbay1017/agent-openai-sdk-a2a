"""A2A AgentCard factory.

The card follows the project convention from
``docs/a2a-minimal-api-contract.zh - 初稿1.2.md``:
``supportedInterfaces[].url`` is the
full A2A base URL (``http://host:port/<agent-name>``) and the official SDK
client appends the operation path (``/message:stream``) to it.
"""

from __future__ import annotations

from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
)


def build_agent_card(*, public_base_url: str, agent_name: str) -> AgentCard:
    base = public_base_url.rstrip("/")
    agent_base_url = f"{base}/{agent_name}"
    return AgentCard(
        name="ai-schedule-knowledge-agent",
        description=(
            "Coding and knowledge assistant backed by OpenAI Agents SDK "
            "with Docker sandbox support."
        ),
        version="0.1.0",
        capabilities=AgentCapabilities(streaming=True, push_notifications=False),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain", "application/json"],
        skills=[
            AgentSkill(
                id="knowledge_response",
                name="Knowledge Response",
                description=(
                    "Answer questions and perform coding tasks in a sandboxed workspace."
                ),
                tags=["coding", "knowledge", "sandbox"],
                examples=["帮我解释这段代码", "你好"],
                input_modes=["text/plain"],
                output_modes=["text/plain", "application/json"],
            )
        ],
        supported_interfaces=[
            # New convention: the agent name is the HTTP path prefix and the
            # SDK appends /message:stream to this URL.
            AgentInterface(
                protocol_binding="HTTP+JSON",
                protocol_version="1.0",
                url=agent_base_url,
            ),
            # Legacy mounts kept for existing clients; the old card URL
            # already includes the REST path prefix.
            AgentInterface(
                protocol_binding="HTTP+JSON",
                protocol_version="1.0",
                url=f"{base}/a2a/rest",
            ),
            AgentInterface(
                protocol_binding="JSONRPC",
                protocol_version="1.0",
                url=f"{base}/a2a/jsonrpc",
            ),
        ],
    )
