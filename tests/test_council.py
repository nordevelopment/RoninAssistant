"""Unit and WebSocket integration tests for AI Council (store, runner, server)."""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.agent import MainAgent
from core.council import CouncilRunner, build_debate_messages
from core.council_store import CouncilStore
import server


def make_chunk(content: str | None = None, usage: dict | None = None) -> dict:
    delta = {"content": content} if content is not None else {}
    chunk: dict = {"choices": [{"index": 0, "delta": delta}] if delta else []}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


class FakeStream:
    def __init__(self, chunks: list[dict], block_on_index: int | None = None, started: threading.Event | None = None) -> None:
        self._chunks = chunks
        self._block_on_index = block_on_index
        self._started = started
        self.closed = threading.Event()

    def __iter__(self):
        for idx, chunk in enumerate(self._chunks):
            if self.closed.is_set():
                raise OSError("Stream closed")
            if self._block_on_index is not None and idx == self._block_on_index:
                if self._started is not None:
                    self._started.set()
                self.closed.wait(timeout=5.0)
                if self.closed.is_set():
                    raise OSError("Stream closed")
            yield chunk

    def close(self) -> None:
        self.closed.set()


class CouncilStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "council.db"
        self.store = CouncilStore(db_path=self.db_path)
        self.addCleanup(self.store.close)

    def test_seeds_three_default_personas_and_supports_crud(self) -> None:
        personas = self.store.list_personas()
        self.assertEqual([p["id"] for p in personas], ["pragmatist", "skeptic", "strategist"])
        self.assertTrue(all(p["model"] == "" for p in personas))

        created = self.store.save_persona(
            name="Лира",
            role="Архитектор",
            prompt="Смотри на архитектуру и долгосрочную простоту.",
            model="anthropic/claude-sonnet-4",
            color="cyan",
        )
        self.assertEqual(created["name"], "Лира")
        self.assertEqual(created["model"], "anthropic/claude-sonnet-4")
        self.assertEqual(created["color"], "cyan")

        updated = self.store.save_persona(
            persona_id=created["id"],
            name="Лира 2",
            role="Главный архитектор",
            prompt="Обновлённый характер.",
            model="",
            color="emerald",
        )
        self.assertEqual(updated["id"], created["id"])
        self.assertEqual(updated["name"], "Лира 2")
        self.assertEqual(updated["model"], "")
        self.assertEqual(updated["color"], "emerald")

        self.assertTrue(self.store.delete_persona(created["id"]))
        self.assertIsNone(self.store.get_persona(created["id"]))

        # Deleting down to 2 is allowed, deleting below 2 is blocked.
        self.assertTrue(self.store.delete_persona("strategist"))
        with self.assertRaises(ValueError):
            self.store.delete_persona("skeptic")

    def test_recovers_interrupted_running_councils_on_reopen(self) -> None:
        council = self.store.create_council(
            question="Незавершённый вопрос",
            participants=[{"id": "pragmatist", "name": "Артём", "role": "Прагматик", "color": "blue", "model": "", "effective_model": "gpt-test"}],
            moderator_id="pragmatist",
            moderator_name="Артём",
        )
        self.assertEqual(council["status"], "running")

        reopened = CouncilStore(db_path=self.db_path)
        self.addCleanup(reopened.close)
        loaded = reopened.get_council(council["id"])
        assert loaded is not None
        self.assertEqual(loaded["status"], "cancelled")
        self.assertIsNotNone(loaded["completed_at"])


class CouncilRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "runner.db"
        self.store = CouncilStore(db_path=self.db_path)
        self.addCleanup(self.store.close)

    def test_debate_prompt_isolates_self_from_other_participants(self) -> None:
        persona = {"id": "skeptic", "name": "Вера", "role": "Скептик", "prompt": "Ищи риски."}
        msgs = build_debate_messages(
            persona=persona,
            question="Переходить ли на микросервисы?",
            own_opinion="Сначала проверь нагрузку.",
            other_opinions=[
                {"speaker_id": "pragmatist", "speaker_name": "Артём", "speaker_role": "Прагматик", "content": "Начни с монолита."}
            ],
        )
        system_text = msgs[0]["content"]
        user_text = msgs[1]["content"]
        self.assertIn("НИКОГДА не обращайся к самому себе (Вера)", system_text)
        self.assertIn("Твой собственный предыдущий ответ (ты — Вера):\nСначала проверь нагрузку.", user_text)
        self.assertIn("Ответы других участников:\n### Артём (Прагматик):\nНачни с монолита.", user_text)

    def test_three_stage_pipeline_and_custom_model_fallback(self) -> None:
        # Give skeptic a custom model; leave pragmatist empty so it inherits connected default model.
        skeptic = self.store.get_persona("skeptic")
        assert skeptic is not None
        self.store.save_persona(
            persona_id="skeptic",
            name=skeptic["name"],
            role=skeptic["role"],
            prompt=skeptic["prompt"],
            model="custom/skeptic-model",
            color=skeptic["color"],
        )

        calls: list[dict] = []
        calls_lock = threading.Lock()

        def fake_create(**kwargs):
            with calls_lock:
                calls.append(kwargs)
            sys_prompt = kwargs["messages"][0]["content"]
            if "ведущий Совета ИИ" in sys_prompt:
                text = "### Сошлись\nОба за фокус.\n\n### Разошлись\nТемп запуска.\n\n### Что советуем делать\n1. Сделать MVP."
            elif "этапа «Спор»" in sys_prompt:
                text = f"Ответ в споре ({kwargs['model']})"
            else:
                text = f"Мнение ({kwargs['model']})"
            return FakeStream(
                [
                    make_chunk(text[:8]),
                    make_chunk(text[8:], usage={"prompt_tokens": 10, "completion_tokens": 5}),
                ]
            )

        fake_client = MagicMock()
        fake_client.chat.completions.create.side_effect = fake_create

        events: list[dict] = []
        runner = CouncilRunner(
            store=self.store,
            client_getter=lambda: fake_client,
            default_model_getter=lambda: "connected/default-model",
            default_temperature_getter=lambda: 0.2,
            reasoning_level_getter=lambda: "medium",
            on_event=events.append,
        )

        result = runner.run(
            question="Запускать ли пет-проект?",
            persona_ids=["pragmatist", "skeptic"],
            moderator_id="pragmatist",
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["current_stage"], "done")
        self.assertIsNone(runner.running_council_id)

        entries = result["entries"]
        self.assertEqual(len(entries), 5)  # 2 opinions + 2 debate + 1 summary
        opinion_models = {e["speaker_id"]: e["model"] for e in entries if e["stage"] == "opinion"}
        self.assertEqual(opinion_models["pragmatist"], "connected/default-model")
        self.assertEqual(opinion_models["skeptic"], "custom/skeptic-model")

        debate_entries = [e for e in entries if e["stage"] == "debate"]
        self.assertEqual(len(debate_entries), 2)
        summary_entries = [e for e in entries if e["stage"] == "summary"]
        self.assertEqual(len(summary_entries), 1)
        self.assertEqual(summary_entries[0]["speaker_id"], "pragmatist")
        self.assertIn("### Сошлись", summary_entries[0]["content"])

        # Ensure tools were never passed to council completions.
        self.assertTrue(all("tools" not in c for c in calls))
        # Ensure stats aggregated across all 5 calls (5 * 15 = 75 total tokens).
        self.assertEqual(result["stats"]["total_tokens"], 75)

        stages_emitted = [ev["stage"] for ev in events if ev["type"] == "council_stage"]
        self.assertEqual(stages_emitted, ["opinion", "debate", "summary"])

    def test_partial_speaker_error_does_not_abort_remaining_council(self) -> None:
        def fake_create(**kwargs):
            sys_prompt = kwargs["messages"][0]["content"]
            if "Ты — Вера" in sys_prompt and "этапа «Мнения»" in sys_prompt:
                raise RuntimeError("Upstream 429 rate limit")
            return FakeStream([make_chunk("Нормальный ответ")])

        fake_client = MagicMock()
        fake_client.chat.completions.create.side_effect = fake_create

        runner = CouncilRunner(
            store=self.store,
            client_getter=lambda: fake_client,
            default_model_getter=lambda: "default-model",
            default_temperature_getter=lambda: 0.7,
            reasoning_level_getter=lambda: "off",
        )

        result = runner.run(
            question="Тест устойчивости",
            persona_ids=["pragmatist", "skeptic", "strategist"],
            moderator_id="pragmatist",
        )

        self.assertEqual(result["status"], "completed")
        opinions = [e for e in result["entries"] if e["stage"] == "opinion"]
        failed = [e for e in opinions if e["status"] == "error"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["speaker_id"], "skeptic")
        # Remaining 2 participants still debated and produced summary.
        debates = [e for e in result["entries"] if e["stage"] == "debate"]
        self.assertEqual({e["speaker_id"] for e in debates}, {"pragmatist", "strategist"})
        summaries = [e for e in result["entries"] if e["stage"] == "summary"]
        self.assertEqual(len(summaries), 1)

    def test_cancel_stops_active_streams_and_marks_cancelled(self) -> None:
        stream_started = threading.Event()

        def fake_create(**_kwargs):
            return FakeStream([make_chunk("part1"), make_chunk("part2")], block_on_index=1, started=stream_started)

        fake_client = MagicMock()
        fake_client.chat.completions.create.side_effect = fake_create

        runner = CouncilRunner(
            store=self.store,
            client_getter=lambda: fake_client,
            default_model_getter=lambda: "default-model",
            default_temperature_getter=lambda: 0.7,
            reasoning_level_getter=lambda: "medium",
        )

        holder: dict = {}

        def worker() -> None:
            holder["result"] = runner.run(
                question="Долгий вопрос",
                persona_ids=["pragmatist", "skeptic"],
            )

        thread = threading.Thread(target=worker)
        thread.start()
        self.assertTrue(stream_started.wait(timeout=3.0))
        self.assertTrue(runner.cancel())
        thread.join(timeout=5.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(holder["result"]["status"], "cancelled")
        self.assertIsNone(runner.running_council_id)


class CouncilServerWebSocketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.workspace = Path(self.temp_dir.name)
        self.db_path = self.workspace / "chats.db"
        with patch("core.agent.OpenAI"):
            self.agent = MainAgent(workspace=self.workspace)
        self.agent.model = "connected-model-v1"
        self.app = server.create_app(agent=self.agent, db_path=self.db_path)

    def _receive_handshake(self, ws) -> None:
        for expected in ("state", "sessions", "history", "tasks"):
            msg = ws.receive_json()
            self.assertEqual(msg["type"], expected)

    def _collect_until(self, ws, predicate) -> list[dict]:
        events: list[dict] = []
        while True:
            msg = ws.receive_json()
            events.append(msg)
            if predicate(msg):
                return events

    def test_council_static_assets_and_websocket_flow(self) -> None:
        def fake_create(**kwargs):
            return FakeStream([make_chunk(f"Ответ от {kwargs['model']}")])

        self.agent.client.chat.completions.create.side_effect = fake_create

        with TestClient(self.app) as client:
            self.assertEqual(client.get("/static/views/council/council.html").status_code, 200)
            self.assertEqual(client.get("/static/views/council/council.css").status_code, 200)
            self.assertEqual(client.get("/static/views/council/council.js").status_code, 200)

            with client.websocket_connect("/ws") as ws:
                self._receive_handshake(ws)

                ws.send_json({"type": "list_council_personas"})
                personas_msg = ws.receive_json()
                self.assertEqual(personas_msg["type"], "council_personas")
                self.assertEqual(personas_msg["default_model"], "connected-model-v1")
                self.assertEqual(len(personas_msg["personas"]), 3)

                # Save a persona with a custom model
                ws.send_json(
                    {
                        "type": "save_council_persona",
                        "name": "Лира",
                        "role": "Визионер",
                        "model": "openai/gpt-custom",
                        "color": "amber",
                        "prompt": "Мысли смело и нестандартно.",
                    }
                )
                save_events = self._collect_until(ws, lambda m: m["type"] == "council_persona_saved")
                saved_persona = save_events[-1]["persona"]
                self.assertEqual(saved_persona["model"], "openai/gpt-custom")

                # Start council with 1 default-model persona and 1 custom-model persona
                ws.send_json(
                    {
                        "type": "start_council",
                        "question": "Стоит ли делать свой продукт?",
                        "persona_ids": ["pragmatist", saved_persona["id"]],
                        "moderator_id": saved_persona["id"],
                    }
                )
                run_events = self._collect_until(
                    ws,
                    lambda m: m["type"] == "councils" and m.get("running_council_id") is None and len(m["councils"]) == 1 and m["councils"][0]["status"] == "completed",
                )
                done_msg = next(m for m in run_events if m["type"] == "council_done")
                council = done_msg["council"]
                self.assertEqual(council["status"], "completed")
                self.assertEqual(council["moderator_id"], saved_persona["id"])
                opinion_models = {e["speaker_id"]: e["model"] for e in council["entries"] if e["stage"] == "opinion"}
                self.assertEqual(opinion_models["pragmatist"], "connected-model-v1")
                self.assertEqual(opinion_models[saved_persona["id"]], "openai/gpt-custom")

                # Fetch saved council detail & delete it
                ws.send_json({"type": "get_council", "council_id": council["id"]})
                detail = ws.receive_json()
                self.assertEqual(detail["type"], "council_detail")
                self.assertEqual(len(detail["council"]["entries"]), 5)

                ws.send_json({"type": "delete_council", "council_id": council["id"]})
                after_delete = ws.receive_json()
                self.assertEqual(after_delete["type"], "councils")
                self.assertEqual(after_delete["councils"], [])

                # Verify entries were cascade-deleted from SQLite
                bridge = self.app.state.bridge
                self.assertIsNone(bridge.council_store.get_council(council["id"]))
                remaining_entries = bridge.council_store._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM council_entries WHERE council_id = ?",
                    (council["id"],),
                ).fetchone()
                self.assertEqual(int(remaining_entries["cnt"]), 0)


if __name__ == "__main__":
    unittest.main()
