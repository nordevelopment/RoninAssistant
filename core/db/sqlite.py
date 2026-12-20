"""Thread-safe SQLite database wrapper with WAL PRAGMAs and versioned .sql migrations."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import NamedTuple

MIGRATIONS_ROOT = Path(__file__).resolve().parent / "migrations"
DEFAULT_BUSY_TIMEOUT_MS = 5000

_NAMESPACE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_MIGRATION_FILE_RE = re.compile(r"^(\d+)_([a-zA-Z0-9][a-zA-Z0-9_-]*)\.sql$")

_MIGRATION_LOCKS_GUARD = threading.Lock()
_MIGRATION_LOCKS: dict[Path, threading.Lock] = {}


class MigrationError(RuntimeError):
    """Raised when SQL migration discovery or execution fails."""


class MigrationFile(NamedTuple):
    """Parsed metadata for a versioned SQL migration script."""

    version: int
    name: str
    path: Path


def _get_migration_lock(db_path: Path) -> threading.Lock:
    """Return a process-wide lock for a resolved database path to serialize migrations."""
    resolved = db_path.resolve()
    with _MIGRATION_LOCKS_GUARD:
        lock = _MIGRATION_LOCKS.get(resolved)
        if lock is None:
            lock = threading.Lock()
            _MIGRATION_LOCKS[resolved] = lock
        return lock


def _discover_migrations(migrations_dir: Path) -> list[MigrationFile]:
    """Scan a directory for NNN_name.sql files ordered by integer version."""
    if not migrations_dir.is_dir():
        raise MigrationError(f"Migrations directory does not exist: {migrations_dir}")

    discovered: dict[int, MigrationFile] = {}
    for entry in sorted(migrations_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_file() or entry.suffix.lower() != ".sql":
            continue
        match = _MIGRATION_FILE_RE.match(entry.name)
        if match is None:
            raise MigrationError(
                f"Invalid migration filename {entry.name!r}; expected '<digits>_<name>.sql'"
            )
        version = int(match.group(1))
        if version < 1:
            raise MigrationError(f"Migration version must be >= 1: {entry.name!r}")
        if version in discovered:
            raise MigrationError(
                f"Duplicate migration version {version}: {discovered[version].name!r} and {entry.name!r}"
            )
        discovered[version] = MigrationFile(version=version, name=entry.name, path=entry)

    return [discovered[version] for version in sorted(discovered)]


class SQLiteDatabase:
    """Thread-safe SQLite connection manager with explicit transactions and SQL migrations."""

    def __init__(self, db_path: Path, *, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS) -> None:
        if busy_timeout_ms < 0:
            raise ValueError("busy_timeout_ms must be non-negative")
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.busy_timeout_ms = int(busy_timeout_ms)
        self._lock = threading.RLock()
        self._tx_depth = 0
        # isolation_level=None puts sqlite3 in explicit-transaction mode so reads never
        # hold implicit write locks and migration scripts execute atomically.
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=self.busy_timeout_ms / 1000.0,
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        self._configure_connection()

    def _configure_connection(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")

    @property
    def connection(self) -> sqlite3.Connection:
        """Return the underlying SQLite connection (for low-level inspection/tests)."""
        return self._conn

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Acquire the connection lock for read-only queries."""
        with self._lock:
            yield self._conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute a write block inside an atomic BEGIN IMMEDIATE transaction (supports nesting)."""
        with self._lock:
            if self._tx_depth == 0:
                self._conn.execute("BEGIN IMMEDIATE")
                self._tx_depth = 1
                try:
                    yield self._conn
                except BaseException:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                    raise
                else:
                    if self._conn.in_transaction:
                        self._conn.execute("COMMIT")
                finally:
                    self._tx_depth = 0
            else:
                savepoint = f"sp_{self._tx_depth}"
                self._conn.execute(f"SAVEPOINT {savepoint}")
                self._tx_depth += 1
                try:
                    yield self._conn
                except BaseException:
                    self._conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                    raise
                else:
                    self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                finally:
                    self._tx_depth -= 1

    def _ensure_migrations_table(self) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    namespace TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    applied_at REAL NOT NULL,
                    PRIMARY KEY (namespace, version)
                )
                """
            )

    def applied_versions(self, namespace: str) -> list[int]:
        """Return sorted applied migration versions for a namespace."""
        if not _NAMESPACE_RE.match(namespace):
            raise ValueError(f"Invalid migration namespace: {namespace!r}")
        with self.read() as conn:
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
            ).fetchone()
            if table is None:
                return []
            rows = conn.execute(
                "SELECT version FROM schema_migrations WHERE namespace = ? ORDER BY version ASC",
                (namespace,),
            ).fetchall()
        return [int(row["version"]) for row in rows]

    def apply_migrations(
        self,
        namespace: str,
        migrations_dir: Path | None = None,
    ) -> list[int]:
        """Apply all pending .sql migrations for namespace in version order."""
        if not _NAMESPACE_RE.match(namespace):
            raise ValueError(f"Invalid migration namespace: {namespace!r}")

        target_dir = Path(migrations_dir) if migrations_dir is not None else (MIGRATIONS_ROOT / namespace)
        migrations = _discover_migrations(target_dir)

        migration_lock = _get_migration_lock(self.db_path)
        applied_now: list[int] = []

        with migration_lock, self._lock:
            if self._tx_depth != 0 or self._conn.in_transaction:
                raise MigrationError("Cannot run migrations while a transaction is active")

            self._ensure_migrations_table()
            already_applied = set(self.applied_versions(namespace))

            for migration in migrations:
                if migration.version in already_applied:
                    continue
                sql_text = migration.path.read_text(encoding="utf-8").strip()
                if not sql_text:
                    raise MigrationError(f"Migration file is empty: {migration.path}")

                # executescript() starts cleanly when no transaction is open; omitting COMMIT
                # from the script keeps the transaction open so recording schema_migrations
                # commits atomically alongside the DDL changes.
                script = f"BEGIN IMMEDIATE;\n{sql_text}\n"
                try:
                    self._conn.executescript(script)
                    if not self._conn.in_transaction:
                        raise MigrationError(
                            f"Migration {migration.name!r} must not commit or roll back its own transaction"
                        )
                    self._conn.execute(
                        """
                        INSERT INTO schema_migrations (namespace, version, name, applied_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (namespace, migration.version, migration.name, time.time()),
                    )
                    self._conn.execute("COMMIT")
                except BaseException as exc:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                    if isinstance(exc, MigrationError):
                        raise
                    raise MigrationError(
                        f"Failed to apply migration {namespace}/{migration.name}: {exc}"
                    ) from exc

                applied_now.append(migration.version)

        return applied_now

    def close(self) -> None:
        """Close the underlying SQLite connection safely."""
        with self._lock:
            self._conn.close()
