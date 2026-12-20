"""Background task store, planner/executor loop, and automatic scheduler."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Callable
import uuid

import config
from core.agent import AgentCancelledError, MainAgent
from core.db import SQLiteDatabase
from core.storage import DEFAULT_DB_PATH

log = logging.getLogger("pyaiagent.tasks")

VALID_SCHEDULE_TYPES = frozenset({"manual", "interval", "daily", "once"})
TaskEventCallback = Callable[[dict[str, Any]], None]
AgentFactory = Callable[[], MainAgent]


def compute_next_run_at(
    schedule_type: str,
    enabled: bool,
    interval_minutes: int | None = None,
    daily_time: str | None = None,
    run_at: float | None = None,
    now: float | None = None,
) -> float | None:
    """Calculate the next Unix timestamp when a task should run automatically."""
    if not enabled or schedule_type == "manual":
        return None

    current_ts = now if now is not None else time.time()

    if schedule_type == "interval":
        minutes = int(interval_minutes or 0)
        if minutes < 1:
            raise ValueError("interval_minutes must be at least 1")
        return current_ts + minutes * 60

    if schedule_type == "daily":
        raw_time = (daily_time or "").strip()
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", raw_time)
        if not match:
            raise ValueError("daily_time must be in HH:MM format")
        hour, minute = int(match.group(1)), int(match.group(2))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("daily_time hour must be 00-23 and minute 00-59")
        base_dt = datetime.fromtimestamp(current_ts)
        candidate = base_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate.timestamp() <= current_ts:
            candidate += timedelta(days=1)
        return candidate.timestamp()

    if schedule_type == "once":
        if run_at is None:
            raise ValueError("run_at timestamp is required for 'once' schedule")
        return float(run_at)

    raise ValueError(f"Unsupported schedule_type: {schedule_type!r}")


def parse_plan_steps(raw_text: str, fallback_goal: str) -> list[str]:
    """Extract an ordered list of step titles from the planner model output."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    candidates: Any = None
    try:
        candidates = json.loads(cleaned)
    except json.JSONDecodeError:
        json_match = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", cleaned)
        if json_match:
            try:
                candidates = json.loads(json_match.group(1))
            except json.JSONDecodeError:
                candidates = None

    raw_steps: list[Any] = []
    if isinstance(candidates, dict) and isinstance(candidates.get("steps"), list):
        raw_steps = candidates["steps"]
    elif isinstance(candidates, list):
        raw_steps = candidates

    steps = [str(item).strip() for item in raw_steps if isinstance(item, (str, int, float)) and str(item).strip()]
    if not steps:
        for line in cleaned.splitlines():
            match = re.match(r"^\s*(?:\d+[.)]|[-*])\s+(.+)$", line)
            if match and match.group(1).strip():
                steps.append(match.group(1).strip())

    if not steps:
        return [fallback_goal.strip()]
    return steps[:8]


