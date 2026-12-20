import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.storage import ChatStore, DEFAULT_CHAT_TITLE


class ChatStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "chats.db"

    def test_create_list_save_and_reload_across_restart(self) -> None:
        store = ChatStore(self.db_path)
        s1 = store.create_session(reasoning_level="low")
        self.assertEqual(s1["title"], DEFAULT_CHAT_TITLE)

        messages = [
            {"role": "user", "content": "Create a hello world script in Python"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}],
                "reasoning_details": [{"index": 0, "type": "reasoning.text", "text": "plan"}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "Created hello.py"},
            {"role": "assistant", "content": "Done!"},
        ]
        store.save_messages(s1["id"], messages)
        store.update_reasoning_level(s1["id"], "high")
        store.close()

        reopened = ChatStore(self.db_path)
        self.addCleanup(reopened.close)
        sessions = reopened.list_sessions()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["title"], "Create a hello world script in Python")
        self.assertEqual(sessions[0]["reasoning_level"], "high")
        self.assertEqual(sessions[0]["message_count"], 4)
        self.assertEqual(reopened.load_messages(s1["id"]), messages)

    def test_delete_session_cascades_and_clear_resets_title(self) -> None:
        store = ChatStore(self.db_path)
        self.addCleanup(store.close)
        s1 = store.create_session()
        s2 = store.create_session(title="Second")
        store.save_messages(s1["id"], [{"role": "user", "content": "Hello"}])
        self.assertEqual(store.get_session(s1["id"])["title"], "Hello")

        store.save_messages(s1["id"], [])
        self.assertEqual(store.get_session(s1["id"])["title"], DEFAULT_CHAT_TITLE)
        self.assertEqual(store.load_messages(s1["id"]), [])

        self.assertTrue(store.delete_session(s2["id"]))
        self.assertFalse(store.delete_session("missing"))
        self.assertEqual([s["id"] for s in store.list_sessions()], [s1["id"]])

    def test_session_summary_persists_and_clears_on_empty_messages(self) -> None:
        store = ChatStore(self.db_path)
        s1 = store.create_session(title="Long chat")
        self.assertEqual(s1["summary"], "")
        self.assertEqual(store.get_summary(s1["id"]), "")

        store.update_summary(s1["id"], "- Decided on SQLite WAL\n- Keep zero cloud deps")
        self.assertEqual(store.get_summary(s1["id"]), "- Decided on SQLite WAL\n- Keep zero cloud deps")
        store.close()

        reopened = ChatStore(self.db_path)
        self.addCleanup(reopened.close)
        loaded = reopened.get_session(s1["id"])
        assert loaded is not None
        self.assertEqual(loaded["summary"], "- Decided on SQLite WAL\n- Keep zero cloud deps")

        reopened.save_messages(s1["id"], [])
        self.assertEqual(reopened.get_summary(s1["id"]), "")


if __name__ == "__main__":
    unittest.main()

