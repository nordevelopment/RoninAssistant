"""Unit tests for extracted profile store, tool metadata, presenters, and bridge handlers."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import config
from bridge.handlers import COMMAND_HANDLERS
from bridge.presenters import build_display_history, mask_api_key, mask_api_url
from core.agent import DANGEROUS_TOOLS
from core.profiles import AgentProfileStore, is_valid_agent_name
from tools import TOOLS, get_tools_info


class BridgeModulesTests(unittest.TestCase):
    def test_profile_store_crud_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AgentProfileStore(agents_dir=Path(tmp))

            self.assertTrue(is_valid_agent_name("reviewer-1_a"))
            self.assertFalse(is_valid_agent_name("../escape"))
            self.assertFalse(is_valid_agent_name(""))

            initial = store.list_profiles(active_name="main")
            self.assertEqual([item["name"] for item in initial], ["main"])
            self.assertEqual(initial[0]["display_name"], "main")
            self.assertTrue(initial[0]["is_default"])
            self.assertTrue(initial[0]["is_active"])

            store.save_profile("reviewer", "Be strict and concise.", display_name="Code Reviewer")
            self.assertTrue(store.exists("reviewer"))
            self.assertEqual(store.read_prompt("reviewer"), "Be strict and concise.")

            listed = store.list_profiles(active_name="reviewer")
            self.assertEqual([item["name"] for item in listed], ["main", "reviewer"])
            self.assertEqual(listed[1]["display_name"], "Code Reviewer")
            self.assertTrue(listed[1]["is_active"])

            # Updating prompt without display_name preserves existing display_name
            store.save_profile("reviewer", "Be very strict.")
            listed_again = store.list_profiles(active_name="reviewer")
            self.assertEqual(listed_again[1]["display_name"], "Code Reviewer")

            # Validation rejects multiline or overly long display names
            with self.assertRaises(ValueError):
                store.save_profile("reviewer", "Prompt", display_name="Line1\nLine2")
            with self.assertRaises(ValueError):
                store.save_profile("reviewer", "Prompt", display_name="A" * 61)

            with self.assertRaises(ValueError):
                store.delete_profile("main")

            store.delete_profile("reviewer")
            self.assertFalse(store.exists("reviewer"))
            self.assertFalse((Path(tmp) / "reviewer").exists())
            with self.assertRaises(FileNotFoundError):
                store.delete_profile("reviewer")

    def test_get_tools_info_matches_registered_schemas(self) -> None:
        info = get_tools_info(DANGEROUS_TOOLS)
        self.assertEqual(len(info), len(TOOLS))
        by_name = {item["name"]: item for item in info}
        self.assertIn("run_command", by_name)
        self.assertTrue(by_name["run_command"]["requires_confirm"])
        self.assertTrue(by_name["replace_in_file"]["requires_confirm"])
        self.assertFalse(by_name["read_file"]["requires_confirm"])
        for mem_tool in ("memory_save", "memory_search", "memory_update", "memory_forget"):
            self.assertIn(mem_tool, by_name)
            self.assertFalse(by_name[mem_tool]["requires_confirm"])

    def test_presenters_mask_url_and_project_history(self) -> None:
        self.assertEqual(
            mask_api_url("https://api.example.com/v1/chat?key=secret#frag"),
            "https://api.example.com/v1/chat",
        )
        self.assertEqual(mask_api_url(None), "")
        self.assertEqual(mask_api_key(None), "")
        self.assertEqual(mask_api_key("your-api-key-here"), "")
        self.assertEqual(mask_api_key("sk-or-v1-1234567890abcd"), "sk-o••••abcd")
        self.assertNotIn("1234567890", mask_api_key("sk-or-v1-1234567890abcd"))

    def test_update_env_file_preserves_comments_and_updates_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "# Comment line\nAI_API_KEY=\nAI_API_URL=https://old.example/v1\nDEBUG=False\n",
                encoding="utf-8",
            )
            config.update_env_file(
                env_path,
                {
                    "AI_API_KEY": "sk-live-secret-9999",
                    "AI_MODEL": "openai/gpt-5",
                },
            )
            text = env_path.read_text(encoding="utf-8")
            self.assertIn("# Comment line\n", text)
            self.assertIn("AI_API_KEY=sk-live-secret-9999\n", text)
            self.assertIn("AI_API_URL=https://old.example/v1\n", text)
            self.assertIn("DEBUG=False\n", text)
            self.assertIn("AI_MODEL=openai/gpt-5\n", text)

            with self.assertRaises(ValueError):
                config.update_env_file(env_path, {"AI_API_KEY": "bad\nINJECTED=1"})

        raw_messages = [
            {"role": "user", "content": "Read note.txt"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path": "note.txt"}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "hello world"},
            {"role": "assistant", "content": "It says hello world."},
        ]
        display = build_display_history(raw_messages)
        self.assertEqual(len(display), 2)
        self.assertEqual(display[0], {"role": "user", "text": "Read note.txt"})
        self.assertEqual(display[1]["role"], "assistant")
        self.assertEqual(display[1]["text"], "It says hello world.")
        self.assertEqual(len(display[1]["steps"]), 1)
        self.assertEqual(display[1]["steps"][0]["name"], "read_file")
        self.assertEqual(display[1]["steps"][0]["summary"], "read 11 chars")

    def test_command_handlers_table_contains_all_domains(self) -> None:
        for expected in (
            "chat",
            "cancel",
            "confirm_response",
            "list_agents",
            "save_agent",
            "update_settings",
            "create_task",
            "run_task",
            "start_council",
            "save_council_persona",
            "list_memories",
            "search_memories",
            "create_memory",
            "update_memory",
            "delete_memory",
            "restore_memory",
            "export_memories_md",
            "import_memories_md",
            "extract_memories_from_chat",
        ):
            self.assertIn(expected, COMMAND_HANDLERS)


if __name__ == "__main__":
    unittest.main()
