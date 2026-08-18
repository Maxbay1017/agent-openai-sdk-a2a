from __future__ import annotations

import httpx
from agents import Model, ModelProvider
from agents.models.openai_provider import OpenAIProvider
from openai import AsyncOpenAI

from app.config import Settings, get_settings


class CustomModelProvider(ModelProvider):
    """OpenAI-compatible provider with proxy support.

    Uses the Responses API so SandboxAgent hosted tools (apply_patch, shell, …)
    are supported.
    """

    def __init__(self, settings: Settings, *, use_responses: bool = True):
        self.settings = settings
        self.http_client = httpx.AsyncClient(
            proxy=settings.http_proxy,
            timeout=settings.request_timeout_seconds,
        )
        self.openai_client = AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            http_client=self.http_client,
        )
        self._provider = OpenAIProvider(
            openai_client=self.openai_client,
            use_responses=use_responses,
        )

    def get_model(self, model_name: str | None) -> Model:
        return self._provider.get_model(model_name or self.settings.openai_model)

    async def aclose(self) -> None:
        await self.http_client.aclose()


def get_model_provider(settings: Settings | None = None) -> CustomModelProvider:
    return CustomModelProvider(settings=settings or get_settings())
