import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.memory import (
    MemorySearchHit,
    MemoryStore,
    normalize_category,
    normalize_key,
    normalize_scope,
    normalize_tags,
)


class _StubRetriever:
    """Minimal custom retriever verifying pluggable MemoryRetriever protocol."""

    def __init__(self, hits: list[MemorySearchHit]) -> None:
        self.hits = hits
        self.calls: list[tuple[str, Sequence[str] | None, str | None, int | None, bool]] = []

    def search(
        self,
        query: str,
        *,
        scopes: Sequence[str] | None = None,
        category: str | None = None,
        limit: int | None = None,
        touch: bool = True,
    ) -> list[MemorySearchHit]:
        self.calls.append((query, scopes, category, limit, touch))
        return list(self.hits)


class MemoryStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "memory.db"
        self.store = MemoryStore(self.db_path)
        self.addCleanup(self.store.close)

    def test_save_get_update_and_validation(self) -> None:
        saved = self.store.save(
            "User prefers local SQLite without cloud services",
            category="preference",
            key="User.Storage",
            tags=["SQLite", "local", "sqlite"],
            scope="global",
            pinned=True,
            importance=5,
            source_session_id="sess_1",
        )
        self.assertEqual(saved["scope"], "global")
        self.assertEqual(saved["category"], "preference")
        self.assertEqual(saved["key"], "user.storage")
        self.assertEqual(saved["tags"], ["sqlite", "local"])
        self.assertTrue(saved["pinned"])
        self.assertEqual(saved["importance"], 5)
        self.assertEqual(saved["status"], "active")
        self.assertEqual(saved["access_count"], 0)

        fetched = self.store.get(saved["id"])
        self.assertEqual(fetched, saved)

        updated = self.store.update(
            saved["id"],
            content="User prefers SQLite WAL + FTS5",
            tags="sqlite,fts5",
            importance=4,
            pinned=False,
        )
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertEqual(updated["content"], "User prefers SQLite WAL + FTS5")
        self.assertEqual(updated["tags"], ["sqlite", "fts5"])
        self.assertEqual(updated["importance"], 4)
        self.assertFalse(updated["pinned"])

        with self.assertRaises(ValueError):
            self.store.save("   ")
        with self.assertRaises(ValueError):
            normalize_scope("workspace:bad")
        with self.assertRaises(ValueError):
            normalize_scope("agent:../evil")
        with self.assertRaises(ValueError):
            normalize_category("unknown")
        with self.assertRaises(ValueError):
            normalize_key("bad key with spaces")
        with self.assertRaises(ValueError):
            self.store.save("valid", importance=6)
        with self.assertRaises(ValueError):
            self.store.save("valid", importance=True)  # type: ignore[arg-type]
        self.assertEqual(normalize_tags("A, b, a, "), ["a", "b"])

    def test_key_upsert_supersedes_within_same_scope_only(self) -> None:
        v1 = self.store.save("Uses Vue 2", category="preference", key="frontend.framework", scope="global")
        v2 = self.store.save("Switched to React 19", category="preference", key="frontend.framework", scope="global")
        agent_rec = self.store.save(
            "Story uses dark cyberpunk tone",
            category="preference",
            key="frontend.framework",
            scope="agent:StoryWriter",
        )

        old_row = self.store.get(v1["id"])
        assert old_row is not None
        self.assertEqual(old_row["status"], "superseded")
        self.assertEqual(self.store.get(v2["id"])["status"], "active")  # type: ignore[index]
        self.assertEqual(self.store.get(agent_rec["id"])["status"], "active")  # type: ignore[index]

        active_global = self.store.list(scope="global", status="active")
        self.assertEqual([item["id"] for item in active_global], [v2["id"]])

    def test_archive_and_restore_with_key_conflict(self) -> None:
        v1 = self.store.save("Editor: VS Code", key="user.editor")
        v2 = self.store.save("Editor: Neovim", key="user.editor")

        self.assertTrue(self.store.archive(v2["id"]))
        self.assertFalse(self.store.archive(v2["id"]))
        self.assertFalse(self.store.archive("missing_id"))

        restored_v1 = self.store.restore(v1["id"])
        self.assertIsNotNone(restored_v1)
        assert restored_v1 is not None
        self.assertEqual(restored_v1["status"], "active")

        # Restoring v2 must supersede v1 atomically without IntegrityError.
        restored_v2 = self.store.restore(v2["id"])
        assert restored_v2 is not None
        self.assertEqual(restored_v2["status"], "active")
        self.assertEqual(self.store.get(v1["id"])["status"], "superseded")  # type: ignore[index]

    def test_fts5_search_english_tags_and_injection_safety(self) -> None:
        m1 = self.store.save(
            "FastAPI bridge runs on port 8765 locally",
            category="project",
            key="app.port",
            tags=["fastapi", "websocket"],
            importance=4,
        )
        m2 = self.store.save("Archived note about FastAPI", category="project")
        self.store.archive(m2["id"])

        hits = self.store.search("websocket 8765")
        self.assertEqual([h["id"] for h in hits], [m1["id"]])
        self.assertEqual(hits[0]["access_count"], 1)
        self.assertIsNotNone(hits[0]["last_accessed_at"])

        # Re-check touch=False does not increment counter.
        hits_no_touch = self.store.search("app.port", touch=False)
        self.assertEqual([h["id"] for h in hits_no_touch], [m1["id"]])
        self.assertEqual(self.store.get(m1["id"])["access_count"], 1)  # type: ignore[index]

        # Special FTS5 syntax characters must not raise sqlite3.OperationalError.
        safe_hits = self.store.search('NOT ("FastAPI": * ) OR NEAR(8765)')
        self.assertEqual([h["id"] for h in safe_hits], [m1["id"]])

    def test_russian_inflection_and_code_substring_trigram_search(self) -> None:
        ru_mem = self.store.save(
            "Основные проекты на Python и микроконтроллеры ESP32-S3",
            category="project",
            tags=["hardware", "python"],
        )
        self.store.save("Список покупок: молоко и хлеб", category="fact")

        # Inflected Russian query ("проекта" -> matches "проекты" via trigram stem fallback).
        ru_hits = self.store.search("проекта")
        self.assertTrue(ru_hits)
        self.assertEqual(ru_hits[0]["id"], ru_mem["id"])

        # Substring / hardware code match via trigram.
        hw_hits = self.store.search("ESP32")
        self.assertTrue(hw_hits)
        self.assertEqual(hw_hits[0]["id"], ru_mem["id"])

    def test_scope_and_category_filtering_and_ranking(self) -> None:
        low_imp = self.store.save(
            "SQLite storage uses WAL mode",
            category="fact",
            importance=1,
            scope="global",
        )
        high_imp = self.store.save(
            "SQLite storage uses WAL mode with busy_timeout",
            category="decision",
            importance=5,
            pinned=True,
            scope="global",
        )
        other_agent = self.store.save(
            "SQLite plot device in sci-fi story",
            category="fact",
            scope="agent:StoryWriter",
        )

        # Make low_imp appear older so recency + importance favor high_imp clearly.
        with self.store._db.transaction() as conn:
            conn.execute(
                "UPDATE memories SET updated_at = ? WHERE id = ?",
                (time.time() - 90 * 86400, low_imp["id"]),
            )

        hits = self.store.search("SQLite", scopes=["global", "agent:main"])
        hit_ids = [h["id"] for h in hits]
        self.assertNotIn(other_agent["id"], hit_ids)
        self.assertEqual(hit_ids[0], high_imp["id"])

        decision_hits = self.store.search("SQLite", category="decision")
        self.assertEqual([h["id"] for h in decision_hits], [high_imp["id"]])

    def test_pinned_block_respects_scopes_order_and_char_budget(self) -> None:
        self.assertEqual(self.store.get_pinned_block(agent_name="main"), "")

        self.store.save("Global rule one", category="preference", key="rule.1", pinned=True, importance=5)
        self.store.save("Main agent context", category="project", scope="agent:main", pinned=True, importance=4)
        self.store.save("StoryWriter secret", category="fact", scope="agent:StoryWriter", pinned=True, importance=5)
        self.store.save("Not pinned fact", category="fact", pinned=False, importance=5)

        block = self.store.get_pinned_block(agent_name="main", max_chars=2000)
        self.assertIn("### Core Memory", block)
        self.assertIn("Global rule one", block)
        self.assertIn("Main agent context", block)
        self.assertNotIn("StoryWriter secret", block)
        self.assertNotIn("Not pinned fact", block)

        # Strict character budget enforcement.
        for idx in range(20):
            self.store.save(f"Pinned item number {idx} with extra descriptive padding text", pinned=True, importance=3)
        tight_block = self.store.get_pinned_block(agent_name="main", max_chars=220)
        self.assertLessEqual(len(tight_block), 220)
        self.assertTrue(tight_block.startswith("### Core Memory"))

    def test_markdown_export_and_import_roundtrip(self) -> None:
        self.store.save(
            "Always reply concisely without fluff",
            category="preference",
            key="style.concise",
            tags=["style", "tone"],
            scope="global",
            pinned=True,
            importance=5,
        )
        self.store.save(
            "Main protagonist is named Kael",
            category="fact",
            key="hero.name",
            scope="agent:StoryWriter",
            importance=4,
        )

        exported = self.store.export_markdown()
        self.assertIn("## global", exported)
        self.assertIn("## agent:StoryWriter", exported)
        self.assertIn("[pinned]", exported)
        self.assertIn("[key:style.concise]", exported)

        other_store = MemoryStore(Path(self.temp_dir.name) / "imported.db")
        self.addCleanup(other_store.close)

        result = other_store.import_markdown(exported)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(result["skipped"], 0)

        global_items = other_store.list(scope="global")
        self.assertEqual(len(global_items), 1)
        self.assertEqual(global_items[0]["key"], "style.concise")
        self.assertEqual(global_items[0]["tags"], ["style", "tone"])
        self.assertTrue(global_items[0]["pinned"])
        self.assertEqual(global_items[0]["importance"], 5)

        # Re-importing the same Markdown upserts by key without duplicate active rows.
        other_store.import_markdown(exported)
        self.assertEqual(len(other_store.list(scope="global", status="active")), 1)
        self.assertEqual(len(other_store.list(scope="agent:StoryWriter", status="active")), 1)

        # Plain hand-written bullets also import cleanly.
        hand_written = "- Remember to check Windows paths\n- [tags:ops] Run tests before deploy\n"
        plain_result = other_store.import_markdown(hand_written, default_scope="agent:main")
        self.assertEqual(plain_result["imported"], 2)
        self.assertEqual(len(other_store.list(scope="agent:main")), 2)

    def test_custom_retriever_protocol_hook(self) -> None:
        stub = _StubRetriever(hits=[])
        custom_store = MemoryStore(Path(self.temp_dir.name) / "custom.db", retriever=stub)
        self.addCleanup(custom_store.close)

        res = custom_store.search("anything", scope="global", category="fact", limit=3, touch=False)
        self.assertEqual(res, [])
        self.assertEqual(stub.calls, [("anything", ["global"], "fact", 3, False)])

    def test_concurrent_saves_and_searches_under_wal(self) -> None:
        errors: list[Exception] = []

        def writer(worker_id: int) -> None:
            try:
                for idx in range(15):
                    self.store.save(
                        f"Worker {worker_id} note {idx} about SQLite concurrency",
                        tags=[f"w{worker_id}", "concurrency"],
                    )
            except Exception as exc:
                errors.append(exc)

        def reader() -> None:
            try:
                for _ in range(20):
                    self.store.search("SQLite concurrency", limit=5)
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=writer, args=(1,)),
            threading.Thread(target=writer, args=(2,)),
            threading.Thread(target=reader),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(self.store.list(limit=100)), 30)


if __name__ == "__main__":
    unittest.main()
