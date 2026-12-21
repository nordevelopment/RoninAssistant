"""WebSocket command handlers for AI Council personas and council runs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import WebSocket

if TYPE_CHECKING:
    from bridge.bridge import AgentBridge


async def handle_list_council_personas(bridge: AgentBridge, ws: WebSocket, _data: dict[str, Any]) -> None:
    await ws.send_json(bridge.get_council_personas_payload())


async def handle_save_council_persona(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    persona_id_raw = data.get("id")
    persona_id = str(persona_id_raw).strip() if persona_id_raw not in (None, "") else None
    name = str(data.get("name") or "")
    role = str(data.get("role") or "")
    prompt = str(data.get("prompt") or "")
    model = str(data.get("model") or "")
    color = str(data.get("color") or "blue")
    try:
        saved = bridge.council_store.save_persona(
            persona_id=persona_id,
            name=name,
            role=role,
            prompt=prompt,
            model=model,
            color=color,
        )
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="protocol")
        return
    await bridge.enqueue_broadcast(bridge.get_council_personas_payload())
    await ws.send_json({"type": "council_persona_saved", "persona": saved})


async def handle_delete_council_persona(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    persona_id = str(data.get("id") or "").strip()
    if not persona_id:
        await bridge.send_error(ws, "Не указан идентификатор персонажа", stage="protocol")
        return
    try:
        deleted = bridge.council_store.delete_persona(persona_id)
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="protocol")
        return
    if not deleted:
        await bridge.send_error(ws, f"Неизвестный персонаж: {persona_id!r}", stage="protocol")
        return
    await bridge.enqueue_broadcast(bridge.get_council_personas_payload())


async def handle_list_councils(bridge: AgentBridge, ws: WebSocket, _data: dict[str, Any]) -> None:
    await ws.send_json(bridge.get_councils_payload())


async def handle_get_council(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    council_id = str(data.get("council_id") or "").strip()
    council = bridge.council_store.get_council(council_id)
    if council is None:
        await bridge.send_error(ws, f"Неизвестный совет: {council_id!r}", stage="protocol")
        return
    await ws.send_json({"type": "council_detail", "council": council})


async def handle_start_council(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    question = str(data.get("question") or "").strip()
    raw_ids = data.get("persona_ids")
    persona_ids = [str(item) for item in raw_ids] if isinstance(raw_ids, list) else []
    moderator_raw = data.get("moderator_id")
    moderator_id = str(moderator_raw).strip() if moderator_raw not in (None, "") else None
    if not question:
        await bridge.send_error(ws, "Введите вопрос для совета", stage="protocol")
        return
    if hasattr(bridge.agent, "is_configured") and not bridge.agent.is_configured():
        missing = ", ".join(bridge.agent.get_missing_config())
        await bridge.send_error(
            ws,
            f"LLM API is not configured (missing: {missing}). Open Settings to add your API key.",
            stage="config",
        )
        return
    try:
        started = bridge.start_council_run(
            question=question,
            persona_ids=persona_ids,
            moderator_id=moderator_id,
        )
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="protocol")
        return
    if not started:
        await bridge.send_error(ws, "Совет ИИ уже выполняется", stage="protocol")


async def handle_cancel_council(bridge: AgentBridge, _ws: WebSocket, _data: dict[str, Any]) -> None:
    bridge.council_runner.cancel()


async def handle_delete_council(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    council_id = str(data.get("council_id") or "").strip()
    if council_id and council_id == bridge.council_runner.running_council_id:
        await bridge.send_error(ws, "Нельзя удалить выполняющийся совет", stage="protocol")
        return
    if not bridge.council_store.delete_council(council_id):
        await bridge.send_error(ws, f"Неизвестный совет: {council_id!r}", stage="protocol")
        return
    await bridge.enqueue_broadcast(bridge.get_councils_payload())


HANDLERS = {
    "list_council_personas": handle_list_council_personas,
    "save_council_persona": handle_save_council_persona,
    "delete_council_persona": handle_delete_council_persona,
    "list_councils": handle_list_councils,
    "get_council": handle_get_council,
    "start_council": handle_start_council,
    "cancel_council": handle_cancel_council,
    "delete_council": handle_delete_council,
}
