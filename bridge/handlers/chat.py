"""WebSocket command handlers for chat turns, confirmations, reasoning, and chat sessions."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket

from core.images import ImageValidationError, normalize_chat_images
from core.storage import DEFAULT_CHAT_TITLE

if TYPE_CHECKING:
    from bridge.bridge import AgentBridge


async def handle_get_state(bridge: AgentBridge, ws: WebSocket, _data: dict[str, Any]) -> None:
    await ws.send_json({"type": "state", **bridge.get_state()})


async def handle_list_sessions(bridge: AgentBridge, ws: WebSocket, _data: dict[str, Any]) -> None:
    await ws.send_json(bridge.get_sessions_payload())


async def handle_cancel(bridge: AgentBridge, _ws: WebSocket, _data: dict[str, Any]) -> None:
    bridge.resolve_all_confirms(allowed=False)
    bridge.agent.cancel()


async def handle_confirm_response(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    confirm_id = str(data.get("confirm_id") or "")
    allowed = bool(data.get("allowed", False))
    if not confirm_id or not bridge.resolve_confirm(confirm_id, allowed):
        await bridge.send_error(ws, f"Unknown or expired confirm_id: {confirm_id!r}", stage="protocol")
        return
    await bridge.enqueue_broadcast({"type": "confirm_resolved", "confirm_id": confirm_id, "allowed": allowed})


async def handle_clear(bridge: AgentBridge, ws: WebSocket, _data: dict[str, Any]) -> None:
    if bridge.is_busy():
        await bridge.send_error(ws, "Cannot clear history while agent is running")
        return
    session_id = bridge.get_active_session_id()
    bridge.agent.clear_history()
    bridge.store.save_messages(session_id, [])
    await bridge.enqueue_broadcast({"type": "cleared"})
    await bridge.enqueue_broadcast(bridge.get_sessions_payload())
    await bridge.enqueue_broadcast({"type": "state", **bridge.get_state()})


async def handle_set_reasoning(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    level = str(data.get("level") or "").strip().lower()
    if level not in bridge.VALID_REASONING_LEVELS:
        allowed_levels = ", ".join(sorted(bridge.VALID_REASONING_LEVELS))
        await bridge.send_error(
            ws,
            f"Invalid reasoning level {level!r}. Allowed: {allowed_levels}",
            stage="protocol",
        )
        return
    session_id = bridge.get_active_session_id()
    bridge.agent.reasoning_level = level
    bridge.store.update_reasoning_level(session_id, level)
    await bridge.enqueue_broadcast(bridge.get_sessions_payload())
    await bridge.enqueue_broadcast({"type": "state", **bridge.get_state()})


async def handle_new_chat(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    if bridge.is_busy():
        await bridge.send_error(ws, "Cannot switch chat while agent is running")
        return
    title = str(data.get("title") or DEFAULT_CHAT_TITLE)
    session = bridge.store.create_session(title=title, reasoning_level=bridge.agent.reasoning_level)
    bridge.set_active_session_id(session["id"])
    bridge.agent.clear_history()
    await bridge.enqueue_broadcast(bridge.get_sessions_payload())
    await bridge.enqueue_broadcast(bridge.get_history_payload())
    await bridge.enqueue_broadcast({"type": "state", **bridge.get_state()})


async def handle_switch_chat(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    target_id = str(data.get("session_id") or "").strip()
    if bridge.is_busy():
        await bridge.send_error(ws, "Cannot switch chat while agent is running")
        return
    session = bridge.store.get_session(target_id)
    if session is None:
        await bridge.send_error(ws, f"Unknown session_id: {target_id!r}", stage="protocol")
        return
    bridge.set_active_session_id(target_id)
    bridge.agent.clear_history()
    bridge.agent.messages = bridge.store.load_messages(target_id)
    bridge.agent.session_summary = str(session.get("summary") or "")
    bridge.agent.reasoning_level = session["reasoning_level"]
    await bridge.enqueue_broadcast(bridge.get_sessions_payload())
    await bridge.enqueue_broadcast(bridge.get_history_payload())
    await bridge.enqueue_broadcast({"type": "state", **bridge.get_state()})


async def handle_delete_chat(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    target_id = str(data.get("session_id") or "").strip()
    if bridge.is_busy():
        await bridge.send_error(ws, "Cannot delete chat while agent is running")
        return
    active_id = bridge.get_active_session_id()
    if not bridge.store.delete_session(target_id):
        await bridge.send_error(ws, f"Unknown session_id: {target_id!r}", stage="protocol")
        return
    if target_id == active_id:
        remaining = bridge.store.list_sessions()
        next_session = (
            remaining[0]
            if remaining
            else bridge.store.create_session(reasoning_level=bridge.agent.reasoning_level)
        )
        bridge.set_active_session_id(next_session["id"])
        bridge.agent.clear_history()
        bridge.agent.messages = bridge.store.load_messages(next_session["id"])
        bridge.agent.session_summary = str(next_session.get("summary") or "")
        bridge.agent.reasoning_level = next_session["reasoning_level"]
        await bridge.enqueue_broadcast(bridge.get_history_payload())
    await bridge.enqueue_broadcast(bridge.get_sessions_payload())
    await bridge.enqueue_broadcast({"type": "state", **bridge.get_state()})


async def handle_chat(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    raw_text = data.get("text")
    if raw_text is None:
        text = ""
    elif isinstance(raw_text, str):
        text = raw_text
    else:
        await bridge.send_error(ws, "Field 'text' must be a string", stage="protocol")
        return

    raw_images = data.get("images")
    if not text.strip() and not raw_images:
        await bridge.send_error(ws, "Field 'text' must be a non-empty string", stage="protocol")
        return

    if bridge.is_busy():
        await bridge.send_error(ws, "Agent is already busy")
        return

    if hasattr(bridge.agent, "is_configured") and not bridge.agent.is_configured():
        missing = ", ".join(bridge.agent.get_missing_config())
        await bridge.send_error(
            ws,
            f"LLM API is not configured (missing: {missing}). Open Settings to add your API key.",
            stage="config",
        )
        return

    normalized_images: list[str] = []
    if raw_images is not None:
        try:
            normalized_images = await asyncio.to_thread(normalize_chat_images, raw_images)
        except ImageValidationError as exc:
            await bridge.send_error(ws, str(exc), stage="protocol")
            return

    if not text.strip() and not normalized_images:
        await bridge.send_error(ws, "Field 'text' must be a non-empty string", stage="protocol")
        return

    detailed = bool(data.get("detailed", False))
    if not bridge.start_chat_turn(text=text, detailed=detailed, images=normalized_images or None):
        await bridge.send_error(ws, "Agent is already busy")


HANDLERS = {
    "get_state": handle_get_state,
    "list_sessions": handle_list_sessions,
    "cancel": handle_cancel,
    "confirm_response": handle_confirm_response,
    "clear": handle_clear,
    "set_reasoning": handle_set_reasoning,
    "new_chat": handle_new_chat,
    "switch_chat": handle_switch_chat,
    "delete_chat": handle_delete_chat,
    "chat": handle_chat,
}
