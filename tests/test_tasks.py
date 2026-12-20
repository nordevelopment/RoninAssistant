import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.agent import MainAgent
from core.tasks import TaskManager, TaskStore, compute_next_run_at, parse_plan_steps


def make_chunk(content: str | None = None, tool_calls: list[dict] | None = None) -> dict:
    delta: dict = {}
    if content is not None:
        delta["content"] = content
    if tool_calls is not None:
        delta["tool_calls"] = tool_calls
    return {"choices": [{"index": 0, "delta": delta}] if delta else []}


class FakeStream:
    def __init__(self, chunks: list[dict], block_on_index: int | None = None) -> None:
        self._chunks = chunks
        self._block_on_index = block_on_index
        self.closed = threading.Event()

    def __iter__(self):
        for idx, chunk in enumerate(self._chunks):
            if self.closed.is_set():
                raise OSError("Stream closed")
            if self._block_on_index is not None and idx == self._block_on_index:
                self.closed.wait(timeout=5.0)
                if self.closed.is_set():
                    raise OSError("Stream closed")
            yield chunk

    def close(self) -> None:
        self.closed.set()


class TaskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.workspace = Path(self.temp_dir.name)
        self.db_path = self.workspace / "tasks.db"

    def test_schedule_calculation_and_plan_parsing(self) -> None:
        now = datetime(2026, 11, 16, 10, 0, 0).timestamp()
        self.assertIsNone(compute_next_run_at("manual", enabled=True, now=now))
        self.assertIsNone(compute_next_run_at("interval", enabled=False, interval_minutes=10, now=now))
        self.assertEqual(compute_next_run_at("interval", enabled=True, interval_minutes=15, now=now), now + 900)

        later_today = compute_next_run_at("daily", enabled=True, daily_time="14:30", now=now)
        self.assertEqual(datetime.fromtimestamp(later_today).hour, 14)
        self.assertEqual(datetime.fromtimestamp(later_today).day, 16)

        tomorrow = compute_next_run_at("daily", enabled=True, daily_time="09:00", now=now)
        self.assertEqual(datetime.fromtimestamp(tomorrow).day, 17)

        self.assertEqual(parse_plan_steps('```json\n{"steps": ["Read", "Write"]}\n```', "Goal"), ["Read", "Write"])
        self.assertEqual(parse_plan_steps("1. First step\n2. Second step", "Goal"), ["First step", "Second step"])
        self.assertEqual(parse_plan_steps("unstructured text", "Fallback goal"), ["Fallback goal"])

    def test_manual_task_plans_executes_logs_and_notifies(self) -> None:
        store = TaskStore(self.db_path)
        self.addCleanup(store.close)
        events: list[dict] = []
        done_event = threading.Event()

        def on_event(event: dict) -> None:
            events.append(event)
            if event.get("type") == "task_completed":
                done_event.set()

        plan_stream = FakeStream([make_chunk(content='{"steps": ["Create summary file", "Verify file"]}')])
        step1_tool = FakeStream([
            make_chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "t1",
                        "type": "function",
                        "function": {
                            "name": "write_file",
                            "arguments": json.dumps({"path": "summary.txt", "content": "ok"}),
                        },
                    }
                ]
            )
        ])
        step1_done = FakeStream([make_chunk(content="Created summary.txt")])
        step2_done = FakeStream([make_chunk(content="Verified summary.txt")])
        streams = iter([plan_stream, step1_tool, step1_done, step2_done])

        def make_agent() -> MainAgent:
            with patch("core.agent.OpenAI"):
                ag = MainAgent(workspace=self.workspace)
            ag.chat_completion = lambda *_a, **_kw: next(streams)  # type: ignore[method-assign]
            return ag

        manager = TaskManager(store=store, workspace=self.workspace, agent_factory=make_agent, on_event=on_event)
        manager.start()
        self.addCleanup(manager.stop)

        task = store.create_task(goal="Create and verify summary.txt", title="Summary Task")
        run = manager.trigger_task(task["id"], trigger_type="manual")
        self.assertTrue(done_event.wait(timeout=5.0))

        finished = store.get_run(run["id"])
        self.assertIsNotNone(finished)
        self.assertEqual(finished["status"], "completed")
        self.assertEqual([s["status"] for s in finished["plan"]], ["done", "done"])
        self.assertEqual((self.workspace / "summary.txt").read_text(encoding="utf-8"), "ok")

        logs = store.get_run_logs(run["id"])
        self.assertTrue(any("write_file" in entry["message"] for entry in logs))
        self.assertTrue(any(e["type"] == "task_completed" and e["status"] == "completed" for e in events))

    def test_auto_scheduler_and_auto_approve_policy(self) -> None:
        store = TaskStore(self.db_path)
        self.addCleanup(store.close)
        (self.workspace / "config.txt").write_text("v1", encoding="utf-8")
        done_event = threading.Event()

        def on_event(event: dict) -> None:
            if event.get("type") == "task_completed":
                done_event.set()

        plan_stream = FakeStream([make_chunk(content='{"steps": ["Update config.txt"]}')])
        step_tool = FakeStream([
            make_chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "t_edit",
                        "type": "function",
                        "function": {
                            "name": "replace_in_file",
                            "arguments": json.dumps({"path": "config.txt", "old_text": "v1", "new_text": "v2"}),
                        },
                    }
                ]
            )
        ])
        step_done = FakeStream([make_chunk(content="Done")])
        streams = iter([plan_stream, step_tool, step_done])

        def make_agent() -> MainAgent:
            with patch("core.agent.OpenAI"):
                ag = MainAgent(workspace=self.workspace)
            ag.chat_completion = lambda *_a, **_kw: next(streams)  # type: ignore[method-assign]
            return ag

        manager = TaskManager(
            store=store,
            workspace=self.workspace,
            agent_factory=make_agent,
            on_event=on_event,
            poll_interval=0.05,
        )

        # Schedule 'once' due immediately, with auto_approve=False -> replace_in_file must be rejected
        task = store.create_task(
            goal="Update config.txt",
            schedule_type="once",
            run_at=time.time() - 1,
            enabled=True,
            auto_approve=False,
        )
        manager.start()
        self.addCleanup(manager.stop)

        self.assertTrue(done_event.wait(timeout=5.0))
        updated_task = store.get_task(task["id"])
        self.assertFalse(updated_task["enabled"])  # once task disables itself after running
        self.assertEqual(updated_task["last_status"], "completed")
        self.assertEqual((self.workspace / "config.txt").read_text(encoding="utf-8"), "v1")

        latest = store.get_latest_run(task["id"])
        self.assertEqual(latest["trigger_type"], "auto")
        logs = store.get_run_logs(latest["id"])
        self.assertTrue(any("отклонено политикой безопасности" in entry["message"] for entry in logs))

    def test_cancel_running_task_and_recover_stale_runs(self) -> None:
        store = TaskStore(self.db_path)
        self.addCleanup(store.close)
        stale_task = store.create_task(goal="Interrupted task")
        stale_run = store.create_run(stale_task["id"], "manual")
        self.assertEqual(store.recover_interrupted_runs(), 1)
        self.assertEqual(store.get_run(stale_run["id"])["status"], "failed")

        started_step = threading.Event()
        done_event = threading.Event()

        def on_event(event: dict) -> None:
            if event.get("type") == "task_log" and "Шаг 1/1" in event.get("message", ""):
                started_step.set()
            if event.get("type") == "task_completed":
                done_event.set()

        plan_stream = FakeStream([make_chunk(content='{"steps": ["Long step"]}')])
        blocked_stream = FakeStream([make_chunk(content="part1"), make_chunk(content="part2")], block_on_index=1)
        streams = iter([plan_stream, blocked_stream])

        def make_agent() -> MainAgent:
            with patch("core.agent.OpenAI"):
                ag = MainAgent(workspace=self.workspace)
            ag.chat_completion = lambda *_a, **_kw: next(streams)  # type: ignore[method-assign]
            return ag

        manager = TaskManager(store=store, workspace=self.workspace, agent_factory=make_agent, on_event=on_event)
        manager.start()
        self.addCleanup(manager.stop)

        task = store.create_task(goal="Long running task")
        run = manager.trigger_task(task["id"])
        self.assertTrue(started_step.wait(timeout=3.0))
        self.assertTrue(manager.cancel_task(task["id"]))
        self.assertTrue(done_event.wait(timeout=3.0))

        finished = store.get_run(run["id"])
        self.assertEqual(finished["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()

