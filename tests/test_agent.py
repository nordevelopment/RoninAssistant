import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import config
import main
import tools
from helpers import show_formatted_response


def tool_call(name, arguments, call_id="call_1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def response(message):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=Mock(model_dump=lambda **_: message))],
        model_dump=lambda: {"choices": [{"message": message}], "usage": {}},
    )


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace_patch = patch.object(tools, "WORKSPACE", Path(self.temporary.name))
        self.workspace_patch.start()
        self.addCleanup(self.workspace_patch.stop)
        self.debug_patch = patch.object(config, "DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

    def test_file_tools_and_path_boundary(self):
        create = tool_call("write_file", {"path": "sub/hello-world.txt", "content": "Hello!"})
        self.assertEqual(tools.call_function(create), "Created sub/hello-world.txt")
        self.assertIn("Tool error:", tools.call_function(create))
        self.assertEqual(
            tools.call_function(tool_call("read_file", {"path": "sub/hello-world.txt"})),
            "Hello!",
        )
        self.assertEqual(
            json.loads(tools.call_function(tool_call("list_files", {"path": "."}))),
            ["sub"],
        )
        self.assertIn(
            "Tool error:",
            tools.call_function(tool_call("read_file", {"path": "../.env"})),
        )

    def test_tool_messages_precede_next_completion(self):
        call = tool_call("write_file", {"path": "hello-world", "content": "Hello"})
        reasoning_details = [{"type": "reasoning.text", "text": "Need to create a file"}]
        first = response({
            "role": "assistant", "content": None, "tool_calls": [call],
            "reasoning": "Need to create a file", "reasoning_details": reasoning_details,
        })
        second = response({"role": "assistant", "content": "Done"})
        messages = [{"role": "user", "content": "Create a file"}]
        agent = main.MainAgent()
        agent.messages = messages
        with patch.object(main.MainAgent, "chat_completion", side_effect=[first, second]) as completion, redirect_stdout(io.StringIO()):
            self.assertEqual(agent.run_agent_loop(), "Done")
        self.assertEqual(completion.call_count, 2)
        self.assertEqual([message["role"] for message in messages], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(messages[1]["reasoning_details"], reasoning_details)
        self.assertNotIn("reasoning", messages[1])
        self.assertEqual(messages[2]["tool_call_id"], call["id"])
        self.assertEqual((Path(self.temporary.name) / "hello-world").read_text(), "Hello")

    def test_model_uses_config_ai_model(self):
        with patch("core.agent.OpenAI") as client_class, patch.object(
            main.config, "AI_MODEL", "qwen/qwen3.7-flash"
        ):
            agent = main.MainAgent()
            agent.chat_completion()
            agent.chat_completion()
        client_class.assert_called_once_with(
            api_key=main.config.API_KEY, base_url=main.config.API_URL
        )
        self.assertEqual(client_class.return_value.chat.completions.create.call_count, 2)
        self.assertEqual(
            client_class.return_value.chat.completions.create.call_args.kwargs["model"],
            "qwen/qwen3.7-flash",
        )
        self.assertEqual(
            client_class.return_value.chat.completions.create.call_args.kwargs["messages"][0],
            {"role": "system", "content": agent.get_system_prompt()},
        )

    def test_reasoning_level_is_always_sent(self):
        with patch("core.agent.OpenAI") as client_class, patch.object(main.config, "REASONING_LEVEL", "none"):
            main.MainAgent().chat_completion()
        self.assertEqual(
            client_class.return_value.chat.completions.create.call_args.kwargs["extra_body"],
            {"reasoning": {"effort": "none"}},
        )

        with patch("core.agent.OpenAI") as client_class, patch.object(main.config, "REASONING_LEVEL", "low"):
            main.MainAgent().chat_completion()
        self.assertEqual(
            client_class.return_value.chat.completions.create.call_args.kwargs["extra_body"],
            {"reasoning": {"effort": "low"}},
        )

    def test_tool_log_shows_call_and_result_without_file_content(self):
        call = tool_call("write_file", {"path": "note.txt", "content": "private-text"})
        first = response({"role": "assistant", "content": None, "tool_calls": [call]})
        second = response({"role": "assistant", "content": "Done"})
        output = io.StringIO()
        agent = main.MainAgent(on_event=main.create_cli_event_handler())
        with patch.object(main.MainAgent, "chat_completion", side_effect=[first, second]):
            with redirect_stdout(output):
                agent.chat("Create a file")
        log = output.getvalue()
        self.assertIn("[MODEL] request #1", log)
        self.assertIn("[MODEL] response #1 received in", log)
        self.assertIn("[TOOL] call write_file(path='note.txt', content=12 chars)", log)
        self.assertIn("[TOOL] write_file -> Created note.txt", log)
        self.assertIn("[MODEL] request #2", log)
        self.assertIn("[MODEL] response #2 received in", log)
        self.assertIn("[MODEL] final response", log)
        self.assertNotIn("private-text", log)
        self.assertEqual(
            [message["role"] for message in agent.messages],
            ["user", "assistant", "tool", "assistant"],
        )

    def test_main_calls_agent_chat(self):
        output = io.StringIO()
        with patch.object(main.MainAgent, "chat", return_value="Done") as chat, patch(
            "builtins.input", side_effect=["Hi", "/exit"]
        ), redirect_stdout(output):
            main.main()
        chat.assert_called_once_with("Hi", detailed=config.DEBUG)
        self.assertIn("Ronin", output.getvalue())
        self.assertIn("Done", output.getvalue())

    def test_debug_false_silences_logs(self):
        with patch.object(config, "DEBUG", False):
            output = io.StringIO()
            with redirect_stdout(output):
                main.log_event("MODEL", "Should not appear")
                show_formatted_response({"choices": []})
            self.assertEqual(output.getvalue(), "")

    def test_failed_ai_request_is_logged(self):
        output = io.StringIO()
        agent = main.MainAgent(on_event=main.create_cli_event_handler())
        with patch.object(main.MainAgent, "chat_completion", side_effect=RuntimeError("API failed")):
            with redirect_stdout(output), self.assertRaisesRegex(RuntimeError, "API failed"):
                agent.chat("Hi")
        self.assertIn("[MODEL] request #1 failed after", output.getvalue())
        self.assertEqual(agent.messages, [])

    def test_compact_response_shows_full_reasoning_once_and_usage(self):
        response_data = {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "reasoning": "long private reasoning",
                    "reasoning_details": [{"text": "long private reasoning"}],
                    "tool_calls": [tool_call("write_file", {"path": "x.txt", "content": "secret"})],
                },
            }],
            "usage": {
                "prompt_tokens": 524,
                "completion_tokens": 518,
                "completion_tokens_details": {"reasoning_tokens": 458},
                "cost": 0.00008306,
            },
        }
        output = io.StringIO()
        with redirect_stdout(output):
            show_formatted_response(response_data)
        self.assertIn("finish=tool_calls | tools=write_file", output.getvalue())
        self.assertIn("tokens=524 in / 518 out (458 reasoning)", output.getvalue())
        self.assertIn("cost=$0.00008306", output.getvalue())
        self.assertIn("[REASONING]\nlong private reasoning", output.getvalue())
        self.assertEqual(output.getvalue().count("long private reasoning"), 1)
        self.assertNotIn("secret", output.getvalue())

        output = io.StringIO()
        with redirect_stdout(output):
            show_formatted_response(response_data, detailed=True)
        self.assertIn("long private reasoning", output.getvalue())
        self.assertNotIn("secret", output.getvalue())

    def test_reasoning_details_fallback_is_complete(self):
        response_data = {
            "choices": [{
                "message": {"reasoning_details": [{"text": "thinking " * 100}]},
            }],
        }
        output = io.StringIO()
        with redirect_stdout(output):
            show_formatted_response(response_data)
        self.assertIn("[REASONING]\n" + "thinking " * 99 + "thinking", output.getvalue())
        self.assertNotIn("…", output.getvalue())

    def test_replace_in_file(self):
        # 1. Create a file
        create = tool_call("write_file", {"path": "doc.txt", "content": "Line 1\nTarget Line\nLine 3"})
        self.assertEqual(tools.call_function(create), "Created doc.txt")

        # 2. Successful replace
        replace = tool_call(
            "replace_in_file",
            {"path": "doc.txt", "old_text": "Target Line", "new_text": "Updated Line"},
        )
        self.assertEqual(tools.call_function(replace), "Successfully updated doc.txt")
        self.assertEqual(
            tools.call_function(tool_call("read_file", {"path": "doc.txt"})),
            "Line 1\nUpdated Line\nLine 3",
        )

        # 3. Target text not found
        missing = tool_call(
            "replace_in_file",
            {"path": "doc.txt", "old_text": "Non-existent", "new_text": "Something"},
        )
        self.assertIn("Tool error: Target text not found", tools.call_function(missing))

        # 4. Duplicate target text (non-unique)
        duplicate_file = tool_call("write_file", {"path": "dup.txt", "content": "echo\necho\necho"})
        tools.call_function(duplicate_file)
        duplicate = tool_call(
            "replace_in_file",
            {"path": "dup.txt", "old_text": "echo", "new_text": "unique"},
        )
        self.assertIn("Tool error: Target text found 3 times", tools.call_function(duplicate))

    def test_read_file_pagination(self):
        lines = "\n".join(f"Line {i}" for i in range(1, 21))
        tools.call_function(tool_call("write_file", {"path": "paged.txt", "content": lines}))

        # Read first 5 lines
        paged1 = tools.call_function(tool_call("read_file", {"path": "paged.txt", "start_line": 1, "max_lines": 5}))
        self.assertEqual(paged1, "Line 1\nLine 2\nLine 3\nLine 4\nLine 5\n")

        # Read lines 6 to 10
        paged2 = tools.call_function(tool_call("read_file", {"path": "paged.txt", "start_line": 6, "max_lines": 5}))
        self.assertEqual(paged2, "Line 6\nLine 7\nLine 8\nLine 9\nLine 10\n")

    def test_registry_schemas_exclude_workspace(self):
        from tools.registry import registry
        schemas = registry.get_schemas()
        names = [s["function"]["name"] for s in schemas]
        self.assertIn("replace_in_file", names)
        self.assertIn("run_command", names)
        for s in schemas:
            props = s["function"]["parameters"]["properties"]
            self.assertNotIn("workspace", props, f"workspace must not be exposed to LLM in {s['function']['name']}")

    def test_run_command_confirmation(self):
        cmd = tool_call("run_command", {"command": "echo Hello"})

        # Rejected by user
        with patch("builtins.input", return_value="n"), redirect_stdout(io.StringIO()):
            res = tools.call_function(cmd)
            self.assertEqual(res, "Execution rejected by user.")

        # Accepted by user
        with patch("builtins.input", return_value="y"), redirect_stdout(io.StringIO()):
            res = tools.call_function(cmd)
            self.assertIn("Hello", res)

    def test_format_stats(self):
        stats = {
            "elapsed": 1.45,
            "prompt_tokens": 890,
            "completion_tokens": 120,
            "total_tokens": 1010,
            "cost": 0.000045,
            "rounds": 2,
        }
        formatted = main.format_stats(stats)
        self.assertIn("1.45s", formatted)
        self.assertIn("1,010", formatted)
        self.assertIn("890 in / 120 out", formatted)
        self.assertIn("$0.000045", formatted)
        self.assertIn("2 rounds", formatted)

    def test_format_stats_zero_elapsed(self):
        stats = {
            "elapsed": 0.0,
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
        }
        formatted = main.format_stats(stats)
        self.assertIn("0.00s", formatted)
        self.assertIn("120", formatted)

    def test_registry_generic_and_optional_types(self):
        from tools.registry import ToolRegistry
        custom_registry = ToolRegistry()

        @custom_registry.tool
        def sample_tool(items: list[str], mapping: dict[str, int], flag: bool | None = None) -> str:
            """Sample tool description."""
            return "ok"

        schemas = custom_registry.get_schemas()
        self.assertEqual(len(schemas), 1)
        params = schemas[0]["function"]["parameters"]["properties"]
        self.assertEqual(params["items"]["type"], "array")
        self.assertEqual(params["items"]["items"]["type"], "string")
        self.assertEqual(params["mapping"]["type"], "object")
        self.assertEqual(params["flag"]["type"], "boolean")
        self.assertNotIn("flag", schemas[0]["function"]["parameters"]["required"])

    def test_registry_handles_unexpected_exception(self):
        from tools.registry import ToolRegistry
        custom_registry = ToolRegistry()

        @custom_registry.tool
        def failing_tool() -> str:
            """Tool that raises unexpected error."""
            raise KeyError("missing_key")

        call = {"function": {"name": "failing_tool", "arguments": "{}"}}
        result = custom_registry.execute(call)
        self.assertIn("Tool error: 'missing_key'", result)

    def test_tool_rounds_limit_preserves_messages(self):
        call = tool_call("write_file", {"path": "step.txt", "content": "data"})
        # Infinite tool call response
        tool_loop_resp = response({"role": "assistant", "content": None, "tool_calls": [call]})
        agent = main.MainAgent()
        agent.messages = [{"role": "user", "content": "Keep looping"}]
        with patch.object(main.MainAgent, "chat_completion", return_value=tool_loop_resp), redirect_stdout(io.StringIO()):
            answer = agent.chat("Keep looping")

        self.assertIn("reached limit", answer)
        self.assertGreater(len(agent.messages), 1)
        self.assertTrue(any(msg.get("role") == "tool" for msg in agent.messages))

    def test_system_prompt_fallback_missing_and_empty(self):
        # 1. Non-existent agent directory/file
        missing_agent = main.MainAgent(agent_name="non_existent_profile")
        self.assertEqual(missing_agent.get_system_prompt(), config.DEFAULT_SYSTEM_PROMPT.strip())

        # 2. Empty or whitespace file
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            empty_file = temp_path / "AGENT.md"
            empty_file.write_text("   \n\t  ", encoding="utf-8")
            with patch.object(config, "BASE_DIR", temp_path / "root"):
                agent = main.MainAgent()
                with patch("pathlib.Path.is_file", return_value=True), patch("pathlib.Path.read_text", return_value="   \n"):
                    self.assertEqual(agent.get_system_prompt(), config.DEFAULT_SYSTEM_PROMPT.strip())

        # 3. chat_completion with empty string falls back to DEFAULT_SYSTEM_PROMPT
        with patch.object(missing_agent.client.chat.completions, "create") as mock_create:
            missing_agent.chat_completion(system_prompt="   ")
            messages = mock_create.call_args.kwargs["messages"]
            self.assertEqual(messages[0]["content"], config.DEFAULT_SYSTEM_PROMPT.strip())

    def test_main_exits_when_config_is_missing(self):
        output = io.StringIO()
        with patch.object(main.config, "API_KEY", None), patch("sys.exit", side_effect=SystemExit(1)) as mock_exit, redirect_stdout(output):
            with self.assertRaises(SystemExit):
                main.main()
        mock_exit.assert_called_once_with(1)

    def test_agent_init_raises_when_config_is_missing(self):
        with patch.object(main.config, "API_KEY", ""):
            with self.assertRaises(ValueError) as ctx:
                main.MainAgent()
            self.assertIn("AI_API_KEY", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
