"""WebSocket command handlers for agent profiles and persisted runtime settings."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import WebSocket

import config
from bridge.presenters import mask_api_url
from core.agent import normalize_api_key, normalize_api_url
from core.profiles import is_valid_agent_name

if TYPE_CHECKING:
    from bridge.bridge import AgentBridge


async def handle_list_agents(bridge: AgentBridge, ws: WebSocket, _data: dict[str, Any]) -> None:
    await ws.send_json(bridge.get_agents_payload())


async def handle_set_agent(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    name = str(data.get("name") or "").strip()
    if not is_valid_agent_name(name):
        await bridge.send_error(ws, f"Invalid agent name: {name!r}", stage="protocol")
        return
    if bridge.is_busy():
        await bridge.send_error(ws, "Cannot switch agent while agent is running")
        return
    if not bridge.profile_store.exists(name):
        await bridge.send_error(ws, f"Unknown agent: {name!r}", stage="protocol")
        return
    bridge.agent.agent_name = name
    bridge.store.update_settings({"agent_name": name})
    await bridge.enqueue_broadcast(bridge.get_agents_payload())
    await bridge.enqueue_broadcast({"type": "state", **bridge.get_state()})


async def handle_save_agent(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    name = str(data.get("name") or "").strip()
    prompt = str(data.get("prompt") or "").strip()
    activate = bool(data.get("activate", False))
    has_display_name = "display_name" in data
    raw_display_name = data.get("display_name")
    if has_display_name and raw_display_name is not None and not isinstance(raw_display_name, str):
        await bridge.send_error(ws, "Agent name must be a string", stage="protocol")
        return
    if not is_valid_agent_name(name):
        await bridge.send_error(
            ws,
            "Имя агента должно содержать 1–40 латинских букв, цифр, '-' или '_'",
            stage="protocol",
        )
        return
    if not prompt:
        await bridge.send_error(ws, "Системная инструкция агента не может быть пустой", stage="protocol")
        return
    if activate and bridge.is_busy():
        await bridge.send_error(ws, "Cannot switch agent while agent is running")
        return
    try:
        if has_display_name:
            bridge.profile_store.save_profile(
                name=name,
                prompt=prompt,
                display_name=raw_display_name,
            )
        else:
            bridge.profile_store.save_profile(name=name, prompt=prompt)
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="protocol")
        return
    if activate:
        bridge.agent.agent_name = name
        bridge.store.update_settings({"agent_name": name})
    await bridge.enqueue_broadcast(bridge.get_agents_payload())
    if activate:
        await bridge.enqueue_broadcast({"type": "state", **bridge.get_state()})


async def handle_delete_agent(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    name = str(data.get("name") or "").strip()
    if not is_valid_agent_name(name) or name == "main":
        await bridge.send_error(ws, "Нельзя удалить базового агента main", stage="protocol")
        return
    active_name = getattr(bridge.agent, "agent_name", "main")
    if bridge.is_busy() and name == active_name:
        await bridge.send_error(ws, "Cannot delete active agent while agent is running")
        return
    try:
        bridge.profile_store.delete_profile(name)
    except (ValueError, FileNotFoundError) as exc:
        await bridge.send_error(ws, str(exc), stage="protocol")
        return
    if active_name == name:
        bridge.agent.agent_name = "main"
        bridge.store.update_settings({"agent_name": "main"})
    await bridge.enqueue_broadcast(bridge.get_agents_payload())
    await bridge.enqueue_broadcast({"type": "state", **bridge.get_state()})


async def handle_get_settings(bridge: AgentBridge, ws: WebSocket, _data: dict[str, Any]) -> None:
    await ws.send_json(bridge.get_settings_payload())


async def handle_update_settings(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    if bridge.is_busy():
        await bridge.send_error(ws, "Cannot update settings while agent is running")
        return
    session_id = bridge.get_active_session_id()

    updates: dict[str, Any] = {}
    if "model" in data:
        model = str(data.get("model") or "").strip()
        if not model:
            await bridge.send_error(ws, "Модель не может быть пустой", stage="protocol")
            return
        updates["model"] = model

    if "reasoning_level" in data:
        level = str(data.get("reasoning_level") or "").strip().lower()
        if level not in bridge.VALID_REASONING_LEVELS:
            await bridge.send_error(ws, f"Invalid reasoning level: {level!r}", stage="protocol")
            return
        updates["reasoning_level"] = level

    if "temperature" in data:
        try:
            temp = float(data["temperature"])
        except (TypeError, ValueError):
            await bridge.send_error(ws, "Температура должна быть числом от 0 до 2", stage="protocol")
            return
        if not (0.0 <= temp <= 2.0):
            await bridge.send_error(ws, "Температура должна быть в диапазоне 0.0–2.0", stage="protocol")
            return
        updates["temperature"] = temp

    if "max_tool_rounds" in data:
        try:
            rounds = int(data["max_tool_rounds"])
        except (TypeError, ValueError):
            await bridge.send_error(ws, "Лимит раундов должен быть целым числом", stage="protocol")
            return
        if not (1 <= rounds <= 30):
            await bridge.send_error(ws, "Лимит раундов должен быть от 1 до 30", stage="protocol")
            return
        updates["max_tool_rounds"] = rounds

    if "max_history_turns" in data:
        try:
            turns = int(data["max_history_turns"])
        except (TypeError, ValueError):
            await bridge.send_error(ws, "Лимит истории должен быть целым числом", stage="protocol")
            return
        if not (1 <= turns <= 200):
            await bridge.send_error(ws, "Лимит истории должен быть от 1 до 200", stage="protocol")
            return
        updates["max_history_turns"] = turns

    if "api_url" in data:
        raw_api_url = data.get("api_url")
        if not isinstance(raw_api_url, str):
            await bridge.send_error(ws, "API endpoint must be a valid http:// or https:// URL", stage="protocol")
            return
        try:
            normalized_api_url = normalize_api_url(raw_api_url)
        except ValueError as exc:
            await bridge.send_error(ws, str(exc), stage="protocol")
            return
        current_api_url = getattr(bridge.agent, "api_url", None) or config.API_URL
        if normalized_api_url != mask_api_url(current_api_url):
            updates["api_url"] = normalized_api_url

    new_api_key: str | None = None
    if "api_key" in data:
        raw_api_key = data.get("api_key")
        if raw_api_key is not None and not isinstance(raw_api_key, str):
            await bridge.send_error(ws, "API key must be a string", stage="protocol")
            return
        if isinstance(raw_api_key, str) and raw_api_key.strip():
            try:
                new_api_key = normalize_api_key(raw_api_key)
            except ValueError as exc:
                await bridge.send_error(ws, str(exc), stage="protocol")
                return

    if new_api_key is not None or "api_url" in updates:
        close_previous = not (
            bridge.council_runner.is_running or bridge.podcast_runner.is_running
        )
        try:
            bridge.agent.update_api_config(
                api_key=new_api_key,
                api_url=updates.get("api_url"),
                close_previous=close_previous,
            )
        except Exception as exc:
            await bridge.send_error(ws, f"Failed to update API configuration: {exc}", stage="server")
            return

    env_updates: dict[str, str] = {}
    if new_api_key is not None:
        env_updates["AI_API_KEY"] = new_api_key
    if "api_url" in updates:
        env_updates["AI_API_URL"] = updates["api_url"]
    elif new_api_key is not None:
        active_url = str(getattr(bridge.agent, "api_url", None) or config.API_URL or "").strip()
        if active_url:
            env_updates["AI_API_URL"] = active_url
    if "model" in updates:
        env_updates["AI_MODEL"] = updates["model"]
    elif new_api_key is not None:
        active_model = str(getattr(bridge.agent, "model", None) or config.AI_MODEL or "").strip()
        if active_model:
            env_updates["AI_MODEL"] = active_model
    if env_updates:
        try:
            config.update_env_file(bridge.env_file, env_updates)
        except OSError as exc:
            await bridge.send_error(ws, f"Failed to write .env file: {exc}", stage="server")
            return

    if "model" in updates:
        bridge.agent.model = updates["model"]
    if "temperature" in updates:
        bridge.agent.temperature = updates["temperature"]
    if "max_tool_rounds" in updates:
        bridge.agent.max_tool_rounds = updates["max_tool_rounds"]
    if "max_history_turns" in updates:
        bridge.agent.max_history_turns = updates["max_history_turns"]
    if "reasoning_level" in updates:
        bridge.agent.reasoning_level = updates["reasoning_level"]
        bridge.store.update_reasoning_level(session_id, updates["reasoning_level"])

    if updates:
        bridge.store.update_settings(updates)
    await bridge.enqueue_broadcast(bridge.get_settings_payload())
    await bridge.enqueue_broadcast(bridge.get_sessions_payload())
    await bridge.enqueue_broadcast({"type": "state", **bridge.get_state()})


HANDLERS = {
    "list_agents": handle_list_agents,
    "set_agent": handle_set_agent,
    "save_agent": handle_save_agent,
    "delete_agent": handle_delete_agent,
    "get_settings": handle_get_settings,
    "update_settings": handle_update_settings,
}
