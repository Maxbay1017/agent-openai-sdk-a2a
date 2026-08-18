"""Basic async run with automatic resource cleanup via ``async with``.

    python -m app.agents.examples.run
"""

from __future__ import annotations

import asyncio

from app.agents.knowledge_response import build_knowledge_response_agent
from app.agents.runtime import AgentRuntime


async def main() -> None:
    agent = build_knowledge_response_agent()

    async with AgentRuntime.create() as runtime:
        result = await runtime.run(agent, "用一句话介绍你自己")
        print("[run]", result.final_output)


if __name__ == "__main__":
    asyncio.run(main())
