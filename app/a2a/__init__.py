"""A2A protocol integration for AgentRuntime."""

from app.a2a.artifacts import AgentArtifact, AgentExecutionResult
from app.a2a.setup import build_a2a_handler, mount_a2a_routes

__all__ = [
    "AgentArtifact",
    "AgentExecutionResult",
    "build_a2a_handler",
    "mount_a2a_routes",
]
