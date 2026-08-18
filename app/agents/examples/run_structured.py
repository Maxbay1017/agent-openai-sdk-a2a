"""Structured output via AgentRuntime + Pydantic ``output_type``.

    python -m app.agents.examples.run_structured
"""

from __future__ import annotations

import asyncio
from enum import Enum

from agents import Agent
from pydantic import BaseModel, Field

from app.agents.client import get_model_provider
from app.agents.runtime import AgentRuntime


class Sentiment(str, Enum):
    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"


class ReviewAnalysis(BaseModel):
    """Schema the model must return as final_output."""

    summary: str = Field(description="一句话概括用户评价")
    sentiment: Sentiment = Field(description="整体情感倾向")
    score: float = Field(ge=0, le=10, description="满意度评分，0-10")
    keywords: list[str] = Field(description="3-5 个关键关键词")


def build_structured_output_agent() -> Agent[None]:
    return Agent(
        name="review_analyzer",
        instructions=(
            "你是产品评价分析助手。根据用户给出的评价文本，"
            "严格按 ReviewAnalysis schema 输出结构化结果，不要输出额外文字。"
        ),
        output_type=ReviewAnalysis,
    )


async def main() -> None:
    agent = build_structured_output_agent()
    prompt = (
        "这款耳机降噪很强，佩戴也舒服，但续航一般，充电盒容易刮花。"
        "整体还算值得买。"
    )

    # Explicitly reuse CustomModelProvider from app.agents.client
    # (proxy / base_url / Responses API).
    async with AgentRuntime.create(model_provider=get_model_provider()) as runtime:
        result = await runtime.run(agent, prompt)
        analysis = result.final_output
        assert isinstance(analysis, ReviewAnalysis)

        print("[structured] type =", type(analysis).__name__)
        print("[structured] summary =", analysis.summary)
        print("[structured] sentiment =", analysis.sentiment.value)
        print("[structured] score =", analysis.score)
        print("[structured] keywords =", analysis.keywords)
        print("[structured] json =", analysis.model_dump_json(indent=2))


if __name__ == "__main__":
    asyncio.run(main())
