"""Synchronous convenience wrapper (needs an explicit aclose).

    python -m app.agents.examples.run_sync
"""

from __future__ import annotations

import asyncio

from app.agents.knowledge_response import build_knowledge_response_agent
from app.agents.runtime import AgentRuntime


def main() -> None:
    agent = build_knowledge_response_agent()
    runtime = AgentRuntime.create()
    try:
        result = runtime.run_sync(agent, "1+1等于几？只回答数字")
        print("[run_sync]", result.final_output)
    finally:
        asyncio.run(runtime.aclose())


if __name__ == "__main__":
    main()
