"""WebSocket command handlers for AI Podcast generation and episode management."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import WebSocket

if TYPE_CHECKING:
    from bridge.bridge import AgentBridge


async def handle_list_podcasts(bridge: AgentBridge, ws: WebSocket, _data: dict[str, Any]) -> None:
    await ws.send_json(bridge.get_podcasts_payload())


async def handle_get_podcast(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    podcast_id = str(data.get("podcast_id") or "").strip()
    podcast = bridge.podcast_store.get_podcast(podcast_id)
    if podcast is None:
        await bridge.send_error(ws, f"Неизвестный выпуск подкаста: {podcast_id!r}", stage="podcast")
        return
    await ws.send_json({"type": "podcast_detail", "podcast": podcast})


async def handle_start_podcast(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    topic = str(data.get("topic") or "").strip()
    raw_uploads = data.get("upload_ids")
    upload_ids = [str(item) for item in raw_uploads] if isinstance(raw_uploads, list) else []
    duration_preset = str(data.get("duration_preset") or "10m").strip()
    style = str(data.get("style") or "simple").strip()
    language = str(data.get("language") or "auto").strip()
    host_a = data.get("host_a") if isinstance(data.get("host_a"), dict) else {}
    host_b = data.get("host_b") if isinstance(data.get("host_b"), dict) else {}
    fact_check = bool(data.get("fact_check", True))

    if hasattr(bridge.agent, "is_configured") and not bridge.agent.is_configured():
        missing = ", ".join(bridge.agent.get_missing_config())
        await bridge.send_error(
            ws,
            f"LLM API is not configured (missing: {missing}). Open Settings to add your API key.",
            stage="podcast",
        )
        return

    try:
        started = bridge.start_podcast_run(
            topic=topic,
            upload_ids=upload_ids,
            duration_preset=duration_preset,
            style=style,
            language=language,
            host_a=host_a,
            host_b=host_b,
            fact_check=fact_check,
        )
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="podcast")
        return

    if not started:
        await bridge.send_error(ws, "Выпуск подкаста уже генерируется", stage="podcast")


async def handle_cancel_podcast(bridge: AgentBridge, _ws: WebSocket, _data: dict[str, Any]) -> None:
    bridge.podcast_runner.cancel()


async def handle_delete_podcast(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    podcast_id = str(data.get("podcast_id") or "").strip()
    if podcast_id and podcast_id == bridge.podcast_runner.running_podcast_id:
        await bridge.send_error(ws, "Нельзя удалить выпуск во время генерации", stage="podcast")
        return
    if not bridge.podcast_store.delete_podcast(podcast_id):
        await bridge.send_error(ws, f"Неизвестный выпуск подкаста: {podcast_id!r}", stage="podcast")
        return
    await bridge.enqueue_broadcast({"type": "podcast_deleted", "podcast_id": podcast_id})
    await bridge.enqueue_broadcast(bridge.get_podcasts_payload())


async def handle_update_podcast_progress(bridge: AgentBridge, _ws: WebSocket, data: dict[str, Any]) -> None:
    podcast_id = str(data.get("podcast_id") or "").strip()
    try:
        position_s = float(data.get("position_s", 0.0))
    except (TypeError, ValueError):
        return
    if podcast_id:
        bridge.podcast_store.update_progress(podcast_id, position_s)


HANDLERS = {
    "list_podcasts": handle_list_podcasts,
    "get_podcast": handle_get_podcast,
    "start_podcast": handle_start_podcast,
    "cancel_podcast": handle_cancel_podcast,
    "delete_podcast": handle_delete_podcast,
    "update_podcast_progress": handle_update_podcast_progress,
}
