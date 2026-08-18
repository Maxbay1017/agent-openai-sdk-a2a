from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # OpenAI-compatible API
    openai_base_url: str
    openai_api_key: str
    openai_model: str = "DeepSeek-V4-Flash"

    # Optional Responses API ``reasoning.effort`` forwarded to the model.
    # When set (e.g. "high"), thinking-capable models stream chain-of-thought
    # events, which the A2A executor marks as messageKind=reasoning (contract 3.7).
    openai_reasoning_effort: str | None = None

    # HTTP proxy & timeout
    http_proxy: str | None = None
    request_timeout_seconds: float = 120.0

    # Sandbox / Docker
    docker_image: str = "python:3.12-slim"
    local_snapshot_path: Path = PROJECT_ROOT / ".snapshots"

    # A2A public base URL written into AgentCard interfaces
    a2a_public_base_url: str = "http://192.168.65.12:8000"

    # Stable kebab-case agent name used as the HTTP path prefix of the
    # A2A endpoint, e.g. http://host:port/{a2a_agent_name}/message:stream
    a2a_agent_name: str = "knowledge-agent"

    # Host root against which logical workspace/... paths from
    # metadata.aiSchedule.artifactOutputDirectory are resolved.
    a2a_workspace_root: Path = PROJECT_ROOT


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
