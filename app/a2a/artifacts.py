"""Explicit artifact output types exposed to Remote Agent implementations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class AgentArtifact:
    """One business artifact produced by an Agent.

    ``content`` may be bytes, text, or a JSON-serializable value.  A plain
    text Agent response is not an artifact; an Agent must return this type
    when it intentionally wants the A2A server to persist and report a file.
    """

    content: bytes | str | Any
    filename: str = "result.json"
    media_type: str = "application/json"


@dataclass(frozen=True)
class AgentInputRequest:
    """An explicit request from the Agent for additional user input."""

    prompt: str
    purpose: Literal["user_input"] = "user_input"


@dataclass(frozen=True)
class AgentExecutionResult:
    """Text response plus zero or more explicitly produced artifacts."""

    text: str
    artifacts: tuple[AgentArtifact, ...] = field(default_factory=tuple)
    input_request: AgentInputRequest | None = None
