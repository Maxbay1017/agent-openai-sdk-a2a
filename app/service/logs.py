"""Context-scoped Remote Agent log service."""

from __future__ import annotations

from pathlib import Path

from app.a2a.workspace import WorkspacePathError, read_log_lines


class AgentLogService:
    def __init__(self, *, workspace_root: Path, agent_name: str) -> None:
        self.workspace_root = workspace_root
        self.agent_name = agent_name

    def get_context_logs(self, context_id: str) -> dict:
        try:
            lines = read_log_lines(
                workspace_root=self.workspace_root,
                context_id=context_id,
                agent_name=self.agent_name,
            )
        except (OSError, WorkspacePathError) as exc:
            return {
                "status": "failed",
                "data": {self.agent_name: [f"日志读取失败：{exc}"]},
            }
        return {"status": "success", "data": {self.agent_name: lines}}

