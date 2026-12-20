import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.council_store import CouncilStore
from core.db import MigrationError, SQLiteDatabase
from core.storage import ChatStore
from core.tasks import TaskStore


class SQLiteDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "app.db"

    def test_connection_pragmas_configured(self) -> None:
        db = SQLiteDatabase(self.db_path, busy_timeout_ms=4321)
        self.addCleanup(db.close)

        with db.read() as conn:
            fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
            mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]

        self.assertEqual(fk, 1)
        self.assertEqual(mode, "wal")
        self.assertEqual(timeout, 4321)

    def test_applies_ordered_migrations_and_is_idempotent(self) -> None:
        mig_dir = self.root / "migs"
        mig_dir.mkdir()
        (mig_dir / "001_create_items.sql").write_text(
            "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL);\n",
            encoding="utf-8",
        )
        (mig_dir / "002_add_trigger.sql").write_text(
            """
            CREATE TABLE audit (item_id INTEGER NOT NULL);
            CREATE TRIGGER trg_items_audit AFTER INSERT ON items BEGIN
                INSERT INTO audit (item_id) VALUES (NEW.id);
            END;
            """,
            encoding="utf-8",
        )

        db = SQLiteDatabase(self.db_path)
        self.addCleanup(db.close)

        first = db.apply_migrations("sample", migrations_dir=mig_dir)
        second = db.apply_migrations("sample", migrations_dir=mig_dir)

        self.assertEqual(first, [1, 2])
        self.assertEqual(second, [])
        self.assertEqual(db.applied_versions("sample"), [1, 2])

        with db.transaction() as conn:
            conn.execute("INSERT INTO items (id, name) VALUES (7, 'alpha')")
        with db.read() as conn:
            audit_rows = [row["item_id"] for row in conn.execute("SELECT item_id FROM audit").fetchall()]
        self.assertEqual(audit_rows, [7])

    def test_failed_migration_rolls_back_atomically(self) -> None:
        mig_dir = self.root / "bad_migs"
        mig_dir.mkdir()
        (mig_dir / "001_broken.sql").write_text(
            """
            CREATE TABLE partial_table (id INTEGER PRIMARY KEY);
            INSERT INTO partial_table (id) VALUES (1);
            CREATE TABLE syntax error here;
            """,
            encoding="utf-8",
        )

        db = SQLiteDatabase(self.db_path)
        self.addCleanup(db.close)

        with self.assertRaises(MigrationError):
            db.apply_migrations("broken", migrations_dir=mig_dir)

        self.assertEqual(db.applied_versions("broken"), [])
        with db.read() as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='partial_table'"
            ).fetchone()
        self.assertIsNone(row)

    def test_migration_validation_rejects_bad_filenames_and_duplicates(self) -> None:
        db = SQLiteDatabase(self.db_path)
        self.addCleanup(db.close)

        bad_name_dir = self.root / "bad_name"
        bad_name_dir.mkdir()
        (bad_name_dir / "init.sql").write_text("CREATE TABLE a (id INT);", encoding="utf-8")
        with self.assertRaises(MigrationError):
            db.apply_migrations("badname", migrations_dir=bad_name_dir)

        dup_dir = self.root / "dup"
        dup_dir.mkdir()
        (dup_dir / "001_first.sql").write_text("CREATE TABLE a (id INT);", encoding="utf-8")
        (dup_dir / "1_second.sql").write_text("CREATE TABLE b (id INT);", encoding="utf-8")
        with self.assertRaises(MigrationError):
            db.apply_migrations("dup", migrations_dir=dup_dir)

        with self.assertRaises(ValueError):
            db.apply_migrations("INVALID NAMESPACE")

    def test_nested_transactions_support_savepoint_rollback(self) -> None:
        mig_dir = self.root / "tx_migs"
        mig_dir.mkdir()
        (mig_dir / "001_init.sql").write_text(
            "CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);",
            encoding="utf-8",
        )

        db = SQLiteDatabase(self.db_path)
        self.addCleanup(db.close)
        db.apply_migrations("tx", migrations_dir=mig_dir)

        with db.transaction() as conn:
            conn.execute("INSERT INTO kv (k, v) VALUES ('outer', 'kept')")
            try:
                with db.transaction() as inner_conn:
                    inner_conn.execute("INSERT INTO kv (k, v) VALUES ('inner', 'discarded')")
                    raise RuntimeError("abort inner")
            except RuntimeError:
                pass

        with db.read() as conn:
            rows = {row["k"]: row["v"] for row in conn.execute("SELECT k, v FROM kv").fetchall()}
        self.assertEqual(rows, {"outer": "kept"})

    def test_existing_legacy_db_upgrades_without_data_loss(self) -> None:
        # Simulate a pre-refactor chats.db with no schema_migrations table.
        legacy = sqlite3.connect(str(self.db_path))
        legacy.executescript(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                reasoning_level TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            INSERT INTO sessions VALUES ('s1', 'Legacy Chat', 'medium', 1.0, 2.0);
            """
        )
        legacy.commit()
        legacy.close()

        chat_store = ChatStore(self.db_path)
        task_store = TaskStore(self.db_path)
        council_store = CouncilStore(self.db_path)
        self.addCleanup(chat_store.close)
        self.addCleanup(task_store.close)
        self.addCleanup(council_store.close)

        session = chat_store.get_session("s1")
        self.assertIsNotNone(session)
        assert session is not None
        self.assertEqual(session["title"], "Legacy Chat")
        self.assertEqual(session["summary"], "")
        self.assertEqual(chat_store._db.applied_versions("chats"), [1, 2])
        self.assertEqual(task_store._db.applied_versions("tasks"), [1])
        self.assertEqual(council_store._db.applied_versions("council"), [1])

    def test_concurrent_writes_across_all_three_stores_on_shared_db(self) -> None:
        chat_store = ChatStore(self.db_path)
        task_store = TaskStore(self.db_path)
        council_store = CouncilStore(self.db_path)
        self.addCleanup(chat_store.close)
        self.addCleanup(task_store.close)
        self.addCleanup(council_store.close)

        errors: list[Exception] = []

        def write_chats() -> None:
            try:
                for i in range(15):
                    s = chat_store.create_session(title=f"Chat {i}")
                    chat_store.save_messages(s["id"], [{"role": "user", "content": f"hi {i}"}])
            except Exception as exc:
                errors.append(exc)

        def write_tasks() -> None:
            try:
                for i in range(15):
                    t = task_store.create_task(goal=f"Goal {i}")
                    run = task_store.create_run(t["id"], "manual")
                    task_store.append_log(run["id"], t["id"], "info", f"step {i}")
            except Exception as exc:
                errors.append(exc)

        def write_councils() -> None:
            try:
                for i in range(10):
                    council_store.create_council(
                        question=f"Q {i}",
                        participants=[],
                        moderator_id="pragmatist",
                        moderator_name="Артём",
                    )
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=write_chats),
            threading.Thread(target=write_tasks),
            threading.Thread(target=write_councils),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(chat_store.list_sessions()), 15)
        self.assertEqual(len(task_store.list_tasks()), 15)
        self.assertEqual(len(council_store.list_councils()), 10)


if __name__ == "__main__":
    unittest.main()
