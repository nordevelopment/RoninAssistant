import json
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.agent import MainAgent
import server


def make_chunk(content: str | None = None, tool_calls: list[dict] | None = None, usage: dict | None = None) -> dict:
    delta: dict = {}
    if content is not None:
        delta["content"] = content
    if tool_calls is not None:
        delta["tool_calls"] = tool_calls
    chunk: dict = {"choices": [{"index": 0, "delta": delta}] if delta else []}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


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


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.workspace = Path(self.temp_dir.name)
        self.db_path = self.workspace / "chats.db"
        with patch("core.agent.OpenAI"):
            self.agent = MainAgent(workspace=self.workspace)
        self.app = server.create_app(agent=self.agent, db_path=self.db_path)

    def _collect_until(self, ws, stop_check) -> list[dict]:
        events: list[dict] = []
        while True:
            msg = ws.receive_json()
            events.append(msg)
            if stop_check(msg):
                return events

    def _receive_handshake(self, ws) -> tuple[dict, dict, dict]:
        init_state = ws.receive_json()
        sessions = ws.receive_json()
        history = ws.receive_json()
        tasks = ws.receive_json()
        self.assertEqual(tasks["type"], "tasks")
        return init_state, sessions, history

    def test_health_and_initial_state_and_commands(self) -> None:
        with TestClient(self.app) as client:
            index = client.get("/")
            self.assertEqual(index.status_code, 200)
            self.assertIn("RoninAgent", index.text)
            self.assertEqual(client.get("/static/app.js").status_code, 200)
            self.assertEqual(client.get("/static/styles.css").status_code, 200)

            health = client.get("/health")
            self.assertEqual(health.status_code, 200)
            self.assertTrue(health.json()["ok"])
            self.assertEqual(health.json()["status"], "idle")

            with client.websocket_connect("/ws") as ws:
                init_state, sessions, history = self._receive_handshake(ws)
                self.assertEqual(init_state["type"], "state")
                self.assertEqual(init_state["status"], "idle")
                self.assertEqual(init_state["history_length"], 0)
                self.assertEqual(sessions["type"], "sessions")
                self.assertEqual(len(sessions["sessions"]), 1)
                self.assertEqual(history["type"], "history")
                self.assertEqual(history["messages"], [])

                ws.send_json({"type": "set_reasoning", "level": "high"})
                _sessions_upd = ws.receive_json()
                updated = ws.receive_json()
                self.assertEqual(updated["type"], "state")
                self.assertEqual(updated["reasoning_level"], "high")

                ws.send_json({"type": "set_reasoning", "level": "invalid_level"})
                err = ws.receive_json()
                self.assertEqual(err["type"], "error")
                self.assertEqual(err["stage"], "protocol")

                ws.send_json({"type": "get_state"})
                state_reply = ws.receive_json()
                self.assertEqual(state_reply["reasoning_level"], "high")

    def test_websocket_chat_with_tool_call_and_clear(self) -> None:
        round1 = FakeStream([
            make_chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "call_ws_1",
                        "type": "function",
                        "function": {
                            "name": "write_file",
                            "arguments": json.dumps({"path": "ws_note.txt", "content": "via websocket"}),
                        },
                    }
                ]
            )
        ])
        round2 = FakeStream([
            make_chunk(content="Created "),
            make_chunk(content="ws_note.txt"),
            make_chunk(usage={"prompt_tokens": 10, "completion_tokens": 4}),
        ])

        with patch.object(self.agent, "chat_completion", side_effect=[round1, round2]):
            with TestClient(self.app) as client:
                with client.websocket_connect("/ws") as ws:
                    initial, _, _ = self._receive_handshake(ws)
                    self.assertEqual(initial["type"], "state")

                    ws.send_json({"type": "chat", "text": "Create ws_note.txt"})
                    events = self._collect_until(
                        ws,
                        lambda m: m["type"] == "sessions",
                    )

                    event_types = [e["type"] for e in events]
                    self.assertEqual(
                        event_types,
                        [
                            "status",
                            "tool_call",
                            "tool_result",
                            "status",
                            "token",
                            "token",
                            "stats",
                            "answer",
                            "status",
                            "sessions",
                        ],
                    )
                    self.assertEqual(events[1]["name"], "write_file")
                    self.assertEqual(events[-3]["text"], "Created ws_note.txt")
                    self.assertEqual(
                        (self.workspace / "ws_note.txt").read_text(encoding="utf-8"),
                        "via websocket",
                    )

                    ws.send_json({"type": "clear"})
                    cleared_event = ws.receive_json()
                    self.assertEqual(cleared_event["type"], "cleared")
                    cleared_sessions = ws.receive_json()
                    self.assertEqual(cleared_sessions["type"], "sessions")
                    cleared_state = ws.receive_json()
                    self.assertEqual(cleared_state["type"], "state")
                    self.assertEqual(cleared_state["history_length"], 0)

    def test_websocket_cancel_and_busy_rejection(self) -> None:
        blocked = FakeStream(
            [make_chunk(content="Chunk 1"), make_chunk(content="Chunk 2")],
            block_on_index=1,
        )

        with patch.object(self.agent, "chat_completion", return_value=blocked):
            with TestClient(self.app) as client:
                with client.websocket_connect("/ws") as ws:
                    self._receive_handshake(ws)
                    ws.send_json({"type": "chat", "text": "Long request"})

                    pre_cancel = self._collect_until(ws, lambda m: m["type"] == "token")
                    self.assertEqual(pre_cancel[-1]["text"], "Chunk 1")

                    ws.send_json({"type": "chat", "text": "Second concurrent request"})
                    busy_err = ws.receive_json()
                    self.assertEqual(busy_err["type"], "error")
                    self.assertIn("busy", busy_err["error"].lower())

                    ws.send_json({"type": "cancel"})
                    after_cancel = self._collect_until(
                        ws,
                        lambda m: m["type"] == "status" and m["state"] == "idle",
                    )
                    self.assertTrue(any(e["type"] == "cancelled" for e in after_cancel))
                    self.assertEqual(self.agent.messages, [])

    def test_confirmation_gate_over_websocket_allow_and_reject(self) -> None:
        target_file = self.workspace / "app.txt"
        target_file.write_text("old value", encoding="utf-8")

        round_reject = FakeStream([
            make_chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "call_edit_1",
                        "type": "function",
                        "function": {
                            "name": "replace_in_file",
                            "arguments": json.dumps({"path": "app.txt", "old_text": "old value", "new_text": "bad"}),
                        },
                    }
                ]
            )
        ])
        round_reject_done = FakeStream([make_chunk(content="Rejected as requested.")])

        round_allow = FakeStream([
            make_chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "call_edit_2",
                        "type": "function",
                        "function": {
                            "name": "replace_in_file",
                            "arguments": json.dumps({"path": "app.txt", "old_text": "old value", "new_text": "good value"}),
                        },
                    }
                ]
            )
        ])
        round_allow_done = FakeStream([make_chunk(content="Updated app.txt.")])

        with patch.object(
            self.agent,
            "chat_completion",
            side_effect=[round_reject, round_reject_done, round_allow, round_allow_done],
        ):
            with TestClient(self.app) as client:
                with client.websocket_connect("/ws") as ws:
                    self._receive_handshake(ws)

                    # 1. Reject dangerous action
                    ws.send_json({"type": "chat", "text": "Replace with bad"})
                    until_req = self._collect_until(ws, lambda m: m["type"] == "confirm_request")
                    confirm_req = until_req[-1]
                    self.assertEqual(confirm_req["tool"], "replace_in_file")

                    ws.send_json({"type": "confirm_response", "confirm_id": confirm_req["confirm_id"], "allowed": False})
                    after_reject = self._collect_until(ws, lambda m: m["type"] == "sessions")
                    self.assertTrue(any(e["type"] == "confirm_resolved" and not e["allowed"] for e in after_reject))
                    self.assertTrue(
                        any(e["type"] == "tool_result" and e["summary"] == "Execution rejected by user." for e in after_reject)
                    )
                    self.assertEqual(target_file.read_text(encoding="utf-8"), "old value")

                    # 2. Allow dangerous action
                    ws.send_json({"type": "chat", "text": "Replace with good"})
                    until_req2 = self._collect_until(ws, lambda m: m["type"] == "confirm_request")
                    confirm_req2 = until_req2[-1]
                    ws.send_json({"type": "confirm_response", "confirm_id": confirm_req2["confirm_id"], "allowed": True})
                    after_allow = self._collect_until(ws, lambda m: m["type"] == "sessions")
                    self.assertTrue(any(e["type"] == "confirm_resolved" and e["allowed"] for e in after_allow))
                    self.assertEqual(target_file.read_text(encoding="utf-8"), "good value")

    def test_sqlite_history_persistence_and_chat_switching(self) -> None:
        s1_stream = FakeStream([make_chunk(content="Answer in chat 1")])
        s2_stream = FakeStream([make_chunk(content="Answer in chat 2")])

        with patch.object(self.agent, "chat_completion", side_effect=[s1_stream, s2_stream]):
            with TestClient(self.app) as client:
                with client.websocket_connect("/ws") as ws:
                    init_state, _, _ = self._receive_handshake(ws)
                    session1_id = init_state["active_session_id"]

                    ws.send_json({"type": "chat", "text": "First chat question"})
                    self._collect_until(ws, lambda m: m["type"] == "sessions")

                    ws.send_json({"type": "new_chat"})
                    sessions_ev = ws.receive_json()
                    history_ev = ws.receive_json()
                    state_ev = ws.receive_json()
                    session2_id = state_ev["active_session_id"]
                    self.assertNotEqual(session1_id, session2_id)
                    self.assertEqual(len(sessions_ev["sessions"]), 2)
                    self.assertEqual(history_ev["messages"], [])

                    ws.send_json({"type": "chat", "text": "Second chat question"})
                    self._collect_until(ws, lambda m: m["type"] == "sessions")

                    # Switch back to session 1
                    ws.send_json({"type": "switch_chat", "session_id": session1_id})
                    _sess = ws.receive_json()
                    hist1 = ws.receive_json()
                    st1 = ws.receive_json()
                    self.assertEqual(st1["active_session_id"], session1_id)
                    self.assertEqual(
                        hist1["messages"],
                        [
                            {"role": "user", "text": "First chat question"},
                            {"role": "assistant", "text": "Answer in chat 1", "steps": []},
                        ],
                    )

                    # Delete session 2
                    ws.send_json({"type": "delete_chat", "session_id": session2_id})
                    after_del_sessions = ws.receive_json()
                    _after_del_state = ws.receive_json()
                    self.assertEqual(len(after_del_sessions["sessions"]), 1)

        # Simulate full server restart with a brand new MainAgent + FastAPI app on same SQLite DB
        with patch("core.agent.OpenAI"):
            restarted_agent = MainAgent(workspace=self.workspace)
        restarted_app = server.create_app(agent=restarted_agent, db_path=self.db_path)

        with TestClient(restarted_app) as client:
            with client.websocket_connect("/ws") as ws:
                state_after_restart, sessions_after_restart, history_after_restart = self._receive_handshake(ws)
                self.assertEqual(state_after_restart["active_session_id"], session1_id)
                self.assertEqual(len(sessions_after_restart["sessions"]), 1)
                self.assertEqual(sessions_after_restart["sessions"][0]["title"], "First chat question")
                self.assertEqual(
                    history_after_restart["messages"],
                    [
                        {"role": "user", "text": "First chat question"},
                        {"role": "assistant", "text": "Answer in chat 1", "steps": []},
                    ],
                )

    def test_websocket_background_task_create_run_and_delete(self) -> None:
        plan_stream = FakeStream([make_chunk(content='{"steps": ["Say hello"]}')])
        exec_stream = FakeStream([make_chunk(content="Hello from background task")])
        streams = iter([plan_stream, exec_stream])

        def make_task_agent() -> MainAgent:
            with patch("core.agent.OpenAI"):
                ag = MainAgent(workspace=self.workspace)
            ag.chat_completion = lambda *_a, **_kw: next(streams)  # type: ignore[method-assign]
            return ag

        app_with_tasks = server.create_app(
            agent=self.agent,
            db_path=self.workspace / "tasks_ws.db",
            task_agent_factory=make_task_agent,
        )

        with TestClient(app_with_tasks) as client:
            with client.websocket_connect("/ws") as ws:
                self._receive_handshake(ws)
                ws.send_json({
                    "type": "create_task",
                    "title": "WS Background Job",
                    "goal": "Say hello in background",
                    "schedule_type": "interval",
                    "interval_minutes": 10,
                    "run_now": True,
                })
                events = self._collect_until(ws, lambda m: m["type"] == "task_completed")
                self.assertEqual(events[-1]["status"], "completed")
                self.assertEqual(events[-1]["title"], "WS Background Job")
                self.assertTrue(any(e["type"] == "task_log" for e in events))

                task_id = events[-1]["task_id"]
                ws.send_json({"type": "toggle_task", "task_id": task_id, "enabled": False})
                toggled = ws.receive_json()
                self.assertEqual(toggled["type"], "tasks")
                self.assertFalse(toggled["tasks"][0]["enabled"])

                ws.send_json({"type": "delete_task", "task_id": task_id})
                deleted = ws.receive_json()
                self.assertEqual(deleted["type"], "tasks")
                self.assertEqual(deleted["tasks"], [])

    def test_sidebar_nav_and_agents_and_settings_persistence(self) -> None:
        agents_dir = self.workspace / "agents"
        db_path = self.workspace / "agents_settings.db"
        app1 = server.create_app(agent=self.agent, db_path=db_path, agents_dir=agents_dir)

        with TestClient(app1) as client:
            index_html = client.get("/").text
            self.assertIn('id="nav-tasks-btn"', index_html)
            self.assertIn('id="nav-agents-btn"', index_html)
            self.assertIn('id="nav-settings-btn"', index_html)
            self.assertIn('id="agents-view"', index_html)
            self.assertIn('id="settings-view"', index_html)

            with client.websocket_connect("/ws") as ws:
                self._receive_handshake(ws)

                ws.send_json({"type": "list_agents"})
                agents_payload = ws.receive_json()
                self.assertEqual(agents_payload["type"], "agents")
                self.assertEqual(agents_payload["active_agent"], "main")
                self.assertTrue(any(t["name"] == "run_command" and t["requires_confirm"] for t in agents_payload["tools"]))

                ws.send_json({"type": "save_agent", "name": "../bad", "prompt": "hack"})
                bad_err = ws.receive_json()
                self.assertEqual(bad_err["type"], "error")
                self.assertEqual(bad_err["stage"], "protocol")

                ws.send_json({
                    "type": "save_agent",
                    "name": "reviewer",
                    "display_name": "Code Reviewer",
                    "prompt": "You are a strict code reviewer.",
                    "activate": True,
                })
                upd_agents = ws.receive_json()
                upd_state = ws.receive_json()
                self.assertEqual(upd_agents["active_agent"], "reviewer")
                reviewer_entry = next(a for a in upd_agents["agents"] if a["name"] == "reviewer")
                self.assertEqual(reviewer_entry["display_name"], "Code Reviewer")
                self.assertTrue((agents_dir / "reviewer" / "AGENT.md").is_file())
                self.assertTrue((agents_dir / "reviewer" / "profile.json").is_file())
                self.assertEqual(upd_state["agent_name"], "reviewer")
                self.assertEqual(upd_state["agent_display_name"], "Code Reviewer")

                ws.send_json({
                    "type": "save_agent",
                    "name": "reviewer",
                    "display_name": "Invalid\nName",
                    "prompt": "Still strict.",
                })
                bad_display_err = ws.receive_json()
                self.assertEqual(bad_display_err["type"], "error")
                self.assertEqual(bad_display_err["stage"], "protocol")

                ws.send_json({"type": "delete_agent", "name": "main"})
                main_del_err = ws.receive_json()
                self.assertEqual(main_del_err["type"], "error")

                ws.send_json({
                    "type": "update_settings",
                    "model": "test/custom-model",
                    "reasoning_level": "low",
                    "temperature": 0.4,
                    "max_tool_rounds": 12,
                    "max_history_turns": 60,
                    "api_url": "https://custom.example.com/v1",
                })
                upd_settings = ws.receive_json()
                _sessions = ws.receive_json()
                state_after = ws.receive_json()
                self.assertEqual(upd_settings["type"], "settings")
                self.assertEqual(upd_settings["settings"]["model"], "test/custom-model")
                self.assertEqual(upd_settings["settings"]["temperature"], 0.4)
                self.assertEqual(upd_settings["settings"]["max_tool_rounds"], 12)
                self.assertEqual(upd_settings["settings"]["max_history_turns"], 60)
                self.assertEqual(upd_settings["settings"]["api_url"], "https://custom.example.com/v1")
                self.assertEqual(self.agent.api_url, "https://custom.example.com/v1")
                self.assertEqual(state_after["model"], "test/custom-model")
                self.assertEqual(state_after["reasoning_level"], "low")

                # Saving another setting with unchanged api_url keeps the same client instance
                client_before = self.agent.client
                ws.send_json({
                    "type": "update_settings",
                    "temperature": 0.5,
                    "api_url": "https://custom.example.com/v1",
                })
                upd_settings2 = ws.receive_json()
                _sessions2 = ws.receive_json()
                _state2 = ws.receive_json()
                self.assertEqual(upd_settings2["settings"]["temperature"], 0.5)
                self.assertIs(self.agent.client, client_before)

                # Invalid API URL returns a protocol error and does not mutate the agent
                ws.send_json({"type": "update_settings", "api_url": "ftp://bad.example.com/v1"})
                url_err = ws.receive_json()
                self.assertEqual(url_err["type"], "error")
                self.assertEqual(url_err["stage"], "protocol")
                self.assertEqual(self.agent.api_url, "https://custom.example.com/v1")

                ws.send_json({"type": "update_settings", "temperature": 5.0})
                temp_err = ws.receive_json()
                self.assertEqual(temp_err["type"], "error")
                self.assertEqual(temp_err["stage"], "protocol")

                ws.send_json({"type": "delete_agent", "name": "reviewer"})
                after_del_agents = ws.receive_json()
                after_del_state = ws.receive_json()
                self.assertEqual(after_del_agents["active_agent"], "main")
                self.assertEqual(after_del_state["agent_name"], "main")
                self.assertFalse((agents_dir / "reviewer").exists())

        with patch("core.agent.OpenAI"):
            fresh_agent = MainAgent(workspace=self.workspace)
        app2 = server.create_app(agent=fresh_agent, db_path=db_path, agents_dir=agents_dir)
        with TestClient(app2) as client2:
            with client2.websocket_connect("/ws") as ws2:
                init_state, _, _ = self._receive_handshake(ws2)
                self.assertEqual(init_state["model"], "test/custom-model")
                self.assertEqual(init_state["agent_name"], "main")
                ws2.send_json({"type": "get_settings"})
                persisted = ws2.receive_json()["settings"]
                self.assertEqual(persisted["temperature"], 0.5)
                self.assertEqual(persisted["max_tool_rounds"], 12)
                self.assertEqual(persisted["max_history_turns"], 60)
                self.assertEqual(persisted["api_url"], "https://custom.example.com/v1")
                self.assertEqual(fresh_agent.api_url, "https://custom.example.com/v1")
                with patch("core.agent.OpenAI"):
                    task_agent = app2.state.bridge._build_task_agent()
                self.assertEqual(task_agent.api_url, "https://custom.example.com/v1")

    def test_modular_ui_assets_and_mime_types(self) -> None:
        with TestClient(self.app) as client:
            index_resp = client.get("/")
            self.assertEqual(index_resp.status_code, 200)
            self.assertIn('<script type="module" src="/static/app.js"></script>', index_resp.text)

            js_assets = [
                "/static/app.js",
                "/static/core/clipboard.js",
                "/static/core/dom.js",
                "/static/core/image.js",
                "/static/core/state.js",
                "/static/core/ws.js",
                "/static/core/markdown.js",
                "/static/core/format.js",
                "/static/core/view-loader.js",
                "/static/components/sidebar.js",
                "/static/components/topbar.js",
                "/static/components/toast.js",
                "/static/views/chat/chat.js",
                "/static/views/tasks/tasks.js",
                "/static/views/agents/agents.js",
                "/static/views/memory/memory.js",
                "/static/views/settings/settings.js",
            ]
            for asset in js_assets:
                resp = client.get(asset)
                self.assertEqual(resp.status_code, 200, f"Missing JS asset: {asset}")
                self.assertIn("javascript", resp.headers.get("content-type", ""), f"Bad MIME for {asset}")

            css_assets = [
                "/static/styles.css",
                "/static/styles/tokens.css",
                "/static/styles/base.css",
                "/static/styles/shell.css",
                "/static/views/chat/chat.css",
                "/static/views/tasks/tasks.css",
                "/static/views/agents/agents.css",
                "/static/views/memory/memory.css",
                "/static/views/settings/settings.css",
            ]
            for asset in css_assets:
                resp = client.get(asset)
                self.assertEqual(resp.status_code, 200, f"Missing CSS asset: {asset}")
                self.assertIn("text/css", resp.headers.get("content-type", ""), f"Bad MIME for {asset}")

            html_partials = {
                "/static/views/chat/chat.html": 'id="composer-form"',
                "/static/views/tasks/tasks.html": 'id="task-form"',
                "/static/views/agents/agents.html": 'id="agent-form"',
                "/static/views/memory/memory.html": 'id="memory-form"',
                "/static/views/settings/settings.html": 'id="settings-form"',
            }
            for asset, expected_marker in html_partials.items():
                resp = client.get(asset)
                self.assertEqual(resp.status_code, 200, f"Missing HTML partial: {asset}")
                self.assertIn(expected_marker, resp.text)

    def test_ui_es_module_imports_resolve(self) -> None:
        ui_dir = server.UI_DIR
        export_re = re.compile(r"export\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z0-9_$]+)")
        named_import_re = re.compile(r"import\s*\{([^}]+)\}\s*from\s*[\"']([^\"']+)[\"']", re.S)

        exports_by_file: dict[Path, set[str]] = {}
        for js_path in ui_dir.rglob("*.js"):
            text = js_path.read_text(encoding="utf-8")
            exports_by_file[js_path.resolve()] = set(export_re.findall(text))

        self.assertGreater(len(exports_by_file), 0)
        for js_path in sorted(exports_by_file):
            text = js_path.read_text(encoding="utf-8")
            for match in named_import_re.finditer(text):
                raw_names, raw_specifier = match.group(1), match.group(2)
                target = (js_path.parent / raw_specifier).resolve()
                self.assertIn(target, exports_by_file, f"{js_path}: missing module {raw_specifier}")
                available = exports_by_file[target]
                for part in raw_names.split(","):
                    cleaned = part.strip()
                    if not cleaned:
                        continue
                    imported_name = cleaned.split(" as ")[0].strip()
                    self.assertIn(
                        imported_name,
                        available,
                        f"{js_path}: {raw_specifier} does not export {imported_name!r}",
                    )

    def test_websocket_chat_with_image_resizes_persists_and_rejects_invalid(self) -> None:
        import base64
        import io
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (2048, 1024), (30, 140, 90)).save(buf, format="JPEG")
        wide_data_url = f"data:image/jpeg;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"

        captured_messages: list[list[dict]] = []

        def fake_create(**kwargs):
            captured_messages.append(kwargs["messages"])
            return FakeStream([make_chunk(content="На изображении зелёный прямоугольник.")])

        self.agent.client.chat.completions.create.side_effect = fake_create

        with TestClient(self.app) as client:
            with client.websocket_connect("/ws") as ws:
                self._receive_handshake(ws)

                # Invalid image payload returns protocol error and leaves agent idle
                ws.send_json({"type": "chat", "text": "", "images": ["data:image/svg+xml;base64,PHN2Zz48L3N2Zz4="]})
                err = ws.receive_json()
                self.assertEqual(err["type"], "error")
                self.assertEqual(err["stage"], "protocol")

                # Valid 2048x1024 image is resized to 1024x512 and sent in OpenAI multimodal format
                ws.send_json({"type": "chat", "text": "Что на фото?", "images": [wide_data_url]})
                events = self._collect_until(ws, lambda e: e.get("type") == "sessions")
                self.assertTrue(any(e.get("type") == "answer" for e in events))

                self.assertEqual(len(captured_messages), 1)
                user_msg = captured_messages[0][-1]
                self.assertEqual(user_msg["role"], "user")
                self.assertIsInstance(user_msg["content"], list)
                self.assertEqual(user_msg["content"][0], {"type": "text", "text": "Что на фото?"})
                sent_url = user_msg["content"][1]["image_url"]["url"]
                self.assertTrue(sent_url.startswith("data:image/jpeg;base64,"))

                decoded = Image.open(io.BytesIO(base64.b64decode(sent_url.split(",", 1)[1])))
                self.assertEqual(decoded.size, (1024, 512))

            # Reconnecting restores multimodal user message with image from SQLite
            with client.websocket_connect("/ws") as ws:
                _, sessions, history = self._receive_handshake(ws)
                self.assertEqual(sessions["sessions"][0]["title"], "Что на фото?")
                self.assertEqual(len(history["messages"]), 2)
                self.assertEqual(history["messages"][0]["role"], "user")
                self.assertEqual(history["messages"][0]["text"], "Что на фото?")
                self.assertEqual(len(history["messages"][0]["images"]), 1)
                self.assertEqual(history["messages"][1]["role"], "assistant")

    def test_websocket_memory_crud_search_markdown_and_extraction(self) -> None:
        from types import SimpleNamespace

        with TestClient(self.app) as client:
            with client.websocket_connect("/ws") as ws:
                self._receive_handshake(ws)

                # Create memory
                ws.send_json(
                    {
                        "type": "create_memory",
                        "content": "Uses local SQLite WAL without cloud services",
                        "category": "preference",
                        "key": "storage.mode",
                        "tags": ["sqlite", "local"],
                        "scope": "global",
                        "pinned": True,
                        "importance": 5,
                    }
                )
                saved_evt = ws.receive_json()
                self.assertEqual(saved_evt["type"], "memory_saved")
                mem_id = saved_evt["memory"]["id"]
                upd_evt = ws.receive_json()
                self.assertEqual(upd_evt["type"], "memory_updated")

                # List and search
                ws.send_json({"type": "list_memories"})
                listed = ws.receive_json()
                self.assertEqual(listed["type"], "memories")
                self.assertEqual(len(listed["items"]), 1)
                self.assertEqual(listed["items"][0]["id"], mem_id)

                ws.send_json({"type": "search_memories", "query": "SQLite local"})
                searched = ws.receive_json()
                self.assertEqual(searched["type"], "memories_search_result")
                self.assertEqual([item["id"] for item in searched["items"]], [mem_id])

                # Update, archive, restore
                ws.send_json({"type": "update_memory", "id": mem_id, "pinned": False, "importance": 4})
                updated = ws.receive_json()
                self.assertEqual(updated["type"], "memory_saved")
                self.assertFalse(updated["memory"]["pinned"])
                self.assertEqual(ws.receive_json()["type"], "memory_updated")

                ws.send_json({"type": "delete_memory", "id": mem_id})
                archived = ws.receive_json()
                self.assertEqual(archived["type"], "memory_archived")
                self.assertEqual(archived["id"], mem_id)
                self.assertEqual(ws.receive_json()["type"], "memory_updated")

                ws.send_json({"type": "restore_memory", "id": mem_id})
                restored = ws.receive_json()
                self.assertEqual(restored["type"], "memory_restored")
                self.assertEqual(restored["memory"]["status"], "active")
                self.assertEqual(ws.receive_json()["type"], "memory_updated")

                # Export and import Markdown
                ws.send_json({"type": "export_memories_md"})
                exported = ws.receive_json()
                self.assertEqual(exported["type"], "memories_exported")
                self.assertIn("[key:storage.mode]", exported["markdown"])

                ws.send_json({"type": "import_memories_md", "markdown": "- Imported manual note\n"})
                imported = ws.receive_json()
                self.assertEqual(imported["type"], "memories_imported")
                self.assertEqual(imported["imported"], 1)
                self.assertEqual(ws.receive_json()["type"], "memory_updated")

                # Extract memories from active chat messages
                self.agent.messages = [
                    {"role": "user", "content": "I always run tests with unittest on Windows."},
                    {"role": "assistant", "content": "Got it, I will use unittest."},
                ]
                extract_json = (
                    '{"operations": [{"action": "ADD", "content": "Runs test suite with python -m unittest on Windows", '
                    '"category": "procedure", "key": "test.runner", "tags": ["tests", "windows"], '
                    '"scope": "global", "importance": 4, "pinned": false}]}'
                )
                self.agent.client.chat.completions.create.return_value = SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=extract_json))]
                )

                ws.send_json({"type": "extract_memories_from_chat"})
                extracted = ws.receive_json()
                self.assertEqual(extracted["type"], "memories_extracted")
                self.assertEqual(extracted["added"], 1)
                self.assertEqual(extracted["items"][0]["key"], "test.runner")
                self.assertEqual(ws.receive_json()["type"], "memory_updated")

    def test_theme_persistence_ssr_and_ws_broadcast(self) -> None:
        with TestClient(self.app) as client:
            self.assertEqual(client.get("/api/theme").json(), {"theme": "dark"})
            index_dark = client.get("/")
            self.assertEqual(index_dark.status_code, 200)
            self.assertIn('<html lang="en" data-theme="dark">', index_dark.text)
            self.assertNotIn("theme-boot.js", index_dark.text)

            invalid = client.put("/api/theme", json={"theme": "neon"})
            self.assertEqual(invalid.status_code, 422)

            with client.websocket_connect("/ws") as ws:
                self._receive_handshake(ws)
                saved = client.put("/api/theme", json={"theme": "light"})
                self.assertEqual(saved.status_code, 200)
                self.assertEqual(saved.json(), {"theme": "light"})
                self.assertEqual(ws.receive_json(), {"type": "theme", "theme": "light"})

            self.assertEqual(client.get("/api/theme").json(), {"theme": "light"})
            index_light = client.get("/")
            self.assertIn('<html lang="en" data-theme="light">', index_light.text)

        # New app instance against the same SQLite DB must restore the saved theme immediately
        with patch("core.agent.OpenAI"):
            restarted_agent = MainAgent(workspace=self.workspace)
        restarted_app = server.create_app(agent=restarted_agent, db_path=self.db_path)
        with TestClient(restarted_app) as client:
            self.assertEqual(client.get("/api/theme").json(), {"theme": "light"})
            self.assertIn('<html lang="en" data-theme="light">', client.get("/").text)

    def test_first_run_missing_api_key_configure_in_settings_and_persist_to_env(self) -> None:
        import config

        db_path = self.workspace / "first_run.db"
        env_file = self.workspace / ".env.test"
        with patch.object(config, "API_KEY", "your-api-key-here"), patch("core.agent.OpenAI"):
            unconfigured_agent = MainAgent(workspace=self.workspace, allow_missing_config=True)

        app1 = server.create_app(agent=unconfigured_agent, db_path=db_path, env_file=env_file)
        with TestClient(app1) as client:
            with client.websocket_connect("/ws") as ws:
                init_state, _, _ = self._receive_handshake(ws)
                self.assertFalse(init_state["api_configured"])
                self.assertIn("AI_API_KEY", init_state["missing_config"])

                # Chat is rejected cleanly with config error before API key is configured
                ws.send_json({"type": "chat", "text": "Hello"})
                cfg_err = ws.receive_json()
                self.assertEqual(cfg_err["type"], "error")
                self.assertEqual(cfg_err["stage"], "config")

                # Placeholder API key is rejected
                ws.send_json({"type": "update_settings", "api_key": "your-api-key-here"})
                bad_key = ws.receive_json()
                self.assertEqual(bad_key["type"], "error")
                self.assertEqual(bad_key["stage"], "protocol")

                # Save real API key + API URL + model
                secret_key = "sk-or-v1-supersecret9876"
                with patch("core.agent.OpenAI"):
                    ws.send_json({
                        "type": "update_settings",
                        "model": "openai/gpt-5",
                        "api_url": "https://openrouter.ai/api/v1",
                        "api_key": secret_key,
                    })
                    upd_settings = ws.receive_json()
                    _sessions = ws.receive_json()
                    upd_state = ws.receive_json()

                settings_obj = upd_settings["settings"]
                self.assertTrue(settings_obj["api_key_configured"])
                self.assertTrue(settings_obj["api_configured"])
                self.assertEqual(settings_obj["api_key_masked"], "sk-o••••9876")
                self.assertNotIn(secret_key, json.dumps(upd_settings))
                self.assertTrue(upd_state["api_configured"])
                self.assertEqual(upd_state["missing_config"], [])

                # Secret is written to .env and NEVER persisted in SQLite settings table
                env_text = env_file.read_text(encoding="utf-8")
                self.assertIn(f"AI_API_KEY={secret_key}", env_text)
                self.assertIn("AI_API_URL=https://openrouter.ai/api/v1", env_text)
                self.assertIn("AI_MODEL=openai/gpt-5", env_text)
                self.assertNotIn("api_key", app1.state.bridge.store.get_settings())

                # Saving another setting with blank api_key preserves the existing key
                ws.send_json({"type": "update_settings", "temperature": 0.6, "api_key": ""})
                upd_settings2 = ws.receive_json()
                _sessions2 = ws.receive_json()
                _state2 = ws.receive_json()
                self.assertEqual(upd_settings2["settings"]["temperature"], 0.6)
                self.assertTrue(upd_settings2["settings"]["api_key_configured"])
                self.assertEqual(unconfigured_agent.api_key, secret_key)

        # Restarting server restores API key from the isolated .env file
        with patch.object(config, "API_KEY", ""), patch("core.agent.OpenAI"):
            restarted_agent = MainAgent(workspace=self.workspace, allow_missing_config=True)
            app2 = server.create_app(agent=restarted_agent, db_path=db_path, env_file=env_file)
            with TestClient(app2) as client2:
                with client2.websocket_connect("/ws") as ws2:
                    state2, _, _ = self._receive_handshake(ws2)
                    self.assertTrue(state2["api_configured"])
                    self.assertEqual(restarted_agent.api_key, secret_key)
                    self.assertEqual(restarted_agent.api_url, "https://openrouter.ai/api/v1")
                    self.assertEqual(restarted_agent.model, "openai/gpt-5")


if __name__ == "__main__":
    unittest.main()
