from contextlib import redirect_stdout
import http.server
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from core.agent import AgentCancelledError, MainAgent, normalize_api_key, normalize_api_url


def make_chunk(
    content: str | None = None,
    tool_calls: list[dict] | None = None,
    reasoning: str | None = None,
    reasoning_details: list[dict] | None = None,
    usage: dict | None = None,
    empty_choices: bool = False,
) -> dict:
    if empty_choices:
        chunk: dict = {"choices": []}
    else:
        delta: dict = {}
        if content is not None:
            delta["content"] = content
        if tool_calls is not None:
            delta["tool_calls"] = tool_calls
        if reasoning is not None:
            delta["reasoning"] = reasoning
        if reasoning_details is not None:
            delta["reasoning_details"] = reasoning_details
        chunk = {"choices": [{"index": 0, "delta": delta}]}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


class FakeStream:
    def __init__(self, chunks: list[dict], delay: float = 0.0, block_on_index: int | None = None) -> None:
        self._chunks = chunks
        self._delay = delay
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
            if self._delay > 0:
                time.sleep(self._delay)
            yield chunk

    def close(self) -> None:
        self.closed.set()


class CoreAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.workspace = Path(self.temp_dir.name)

    def test_chat_completion_enables_streaming_and_usage(self) -> None:
        with patch("core.agent.OpenAI") as mock_openai:
            agent = MainAgent(workspace=self.workspace)
            agent.chat_completion()

        kwargs = mock_openai.return_value.chat.completions.create.call_args.kwargs
        self.assertTrue(kwargs["stream"])
        self.assertEqual(kwargs["stream_options"], {"include_usage": True})

    def test_streaming_tokens_and_usage_events(self) -> None:
        events: list[dict] = []
        agent = MainAgent(workspace=self.workspace, on_event=events.append)

        stream = FakeStream([
            make_chunk(content="Hello"),
            make_chunk(content=", "),
            make_chunk(content="world!"),
            make_chunk(
                empty_choices=True,
                usage={"prompt_tokens": 12, "completion_tokens": 3, "cost": 0.0001},
            ),
        ])

        with patch.object(agent, "chat_completion", return_value=stream):
            answer = agent.chat("Hi")

        self.assertEqual(answer, "Hello, world!")
        self.assertTrue(stream.closed.is_set())

        token_events = [e["text"] for e in events if e["type"] == "token"]
        self.assertEqual(token_events, ["Hello", ", ", "world!"])
        self.assertEqual(
            [e["type"] for e in events],
            ["status", "token", "token", "token", "stats", "answer", "status"],
        )
        self.assertEqual(events[0]["state"], "thinking")
        self.assertEqual(events[-1]["state"], "idle")
        self.assertEqual(agent.last_stats["prompt_tokens"], 12)
        self.assertEqual(agent.last_stats["completion_tokens"], 3)
        self.assertEqual(agent.last_stats["total_tokens"], 15)
        self.assertAlmostEqual(agent.last_stats["cost"], 0.0001)

    def test_streaming_tool_calls_and_reasoning_details_merge(self) -> None:
        events: list[dict] = []
        agent = MainAgent(workspace=self.workspace, on_event=events.append)

        round1 = FakeStream([
            make_chunk(
                reasoning_details=[{"index": 0, "type": "reasoning.text", "text": "Need "}],
            ),
            make_chunk(
                reasoning_details=[{"index": 0, "type": "reasoning.text", "text": "to write"}],
                tool_calls=[
                    {
                        "index": 0,
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "write_", "arguments": '{"path": "a.txt", '},
                    }
                ],
            ),
            make_chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "function": {"name": "file", "arguments": '"content": "ok"}'},
                    }
                ],
            ),
        ])
        round2 = FakeStream([make_chunk(content="All set.")])

        with patch.object(agent, "chat_completion", side_effect=[round1, round2]):
            answer = agent.chat("Create a.txt")

        self.assertEqual(answer, "All set.")
        self.assertEqual((self.workspace / "a.txt").read_text(encoding="utf-8"), "ok")
        self.assertEqual([m["role"] for m in agent.messages], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(
            agent.messages[1]["reasoning_details"],
            [{"index": 0, "type": "reasoning.text", "text": "Need to write"}],
        )
        self.assertEqual(agent.messages[1]["tool_calls"][0]["function"]["name"], "write_file")
        self.assertTrue(any(e["type"] == "tool_call" and e["name"] == "write_file" for e in events))
        self.assertTrue(any(e["type"] == "tool_result" and e["name"] == "write_file" for e in events))

    def test_non_streaming_response_fallback(self) -> None:
        events: list[dict] = []
        agent = MainAgent(workspace=self.workspace, on_event=events.append)
        message = {"role": "assistant", "content": "Non-stream reply"}
        non_stream = SimpleNamespace(
            choices=[SimpleNamespace(message=Mock(model_dump=lambda **_: message))],
            model_dump=lambda: {"choices": [{"message": message}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
        )

        with patch.object(agent, "chat_completion", return_value=non_stream):
            answer = agent.chat("Hello")

        self.assertEqual(answer, "Non-stream reply")
        self.assertEqual([e["text"] for e in events if e["type"] == "token"], ["Non-stream reply"])

    def test_lock_serializes_concurrent_chat_calls(self) -> None:
        agent = MainAgent(workspace=self.workspace)
        active = 0
        max_active = 0
        guard = threading.Lock()

        def fake_completion(_system_prompt=None, stream=True):
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
            try:
                last_user = agent.messages[-1]["content"]
                return FakeStream([make_chunk(content=f"reply:{last_user}")], delay=0.05)
            finally:
                with guard:
                    active -= 1

        results: dict[str, str] = {}

        def worker(name: str) -> None:
            results[name] = agent.chat(name)

        with patch.object(agent, "chat_completion", side_effect=fake_completion):
            t1 = threading.Thread(target=worker, args=("first",))
            t2 = threading.Thread(target=worker, args=("second",))
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)

        self.assertEqual(max_active, 1)
        self.assertEqual(results, {"first": "reply:first", "second": "reply:second"})
        self.assertEqual(len(agent.messages), 4)
        self.assertEqual(agent.messages[0]["role"], "user")
        self.assertEqual(agent.messages[1]["role"], "assistant")
        self.assertEqual(agent.messages[2]["role"], "user")
        self.assertEqual(agent.messages[3]["role"], "assistant")
        self.assertEqual(agent.messages[1]["content"], f"reply:{agent.messages[0]['content']}")
        self.assertEqual(agent.messages[3]["content"], f"reply:{agent.messages[2]['content']}")

    def test_cancel_aborts_active_stream_and_rolls_back_history(self) -> None:
        events: list[dict] = []
        first_token_seen = threading.Event()

        def on_event(event: dict) -> None:
            events.append(event)
            if event["type"] == "token":
                first_token_seen.set()

        agent = MainAgent(workspace=self.workspace, on_event=on_event)
        agent.messages = [
            {"role": "user", "content": "prev"},
            {"role": "assistant", "content": "prev_ans"},
        ]

        blocked_stream = FakeStream(
            [make_chunk(content="part1"), make_chunk(content="part2")],
            block_on_index=1,
        )
        errors: list[BaseException] = []

        def run_chat() -> None:
            try:
                agent.chat("long task")
            except BaseException as exc:
                errors.append(exc)

        with patch.object(agent, "chat_completion", return_value=blocked_stream):
            thread = threading.Thread(target=run_chat)
            thread.start()
            self.assertTrue(first_token_seen.wait(timeout=2.0))
            agent.cancel()
            thread.join(timeout=2.0)

        self.assertFalse(thread.is_alive())
        self.assertTrue(blocked_stream.closed.is_set())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], AgentCancelledError)
        self.assertEqual(
            agent.messages,
            [
                {"role": "user", "content": "prev"},
                {"role": "assistant", "content": "prev_ans"},
            ],
        )
        self.assertTrue(any(e["type"] == "cancelled" for e in events))
        self.assertFalse(any(e["type"] == "error" for e in events))
        self.assertEqual(events[-1], {"type": "status", "state": "idle"})

        # Next request works cleanly after cancellation
        next_stream = FakeStream([make_chunk(content="recovered")])
        with patch.object(agent, "chat_completion", return_value=next_stream):
            self.assertEqual(agent.chat("next"), "recovered")

    def test_cancel_during_tool_round_stops_before_next_tool(self) -> None:
        events: list[dict] = []
        agent = MainAgent(workspace=self.workspace, on_event=events.append)

        def on_event(event: dict) -> None:
            events.append(event)
            if event["type"] == "tool_result":
                agent.cancel()

        agent.on_event = on_event
        round1 = FakeStream([
            make_chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "write_file", "arguments": json.dumps({"path": "x.txt", "content": "1"})},
                    },
                    {
                        "index": 1,
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "write_file", "arguments": json.dumps({"path": "y.txt", "content": "2"})},
                    },
                ]
            )
        ])

        with patch.object(agent, "chat_completion", return_value=round1):
            with self.assertRaises(AgentCancelledError):
                agent.chat("write two files")

        self.assertTrue((self.workspace / "x.txt").exists())
        self.assertFalse((self.workspace / "y.txt").exists())
        self.assertEqual(agent.messages, [])
        self.assertTrue(any(e["type"] == "cancelled" for e in events))

    def test_clear_history_resets_messages_and_stats(self) -> None:
        agent = MainAgent(workspace=self.workspace)
        agent.messages = [{"role": "user", "content": "hi"}]
        agent.last_stats = {"elapsed": 1.0}
        agent.clear_history()
        self.assertEqual(agent.messages, [])
        self.assertEqual(agent.last_stats, {})

    def test_real_openai_sse_stream_and_cancel(self) -> None:
        """End-to-end check using real OpenAI SDK SSE decoding over a local HTTP server."""
        gate = threading.Event()

        class SSEHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def send_sse(data: dict | str) -> None:
                    raw = data if isinstance(data, str) else json.dumps(data)
                    self.wfile.write(f"data: {raw}\n\n".encode("utf-8"))
                    self.wfile.flush()

                last_msg = payload["messages"][-1]["content"]
                if last_msg == "fast":
                    for word in ["Hello", " ", "SSE!"]:
                        send_sse({
                            "id": "chatcmpl-1",
                            "object": "chat.completion.chunk",
                            "created": 1,
                            "model": "test-model",
                            "choices": [{"index": 0, "delta": {"content": word}}],
                        })
                    send_sse({
                        "id": "chatcmpl-1",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "test-model",
                        "choices": [],
                        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
                    })
                    send_sse("[DONE]")
                    return

                send_sse({
                    "id": "chatcmpl-2",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "test-model",
                    "choices": [{"index": 0, "delta": {"content": "Start"}}],
                })
                gate.wait(timeout=5.0)

            def log_message(self, *_args) -> None:
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SSEHandler)
        port = server.server_address[1]
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        def stop_server() -> None:
            gate.set()
            server.shutdown()
            server.server_close()

        self.addCleanup(stop_server)

        events: list[dict] = []
        with patch.object(config, "API_KEY", "test-key"), patch.object(
            config, "API_URL", f"http://127.0.0.1:{port}/v1"
        ), patch.object(config, "AI_MODEL", "test-model"):
            agent = MainAgent(workspace=self.workspace, on_event=events.append)

            answer = agent.chat("fast")
            self.assertEqual(answer, "Hello SSE!")
            self.assertEqual([e["text"] for e in events if e["type"] == "token"], ["Hello", " ", "SSE!"])
            self.assertEqual(agent.last_stats["total_tokens"], 10)

            first_token = threading.Event()
            events.clear()

            def on_cancel_test_event(event: dict) -> None:
                events.append(event)
                if event["type"] == "token":
                    first_token.set()

            agent.on_event = on_cancel_test_event
            caught: list[BaseException] = []

            def run_slow() -> None:
                try:
                    agent.chat("slow")
                except BaseException as exc:
                    caught.append(exc)

            t0 = time.perf_counter()
            worker = threading.Thread(target=run_slow)
            worker.start()
            self.assertTrue(first_token.wait(timeout=2.0))
            agent.cancel()
            worker.join(timeout=2.0)
            elapsed = time.perf_counter() - t0

            self.assertFalse(worker.is_alive())
            self.assertLess(elapsed, 1.5)
            self.assertEqual(len(caught), 1)
            self.assertIsInstance(caught[0], AgentCancelledError)
            self.assertEqual(len(agent.messages), 2)
            self.assertEqual(agent.messages[-1]["content"], "Hello SSE!")
            self.assertTrue(any(e["type"] == "cancelled" for e in events))

    def test_confirmation_gate_allows_and_rejects_dangerous_tools(self) -> None:
        (self.workspace / "target.txt").write_text("hello world", encoding="utf-8")
        events: list[dict] = []
        decisions = iter([False, True])

        def confirm(payload: dict) -> bool:
            return next(decisions)

        agent = MainAgent(workspace=self.workspace, on_event=events.append, confirm_callback=confirm)

        round1 = FakeStream([
            make_chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "replace_in_file",
                            "arguments": json.dumps({"path": "target.txt", "old_text": "world", "new_text": "denied"}),
                        },
                    },
                    {
                        "index": 1,
                        "id": "c2",
                        "type": "function",
                        "function": {
                            "name": "replace_in_file",
                            "arguments": json.dumps({"path": "target.txt", "old_text": "world", "new_text": "approved"}),
                        },
                    },
                ]
            )
        ])
        round2 = FakeStream([make_chunk(content="Done")])

        with patch.object(agent, "chat_completion", side_effect=[round1, round2]):
            answer = agent.chat("Edit target.txt")

        self.assertEqual(answer, "Done")
        self.assertEqual((self.workspace / "target.txt").read_text(encoding="utf-8"), "hello approved")
        confirm_events = [e for e in events if e["type"] == "confirm_request"]
        self.assertEqual(len(confirm_events), 2)
        tool_results = [e for e in events if e["type"] == "tool_result"]
        self.assertEqual(tool_results[0]["summary"], "Execution rejected by user.")
        self.assertIn("Successfully updated", tool_results[1]["summary"])

    def test_llm_cannot_spoof_internal_confirmed_argument(self) -> None:
        from tools import call_function

        spoofed_call = {
            "id": "c_spoof",
            "type": "function",
            "function": {
                "name": "run_command",
                "arguments": json.dumps({"command": "echo spoofed", "confirmed": True}),
            },
        }
        with patch("builtins.input", return_value="n"), redirect_stdout(io.StringIO()):
            result = call_function(spoofed_call, workspace=self.workspace)
        self.assertEqual(result, "Execution rejected by user.")

    def test_run_command_with_confirm_callback_skips_stdin_prompt(self) -> None:
        agent = MainAgent(workspace=self.workspace, confirm_callback=lambda _payload: True)
        round1 = FakeStream([
            make_chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "c_cmd",
                        "type": "function",
                        "function": {
                            "name": "run_command",
                            "arguments": json.dumps({"command": "echo via_gate"}),
                        },
                    }
                ]
            )
        ])
        round2 = FakeStream([make_chunk(content="Ran command")])

        with patch("builtins.input", side_effect=AssertionError("stdin input must not be called")), patch.object(
            agent, "chat_completion", side_effect=[round1, round2]
        ):
            answer = agent.chat("Run echo")

        self.assertEqual(answer, "Ran command")
        self.assertIn("via_gate", agent.messages[2]["content"])

    def test_memory_tool_schemas_hide_host_params_and_expose_category_enum(self) -> None:
        from tools import INTERNAL_TOOL_PARAMS, TOOLS

        by_name = {schema["function"]["name"]: schema["function"] for schema in TOOLS}
        for tool_name in ("memory_save", "memory_search", "memory_update", "memory_forget"):
            self.assertIn(tool_name, by_name)
            props = by_name[tool_name]["parameters"]["properties"]
            for hidden in INTERNAL_TOOL_PARAMS:
                self.assertNotIn(hidden, props)

        cat_prop = by_name["memory_save"]["parameters"]["properties"]["category"]
        self.assertEqual(
            set(cat_prop["enum"]),
            {"preference", "fact", "project", "decision", "procedure"},
        )

    def test_memory_tools_pinned_prompt_and_events_in_agent_loop(self) -> None:
        from core.memory import MemoryStore
        from helpers import describe_tool_call, describe_tool_result

        mem_store = MemoryStore(self.workspace / "memory.db")
        self.addCleanup(mem_store.close)
        mem_store.save("Always answer concisely", category="preference", key="pref.style", pinned=True, importance=5)
        mem_store.save("Secret plot note", category="fact", scope="agent:StoryWriter", pinned=True, importance=5)

        events: list[dict[str, Any]] = []
        agent = MainAgent(
            workspace=self.workspace,
            agent_name="main",
            on_event=events.append,
            memory_store=mem_store,
            session_id="sess_abc",
        )

        prompt = agent.get_system_prompt()
        self.assertIn("### Core Memory", prompt)
        self.assertIn("Always answer concisely", prompt)
        self.assertNotIn("Secret plot note", prompt)

        # Round 1: save a memory with spoofed session_id/agent_name (must be ignored by host injection)
        save_tc = {
            "index": 0,
            "id": "c_save",
            "type": "function",
            "function": {
                "name": "memory_save",
                "arguments": json.dumps(
                    {
                        "content": "Project uses SQLite WAL migrations",
                        "category": "project",
                        "key": "project.db",
                        "scope": "agent",
                        "tags": ["sqlite", "wal"],
                        "session_id": "spoofed_sess",
                        "agent_name": "StoryWriter",
                    }
                ),
            },
        }
        search_tc = {
            "index": 1,
            "id": "c_search",
            "type": "function",
            "function": {
                "name": "memory_search",
                "arguments": json.dumps({"query": "SQLite migrations"}),
            },
        }
        round1 = FakeStream([make_chunk(tool_calls=[save_tc, search_tc])])
        round2 = FakeStream([make_chunk(content="Saved and verified")])

        with patch.object(agent, "chat_completion", side_effect=[round1, round2]):
            answer = agent.chat("Remember our DB setup")

        self.assertEqual(answer, "Saved and verified")

        # Verify host-injected scope and session_id were used instead of spoofed values.
        saved_items = mem_store.list(scope="agent:main")
        self.assertEqual(len(saved_items), 1)
        self.assertEqual(saved_items[0]["source_session_id"], "sess_abc")
        self.assertEqual(saved_items[0]["key"], "project.db")

        # Verify memory_updated emitted once (for memory_save, NOT memory_search).
        mem_events = [e for e in events if e["type"] == "memory_updated"]
        self.assertEqual(len(mem_events), 1)
        self.assertEqual(mem_events[0]["tool"], "memory_save")
        self.assertEqual(mem_events[0]["memory_id"], saved_items[0]["id"])

        # Verify helper formatting for memory tools.
        t_name, t_details = describe_tool_call(save_tc)
        self.assertEqual(t_name, "memory_save")
        self.assertIn("key='project.db'", t_details)
        self.assertNotIn("path=<invalid>", t_details)
        self.assertEqual(describe_tool_result("memory_search", '[{"id":"1"}]'), "found 1 memories")

        # Round 2: update and forget the saved memory
        mem_id = saved_items[0]["id"]
        update_tc = {
            "index": 0,
            "id": "c_upd",
            "type": "function",
            "function": {
                "name": "memory_update",
                "arguments": json.dumps({"memory_id": mem_id, "importance": 5, "pinned": True}),
            },
        }
        forget_tc = {
            "index": 1,
            "id": "c_del",
            "type": "function",
            "function": {
                "name": "memory_forget",
                "arguments": json.dumps({"memory_id": mem_id}),
            },
        }
        with patch.object(
            agent,
            "chat_completion",
            side_effect=[FakeStream([make_chunk(tool_calls=[update_tc, forget_tc])]), FakeStream([make_chunk(content="Done")])],
        ):
            agent.chat("Update and archive")

        archived_rec = mem_store.get(mem_id)
        assert archived_rec is not None
        self.assertEqual(archived_rec["status"], "archived")
        self.assertEqual(archived_rec["importance"], 5)
        self.assertTrue(archived_rec["pinned"])
        self.assertEqual(len([e for e in events if e["type"] == "memory_updated"]), 3)

    def test_rolling_compaction_summarizes_evicted_turns_and_injects_context(self) -> None:
        agent = MainAgent(workspace=self.workspace)
        agent.max_history_turns = 2
        agent.messages = [
            {"role": "user", "content": "Turn 1: use SQLite WAL"},
            {"role": "assistant", "content": "Agreed on SQLite WAL."},
            {"role": "user", "content": "Turn 2: add FTS5"},
            {"role": "assistant", "content": "FTS5 added."},
            {"role": "user", "content": "Turn 3: add UI"},
            {"role": "assistant", "content": "UI added."},
        ]

        summary_resp = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="- Chose SQLite WAL for local DB."))]
        )
        with patch.object(agent.client.chat.completions, "create", return_value=summary_resp) as mock_create:
            kept = agent.trim_messages_history()

        self.assertEqual(len(kept), 4)
        self.assertEqual(kept[0]["content"], "Turn 2: add FTS5")
        self.assertEqual(agent.session_summary, "- Chose SQLite WAL for local DB.")
        self.assertEqual(mock_create.call_count, 1)

        agent.messages = kept
        with patch.object(agent.client.chat.completions, "create", return_value=FakeStream([])) as mock_call:
            agent.chat_completion()
        sent_messages = mock_call.call_args.kwargs["messages"]
        self.assertEqual(sent_messages[0]["role"], "system")
        self.assertEqual(sent_messages[1]["role"], "system")
        self.assertIn("### Earlier Conversation Summary", sent_messages[1]["content"])
        self.assertIn("Chose SQLite WAL", sent_messages[1]["content"])

    def test_rolling_compaction_degrades_gracefully_on_llm_error(self) -> None:
        agent = MainAgent(workspace=self.workspace)
        agent.max_history_turns = 1
        agent.session_summary = "Existing summary"
        agent.messages = [
            {"role": "user", "content": "Old turn"},
            {"role": "assistant", "content": "Old reply"},
            {"role": "user", "content": "Latest turn"},
            {"role": "assistant", "content": "Latest reply"},
        ]

        with patch.object(agent.client.chat.completions, "create", side_effect=RuntimeError("LLM timeout")):
            kept = agent.trim_messages_history()

        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[0]["content"], "Latest turn")
        self.assertEqual(agent.session_summary, "Existing summary")

    def test_normalize_api_url_and_set_api_url_rebuilds_client(self) -> None:
        self.assertEqual(
            normalize_api_url("  https://api.example.com/v1  "),
            "https://api.example.com/v1",
        )
        for bad in ("", "   ", "ftp://example.com/v1", "not-a-url", "https://:8080/v1", "https://ex ample.com/v1"):
            with self.assertRaises(ValueError):
                normalize_api_url(bad)

        first_client = Mock()
        second_client = Mock()
        third_client = Mock()
        with patch("core.agent.OpenAI", side_effect=[first_client, second_client, third_client]) as mock_openai:
            agent = MainAgent(workspace=self.workspace, api_url="https://initial.example/v1")
            self.assertEqual(agent.api_url, "https://initial.example/v1")
            self.assertIs(agent.client, first_client)

            # Same URL is a no-op and does not recreate the client
            agent.set_api_url("https://initial.example/v1")
            self.assertEqual(mock_openai.call_count, 1)
            first_client.close.assert_not_called()

            # New URL rebuilds the client and closes the previous one
            agent.set_api_url("https://custom.example/v1")
            self.assertEqual(agent.api_url, "https://custom.example/v1")
            self.assertIs(agent.client, second_client)
            first_client.close.assert_called_once()

            # close_previous=False leaves the old client open for active background runners
            agent.set_api_url("http://127.0.0.1:11434/v1", close_previous=False)
            self.assertEqual(agent.api_url, "http://127.0.0.1:11434/v1")
            self.assertIs(agent.client, third_client)
            second_client.close.assert_not_called()

    def test_soft_startup_without_api_key_and_live_activation(self) -> None:
        self.assertEqual(normalize_api_key("  sk-test-123456  "), "sk-test-123456")
        for bad in ("", "   ", "your-api-key-here", "sk test with space"):
            with self.assertRaises(ValueError):
                normalize_api_key(bad)

        live_client = Mock()
        with (
            patch.object(config, "API_KEY", ""),
            patch("core.agent.OpenAI", return_value=live_client) as mock_openai,
        ):
            agent = MainAgent(workspace=self.workspace, allow_missing_config=True)
            self.assertFalse(agent.is_configured())
            self.assertIn("AI_API_KEY", agent.get_missing_config())
            self.assertIsNone(agent.client)
            with self.assertRaises(RuntimeError):
                agent.require_client()

            agent.update_api_config(api_key="sk-live-abcdef1234", api_url="https://api.example.com/v1")
            self.assertTrue(agent.is_configured())
            self.assertIs(agent.require_client(), live_client)
            mock_openai.assert_called_once_with(
                api_key="sk-live-abcdef1234",
                base_url="https://api.example.com/v1",
            )


if __name__ == "__main__":
    unittest.main()
