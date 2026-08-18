"""Stream tokens as they arrive.

    python -m app.agents.examples.run_streamed
"""

from __future__ import annotations

import asyncio

from app.agents.knowledge_response import build_knowledge_response_agent
from app.agents.runtime import AgentRuntime


async def main() -> None:
    agent = build_knowledge_response_agent()

    async with AgentRuntime.create() as runtime:
        streamed = runtime.run_streamed(agent, "你好，请简单打个招呼")
        async for event in streamed.stream_events():
            if event.type == "raw_response_event":
                data = event.data
                if getattr(data, "type", None) == "response.output_text.delta":
                    print(data.delta, end="", flush=True)
        print()
        print("[streamed]", streamed.final_output)


if __name__ == "__main__":
    asyncio.run(main())
