"""Workspace paths and log access for the A2A contract."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


class WorkspacePathError(ValueError):
    """Raised when a protocol path would escape the configured workspace."""


def _safe_segment(value: str, *, name: str) -> str:
    if (
        not value
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
        or ":" in value
        or "\x00" in value
    ):
        raise WorkspacePathError(f"Invalid {name}")
    return value


def validate_workspace_segment(value: str, *, name: str) -> str:
    """Validate one identifier before it is used in the Workspace tree."""

    return _safe_segment(value, name=name)


def normalize_artifact_output_directory(
    value: str,
    *,
    workspace_root: Path,
    context_id: str,
) -> tuple[str, Path]:
    """Validate and resolve ``artifactOutputDirectory``.

    The wire value is a logical workspace path.  The contract uses the
    relative form ``workspace/<contextId>/artifact/<agent>``; the availability
    probe also shows ``/workspace/...``.  The latter is accepted as the same
    logical path, but arbitrary absolute paths are rejected.
    """

    if not isinstance(value, str) or not value.strip():
        raise WorkspacePathError("artifactOutputDirectory must be a non-empty string")

    logical = value.strip()
    if "\\" in logical:
        raise WorkspacePathError(
            "artifactOutputDirectory must use forward slashes"
        )
    if logical.endswith("/"):
        raise WorkspacePathError(
            "artifactOutputDirectory must not end with a slash"
        )
    if logical.startswith("/workspace/"):
        logical = logical[1:]
    if logical.startswith("/") or ":" in logical.split("/")[0]:
        raise WorkspacePathError("artifactOutputDirectory must be workspace-relative")

    parts = PurePosixPath(logical).parts
    if (
        len(parts) != 4
        or parts[0] != "workspace"
        or parts[2] != "artifact"
        or any(part in {"", ".", ".."} for part in parts)
    ):
        raise WorkspacePathError(
            "artifactOutputDirectory must match workspace/<contextId>/artifact/<agent>"
        )
    _safe_segment(parts[1], name="contextId")
    _safe_segment(parts[3], name="remote-agent")
    if parts[1] != _safe_segment(context_id, name="contextId"):
        raise WorkspacePathError(
            "artifactOutputDirectory contextId does not match message.contextId"
        )
    root = workspace_root.resolve()
    resolved = (root / Path(*parts)).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise WorkspacePathError("artifactOutputDirectory escapes workspace") from exc
    return "/".join(parts), resolved


def task_artifact_directory(
    artifact_output_directory: str,
    *,
    task_id: str,
    workspace_root: Path,
    context_id: str,
) -> tuple[str, Path]:
    """Return the logical and local directory for one server Task."""

    logical_root, local_root = normalize_artifact_output_directory(
        artifact_output_directory,
        workspace_root=workspace_root,
        context_id=context_id,
    )
    task_id = _safe_segment(task_id, name="taskId")
    return f"{logical_root}/{task_id}", local_root / task_id


def log_path(
    *,
    workspace_root: Path,
    context_id: str,
    agent_name: str,
) -> Path:
    """Return the context-scoped role log path after validating segments."""

    context_id = _safe_segment(context_id, name="contextId")
    agent_name = _safe_segment(agent_name, name="remote-agent")
    root = workspace_root.resolve()
    path = (root / "workspace" / context_id / "log" / "roles" / f"{agent_name}.log").resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise WorkspacePathError("log path escapes workspace") from exc
    return path


def append_log(
    *,
    workspace_root: Path,
    context_id: str,
    agent_name: str,
    message: str,
) -> None:
    """Append one human-readable line to the context role log."""

    path = log_path(
        workspace_root=workspace_root,
        context_id=context_id,
        agent_name=agent_name,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with path.open("a", encoding="utf-8") as stream:
        stream.write(f"[{timestamp}] {message}\n")


def read_log_lines(
    *,
    workspace_root: Path,
    context_id: str,
    agent_name: str,
) -> list[str]:
    """Read the complete role log, preserving line order and content."""

    path = log_path(
        workspace_root=workspace_root,
        context_id=context_id,
        agent_name=agent_name,
    )
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8") as stream:
        return [line.rstrip("\r\n") for line in stream]
