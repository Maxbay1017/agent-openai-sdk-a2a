"""Structured final output contract for the SandboxAgent."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SandboxArtifactReference(BaseModel):
    """A business artifact that the Agent explicitly produced in its workspace."""

    path: str = Field(
        min_length=1,
        description="Workspace-relative path of an existing sandbox file.",
    )
    filename: str | None = Field(
        default=None,
        description="Optional A2A artifact filename; defaults to the path basename.",
    )
    media_type: str = Field(default="application/octet-stream", min_length=1)


class AgentInputRequestOutput(BaseModel):
    """An explicit request to pause the A2A Task for user input."""

    prompt: str = Field(min_length=1)


class KnowledgeAgentOutput(BaseModel):
    """Final SandboxAgent response consumed by the A2A executor."""

    text: str
    artifacts: list[SandboxArtifactReference] = Field(default_factory=list)
    input_request: AgentInputRequestOutput | None = None