class TaskStore:
    """Thread-safe SQLite persistence for scheduled/manual tasks, runs, and logs."""

    MIGRATION_NAMESPACE = "tasks"

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self._db = SQLiteDatabase(self.db_path)
        self._db.apply_migrations(self.MIGRATION_NAMESPACE)

    @property
    def _conn(self) -> sqlite3.Connection:
        return self._db.connection

    def close(self) -> None:
        self._db.close()

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["enabled"] = bool(data["enabled"])
        data["auto_approve"] = bool(data["auto_approve"])
        return data

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        try:
            data["plan"] = json.loads(data.pop("plan_json") or "[]")
        except json.JSONDecodeError:
            data["plan"] = []
        return data

    def create_task(
        self,
        goal: str,
        title: str = "",
        schedule_type: str = "manual",
        interval_minutes: int | None = None,
        daily_time: str | None = None,
        run_at: float | None = None,
        enabled: bool = True,
        auto_approve: bool = False,
    ) -> dict[str, Any]:
        clean_goal = goal.strip()
        if not clean_goal:
            raise ValueError("Task goal must be non-empty")
        stype = (schedule_type or "manual").strip().lower()
        if stype not in VALID_SCHEDULE_TYPES:
            raise ValueError(f"Invalid schedule_type: {stype!r}")

        clean_title = title.strip() or (" ".join(clean_goal.split())[:52] + ("..." if len(clean_goal) > 52 else ""))
        now = time.time()
        next_run_at = compute_next_run_at(
            stype,
            enabled=enabled,
            interval_minutes=interval_minutes,
            daily_time=daily_time,
            run_at=run_at,
            now=now,
        )
        task_id = uuid.uuid4().hex[:12]

        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    id, title, goal, schedule_type, interval_minutes, daily_time,
                    run_at, enabled, auto_approve, next_run_at, last_run_at,
                    last_status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'idle', ?, ?)
                """,
                (
                    task_id,
                    clean_title,
                    clean_goal,
                    stype,
                    interval_minutes if stype == "interval" else None,
                    daily_time.strip() if (stype == "daily" and daily_time) else None,
                    float(run_at) if (stype == "once" and run_at is not None) else None,
                    1 if enabled else 0,
                    1 if auto_approve else 0,
                    next_run_at,
                    now,
                    now,
                ),
            )
        task = self.get_task(task_id)
        assert task is not None
        return task

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._db.read() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._row_to_task(row) if row is not None else None

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC"
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def list_due_tasks(self, now: float | None = None) -> list[dict[str, Any]]:
        ts = now if now is not None else time.time()
        with self._db.read() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tasks
                WHERE enabled = 1
                  AND schedule_type != 'manual'
                  AND last_status != 'running'
                  AND next_run_at IS NOT NULL
                  AND next_run_at <= ?
                ORDER BY next_run_at ASC
                """,
                (ts,),
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def set_enabled(self, task_id: str, enabled: bool) -> dict[str, Any] | None:
        task = self.get_task(task_id)
        if task is None:
            return None
        now = time.time()
        next_run_at = compute_next_run_at(
            task["schedule_type"],
            enabled=enabled,
            interval_minutes=task["interval_minutes"],
            daily_time=task["daily_time"],
            run_at=task["run_at"],
            now=now,
        )
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET enabled = ?, next_run_at = ?, updated_at = ? WHERE id = ?",
                (1 if enabled else 0, next_run_at, now, task_id),
            )
        return self.get_task(task_id)

    def delete_task(self, task_id: str) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            return cursor.rowcount > 0

    def create_run(self, task_id: str, trigger_type: str) -> dict[str, Any]:
        now = time.time()
        run_id = uuid.uuid4().hex[:12]
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO task_runs (id, task_id, trigger_type, status, plan_json, summary, error, started_at, finished_at)
                VALUES (?, ?, ?, 'running', '[]', '', '', ?, NULL)
                """,
                (run_id, task_id, trigger_type, now),
            )
            conn.execute(
                "UPDATE tasks SET last_status = 'running', last_run_at = ?, updated_at = ? WHERE id = ?",
                (now, now, task_id),
            )
        run = self.get_run(run_id)
        assert run is not None
        return run

    def update_run_plan(self, run_id: str, plan: list[dict[str, Any]]) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE task_runs SET plan_json = ? WHERE id = ?",
                (json.dumps(plan, ensure_ascii=False), run_id),
            )

    def finish_run(
        self,
        run_id: str,
        status: str,
        plan: list[dict[str, Any]],
        summary: str = "",
        error: str = "",
    ) -> dict[str, Any] | None:
        now = time.time()
        with self._db.transaction() as conn:
            row = conn.execute("SELECT task_id FROM task_runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            task_id = row["task_id"]
            conn.execute(
                """
                UPDATE task_runs
                SET status = ?, plan_json = ?, summary = ?, error = ?, finished_at = ?
                WHERE id = ?
                """,
                (status, json.dumps(plan, ensure_ascii=False), summary, error, now, run_id),
            )
            task_row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if task_row is not None:
                task = self._row_to_task(task_row)
                new_enabled = task["enabled"]
                if task["schedule_type"] == "once":
                    new_enabled = False
                next_run_at = compute_next_run_at(
                    task["schedule_type"],
                    enabled=new_enabled,
                    interval_minutes=task["interval_minutes"],
                    daily_time=task["daily_time"],
                    run_at=task["run_at"],
                    now=now,
                )
                conn.execute(
                    """
                    UPDATE tasks
                    SET enabled = ?, next_run_at = ?, last_status = ?, last_run_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (1 if new_enabled else 0, next_run_at, status, now, now, task_id),
                )
        return self.get_run(run_id)

    def recover_interrupted_runs(self) -> int:
        """Mark any runs left in 'running' state after a crash/restart as failed."""
        now = time.time()
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE task_runs
                SET status = 'failed', error = 'Interrupted by server restart', finished_at = ?
                WHERE status = 'running'
                """,
                (now,),
            )
            conn.execute(
                "UPDATE tasks SET last_status = 'failed', updated_at = ? WHERE last_status = 'running'",
                (now,),
            )
            return cursor.rowcount

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._db.read() as conn:
            row = conn.execute("SELECT * FROM task_runs WHERE id = ?", (run_id,)).fetchone()
        return self._row_to_run(row) if row is not None else None

    def get_latest_run(self, task_id: str) -> dict[str, Any] | None:
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT * FROM task_runs WHERE task_id = ? ORDER BY started_at DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        return self._row_to_run(row) if row is not None else None

    def append_log(self, run_id: str, task_id: str, level: str, message: str) -> dict[str, Any]:
        now = time.time()
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO task_logs (run_id, task_id, level, message, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, task_id, level, message, now),
            )
            log_id = cursor.lastrowid
        return {
            "id": log_id,
            "run_id": run_id,
            "task_id": task_id,
            "level": level,
            "message": message,
            "created_at": now,
        }

    def get_run_logs(self, run_id: str) -> list[dict[str, Any]]:
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT * FROM task_logs WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]


class TaskManager:
    """Schedules and executes autonomous multi-step background tasks in isolated agents."""

    def __init__(
        self,
        store: TaskStore,
        workspace: Path,
        agent_factory: AgentFactory | None = None,
        on_event: TaskEventCallback | None = None,
        poll_interval: float = 1.0,
        max_workers: int = 2,
    ) -> None:
        self.store = store
        self.workspace = workspace
        self.agent_factory = agent_factory or (lambda: MainAgent(workspace=self.workspace))
        self.on_event = on_event
        self.poll_interval = poll_interval
        self.max_workers = max_workers

        self._executor: ThreadPoolExecutor | None = None
        self._scheduler_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._active_runs: dict[str, tuple[threading.Event, MainAgent | None]] = {}
        self._task_to_run: dict[str, str] = {}

    def start(self) -> None:
        self.store.recover_interrupted_runs()
        self._stop_event.clear()
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="TaskWorker")
        if self._scheduler_thread is None or not self._scheduler_thread.is_alive():
            self._scheduler_thread = threading.Thread(
                target=self._scheduler_loop,
                name="TaskScheduler",
                daemon=True,
            )
            self._scheduler_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            active = list(self._active_runs.items())
        for run_id, (cancel_ev, agent) in active:
            cancel_ev.set()
            if agent is not None:
                agent.cancel()

        if self._scheduler_thread is not None and self._scheduler_thread.is_alive():
            self._scheduler_thread.join(timeout=3.0)
        self._scheduler_thread = None

        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=True)
            self._executor = None

    def _emit(self, event_type: str, **payload: Any) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event({"type": event_type, **payload})
        except Exception:
            log.exception("TaskManager on_event callback failed for %s", event_type)

    def _log(self, run_id: str, task_id: str, level: str, message: str) -> None:
        entry = self.store.append_log(run_id, task_id, level, message)
        self._emit("task_log", **entry)

    def list_tasks_with_details(self) -> list[dict[str, Any]]:
        tasks = self.store.list_tasks()
        for task in tasks:
            latest = self.store.get_latest_run(task["id"])
            task["latest_run"] = latest
            task["logs"] = self.store.get_run_logs(latest["id"]) if latest is not None else []
        return tasks

    def trigger_task(self, task_id: str, trigger_type: str = "manual") -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if task is None:
            raise KeyError(f"Unknown task: {task_id}")

        with self._lock:
            if task_id in self._task_to_run:
                raise RuntimeError(f"Task {task_id} is already running")
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="TaskWorker")
            run = self.store.create_run(task_id, trigger_type=trigger_type)
            cancel_ev = threading.Event()
            self._active_runs[run["id"]] = (cancel_ev, None)
            self._task_to_run[task_id] = run["id"]

        self._emit("tasks", tasks=self.list_tasks_with_details())
        self._executor.submit(self._execute_run, task_id, run["id"], trigger_type, cancel_ev)
        return run

    def cancel_task(self, task_id: str) -> bool:
        with self._lock:
            run_id = self._task_to_run.get(task_id)
            if not run_id or run_id not in self._active_runs:
                return False
            cancel_ev, agent = self._active_runs[run_id]
        cancel_ev.set()
        if agent is not None:
            agent.cancel()
        return True

    def _scheduler_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                due_tasks = self.store.list_due_tasks()
                for task in due_tasks:
                    if self._stop_event.is_set():
                        break
                    try:
                        self.trigger_task(task["id"], trigger_type="auto")
                    except RuntimeError:
                        # Already running.
                        pass
            except Exception:
                log.exception("Task scheduler tick failed")
            self._stop_event.wait(timeout=self.poll_interval)

    def _execute_run(self, task_id: str, run_id: str, trigger_type: str, cancel_ev: threading.Event) -> None:
        task = self.store.get_task(task_id)
        if task is None:
            with self._lock:
                self._active_runs.pop(run_id, None)
                self._task_to_run.pop(task_id, None)
            return

        plan: list[dict[str, Any]] = []
        task_agent: MainAgent | None = None

        def on_agent_event(event: dict[str, Any]) -> None:
            if cancel_ev.is_set() and task_agent is not None:
                task_agent.cancel()
            etype = event.get("type")
            if etype == "tool_call":
                self._log(run_id, task_id, "tool", f"Вызов {event.get('name')}({event.get('details', '')})")
            elif etype == "tool_result":
                elapsed = event.get("elapsed")
                suffix = f" ({elapsed:.2f}s)" if isinstance(elapsed, (int, float)) else ""
                self._log(run_id, task_id, "tool", f"Результат {event.get('name')}: {event.get('summary')}{suffix}")
            elif etype == "error":
                self._log(run_id, task_id, "error", f"Ошибка модели: {event.get('error')}")

        def confirm_policy(payload: dict[str, Any]) -> bool:
            allowed = bool(task["auto_approve"])
            tool = payload.get("tool", "tool")
            if not allowed:
                self._log(
                    run_id,
                    task_id,
                    "error",
                    f"Действие {tool} отклонено политикой безопасности задачи (auto_approve=False)",
                )
            else:
                self._log(run_id, task_id, "tool", f"Автоподтверждение {tool}: {payload.get('details', '')}")
            return allowed

        try:
            task_agent = self.agent_factory()
            task_agent.on_event = on_agent_event
            task_agent.confirm_callback = confirm_policy
            with self._lock:
                self._active_runs[run_id] = (cancel_ev, task_agent)

            if cancel_ev.is_set():
                raise AgentCancelledError("Cancelled before planning")

            self._log(run_id, task_id, "info", f"Старт задачи ({trigger_type}): {task['title']}")
            self._log(run_id, task_id, "info", "Составляю план выполнения...")

            planner_prompt = (
                f"Ты планировщик фоновых задач в локальном workspace.\n"
                f"Задача: {task['goal']}\n\n"
                "Разбей задачу на 2–5 конкретных последовательных шагов. "
                "Не вызывай инструменты на этапе планирования. "
                'Верни ТОЛЬКО JSON формата {"steps": ["Шаг 1", "Шаг 2"]}.'
            )
            raw_plan = task_agent.chat(planner_prompt)
            step_titles = parse_plan_steps(raw_plan, fallback_goal=task["goal"])
            plan = [{"title": title, "status": "pending", "result": ""} for title in step_titles]
            self.store.update_run_plan(run_id, plan)
            self._log(run_id, task_id, "step", f"План составлен ({len(plan)} шагов)")
            self._emit("tasks", tasks=self.list_tasks_with_details())

            step_summaries: list[str] = []
            for idx, step in enumerate(plan):
                if cancel_ev.is_set():
                    raise AgentCancelledError("Task cancelled")

                step["status"] = "running"
                self.store.update_run_plan(run_id, plan)
                self._log(run_id, task_id, "step", f"Шаг {idx + 1}/{len(plan)}: {step['title']}")
                self._emit("tasks", tasks=self.list_tasks_with_details())

                step_prompt = (
                    f"Выполни шаг {idx + 1} из {len(plan)} фоновой задачи.\n"
                    f"Общая цель задачи: {task['goal']}\n"
                    f"Текущий шаг: {step['title']}\n"
                    "Используй инструменты при необходимости и дай короткий, точный итог шага."
                )
                step_output = task_agent.chat(step_prompt)
                step["status"] = "done"
                step["result"] = step_output.strip()
                step_summaries.append(f"{idx + 1}. {step['title']}: {step_output.strip()}")
                self.store.update_run_plan(run_id, plan)
                self._log(run_id, task_id, "done", f"Шаг {idx + 1}/{len(plan)} выполнен")
                self._emit("tasks", tasks=self.list_tasks_with_details())

            final_summary = step_summaries[-1] if step_summaries else "Задача выполнена."
            if len(step_summaries) > 1:
                final_summary = "\n".join(step_summaries)
            self.store.finish_run(run_id, status="completed", plan=plan, summary=final_summary)
            self._log(run_id, task_id, "done", "Задача успешно завершена.")
            self._emit("tasks", tasks=self.list_tasks_with_details())
            self._emit(
                "task_completed",
                task_id=task_id,
                run_id=run_id,
                title=task["title"],
                status="completed",
                summary=final_summary,
            )

        except AgentCancelledError:
            for step in plan:
                if step["status"] in ("pending", "running"):
                    step["status"] = "cancelled"
            self.store.finish_run(run_id, status="cancelled", plan=plan, error="Остановлено пользователем")
            self._log(run_id, task_id, "error", "Выполнение задачи остановлено пользователем.")
            self._emit("tasks", tasks=self.list_tasks_with_details())
            self._emit(
                "task_completed",
                task_id=task_id,
                run_id=run_id,
                title=task["title"],
                status="cancelled",
                summary="Задача остановлена пользователем.",
            )
        except Exception as exc:
            log.exception("Background task %s failed", task_id)
            for step in plan:
                if step["status"] == "running":
                    step["status"] = "failed"
                    step["result"] = str(exc)
            self.store.finish_run(run_id, status="failed", plan=plan, error=str(exc))
            self._log(run_id, task_id, "error", f"Задача завершилась с ошибкой: {exc}")
            self._emit("tasks", tasks=self.list_tasks_with_details())
            self._emit(
                "task_completed",
                task_id=task_id,
                run_id=run_id,
                title=task["title"],
                status="failed",
                summary=f"Ошибка: {exc}",
            )
        finally:
            with self._lock:
                self._active_runs.pop(run_id, None)
                if self._task_to_run.get(task_id) == run_id:
                    self._task_to_run.pop(task_id, None)
