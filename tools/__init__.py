"""Workspace tool package: registry, file operations, shell execution, and agent memory."""

from collections.abc import Collection
from pathlib import Path
from typing import Any

from config import DEFAULT_WORKSPACE
from tools import files as _files  # noqa: F401 - registers file tools
from tools import memory as _memory  # noqa: F401 - registers memory tools
from tools import shell as _shell  # noqa: F401 - registers shell tools
from tools.files import _file_path
from tools.memory import MEMORY_MUTATING_TOOLS
from tools.registry import INTERNAL_TOOL_PARAMS, ToolRegistry, registry

WORKSPACE: Path = DEFAULT_WORKSPACE
TOOLS = registry.get_schemas()


def get_tools_info(dangerous_tools: Collection[str] = ()) -> list[dict[str, Any]]:
    """Return UI metadata for all registered workspace tools."""
    return registry.get_tools_info(dangerous_tools=dangerous_tools)


def call_function(
    tool_call: dict,
    workspace: Path | None = None,
    confirmed: bool = False,
    *,
    memory_store: Any = None,
    agent_name: str | None = None,
    session_id: str | None = None,
) -> str:
    """Execute a tool call inside the given workspace with host-injected runtime context."""
    active_workspace = workspace if workspace is not None else WORKSPACE
    return registry.execute(
        tool_call,
        active_workspace,
        confirmed=confirmed,
        memory_store=memory_store,
        agent_name=agent_name,
        session_id=session_id,
    )


__all__ = [
    "WORKSPACE",
    "TOOLS",
    "INTERNAL_TOOL_PARAMS",
    "MEMORY_MUTATING_TOOLS",
    "ToolRegistry",
    "call_function",
    "get_tools_info",
    "_file_path",
    "registry",
]
