"""WebSocket command handlers for scheduled and manual background tasks."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket

if TYPE_CHECKING:
    from bridge.bridge import AgentBridge


async def handle_list_tasks(bridge: AgentBridge, ws: WebSocket, _data: dict[str, Any]) -> None:
    await ws.send_json(bridge.get_tasks_payload())


async def handle_create_task(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    goal = str(data.get("goal") or "").strip()
    title = str(data.get("title") or "").strip()
    schedule_type = str(data.get("schedule_type") or "manual").strip().lower()
    interval_raw = data.get("interval_minutes")
    interval_minutes = int(interval_raw) if interval_raw not in (None, "") else None
    daily_time = str(data.get("daily_time") or "").strip() or None
    run_at_raw = data.get("run_at")
    run_at: float | None = None
    if isinstance(run_at_raw, (int, float)):
        run_at = float(run_at_raw)
    elif isinstance(run_at_raw, str) and run_at_raw.strip():
        try:
            run_at = datetime.fromisoformat(run_at_raw.strip()).timestamp()
        except ValueError:
            await bridge.send_error(ws, f"Invalid run_at datetime: {run_at_raw!r}", stage="protocol")
            return
    enabled = bool(data.get("enabled", True))
    auto_approve = bool(data.get("auto_approve", False))
    run_now = bool(data.get("run_now", False))

    try:
        task = bridge.task_store.create_task(
            goal=goal,
            title=title,
            schedule_type=schedule_type,
            interval_minutes=interval_minutes,
            daily_time=daily_time,
            run_at=run_at,
            enabled=enabled,
            auto_approve=auto_approve,
        )
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="protocol")
        return

    if run_now:
        bridge.task_manager.trigger_task(task["id"], trigger_type="manual")
    else:
        await bridge.enqueue_broadcast(bridge.get_tasks_payload())


async def handle_run_task(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    task_id = str(data.get("task_id") or "").strip()
    try:
        bridge.task_manager.trigger_task(task_id, trigger_type="manual")
    except (KeyError, RuntimeError) as exc:
        await bridge.send_error(ws, str(exc), stage="protocol")


async def handle_cancel_task(bridge: AgentBridge, _ws: WebSocket, data: dict[str, Any]) -> None:
    task_id = str(data.get("task_id") or "").strip()
    bridge.task_manager.cancel_task(task_id)


async def handle_toggle_task(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    task_id = str(data.get("task_id") or "").strip()
    enabled = bool(data.get("enabled", True))
    try:
        updated = bridge.task_store.set_enabled(task_id, enabled)
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="protocol")
        return
    if updated is None:
        await bridge.send_error(ws, f"Unknown task_id: {task_id!r}", stage="protocol")
        return
    await bridge.enqueue_broadcast(bridge.get_tasks_payload())


async def handle_delete_task(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    task_id = str(data.get("task_id") or "").strip()
    bridge.task_manager.cancel_task(task_id)
    if not bridge.task_store.delete_task(task_id):
        await bridge.send_error(ws, f"Unknown task_id: {task_id!r}", stage="protocol")
        return
    await bridge.enqueue_broadcast(bridge.get_tasks_payload())


async def handle_get_task_logs(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    task_id = str(data.get("task_id") or "").strip()
    run_id = str(data.get("run_id") or "").strip()
    run = bridge.task_store.get_run(run_id) if run_id else bridge.task_store.get_latest_run(task_id)
    logs = bridge.task_store.get_run_logs(run["id"]) if run is not None else []
    await ws.send_json({"type": "task_logs", "task_id": task_id, "run": run, "logs": logs})


HANDLERS = {
    "list_tasks": handle_list_tasks,
    "create_task": handle_create_task,
    "run_task": handle_run_task,
    "cancel_task": handle_cancel_task,
    "toggle_task": handle_toggle_task,
    "delete_task": handle_delete_task,
    "get_task_logs": handle_get_task_logs,
}
