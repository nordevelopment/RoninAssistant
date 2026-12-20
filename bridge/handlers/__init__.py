"""Aggregated WebSocket command router table across all bridge domains."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket

from bridge.handlers import agents, chat, council, memory, podcasts, tasks

if TYPE_CHECKING:
    from bridge.bridge import AgentBridge

CommandHandler = Callable[["AgentBridge", WebSocket, dict[str, Any]], Awaitable[None]]

COMMAND_HANDLERS: dict[str, CommandHandler] = {
    **chat.HANDLERS,
    **agents.HANDLERS,
    **tasks.HANDLERS,
    **council.HANDLERS,
    **memory.HANDLERS,
    **podcasts.HANDLERS,
}

__all__ = ["COMMAND_HANDLERS", "CommandHandler"]
