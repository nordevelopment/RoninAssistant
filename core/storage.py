"""SQLite-backed persistence for chat sessions, OpenAI message histories, and runtime settings."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import time
from typing import Any, TypedDict
import uuid

import config
from core.db import SQLiteDatabase
from core.images import extract_user_message_parts

DEFAULT_DB_PATH = config.BASE_DIR / "data" / "chats.db"
DEFAULT_CHAT_TITLE = "New Chat"


class ChatSessionRecord(TypedDict):
    id: str
    title: str
    reasoning_level: str
    summary: str
    created_at: float
    updated_at: float


class ChatSessionSummary(ChatSessionRecord):
    message_count: int


def _derive_auto_title(messages: list[dict[str, Any]], current_title: str) -> str:
    """Derive a chat title from the first user message when still set to the default."""
    if not messages:
        return DEFAULT_CHAT_TITLE
    if current_title != DEFAULT_CHAT_TITLE:
        return current_title

    for msg in messages:
        if msg.get("role") != "user":
            continue
        text_part, image_parts = extract_user_message_parts(msg.get("content"))
        candidate = " ".join(text_part.split())
        if candidate:
            return candidate[:56] + ("..." if len(candidate) > 56 else "")
        if image_parts:
            return "Изображение"
    return current_title


class ChatStore:
    """Thread-safe SQLite repository for chat sessions, message turns, and settings."""

    MIGRATION_NAMESPACE = "chats"

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self._db = SQLiteDatabase(self.db_path)
        self._db.apply_migrations(self.MIGRATION_NAMESPACE)

    @property
    def _conn(self) -> sqlite3.Connection:
        return self._db.connection

    def close(self) -> None:
        self._db.close()

    def create_session(
        self,
        title: str = DEFAULT_CHAT_TITLE,
        reasoning_level: str | None = None,
    ) -> ChatSessionSummary:
        now = time.time()
        session_id = uuid.uuid4().hex[:12]
        level = (reasoning_level or config.REASONING_LEVEL or "medium").lower()
        clean_title = title.strip() or DEFAULT_CHAT_TITLE
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sessions (id, title, reasoning_level, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, clean_title, level, now, now),
            )
        return {
            "id": session_id,
            "title": clean_title,
            "reasoning_level": level,
            "summary": "",
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
        }

    def list_sessions(self) -> list[ChatSessionSummary]:
        with self._db.read() as conn:
            rows = conn.execute(
                """
                SELECT
                    s.id,
                    s.title,
                    s.reasoning_level,
                    s.summary,
                    s.created_at,
                    s.updated_at,
                    COUNT(m.id) AS message_count
                FROM sessions s
                LEFT JOIN messages m ON m.session_id = s.id
                GROUP BY s.id
                ORDER BY s.updated_at DESC, s.created_at DESC
                """
            ).fetchall()
        return [
            {
                "id": str(row["id"]),
                "title": str(row["title"]),
                "reasoning_level": str(row["reasoning_level"]),
                "summary": str(row["summary"] or ""),
                "created_at": float(row["created_at"]),
                "updated_at": float(row["updated_at"]),
                "message_count": int(row["message_count"]),
            }
            for row in rows
        ]

    def get_session(self, session_id: str) -> ChatSessionRecord | None:
        with self._db.read() as conn:
            row = conn.execute(
                """
                SELECT id, title, reasoning_level, summary, created_at, updated_at
                FROM sessions
                WHERE id = ?
                """,
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": str(row["id"]),
            "title": str(row["title"]),
            "reasoning_level": str(row["reasoning_level"]),
            "summary": str(row["summary"] or ""),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def get_summary(self, session_id: str) -> str:
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT summary FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        return str(row["summary"] or "") if row is not None else ""

    def update_summary(self, session_id: str, summary: str) -> None:
        clean_summary = (summary or "").strip()
        now = time.time()
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE sessions SET summary = ?, updated_at = ? WHERE id = ?",
                (clean_summary, now, session_id),
            )

    def update_reasoning_level(self, session_id: str, reasoning_level: str) -> None:
        now = time.time()
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE sessions SET reasoning_level = ?, updated_at = ? WHERE id = ?",
                (reasoning_level, now, session_id),
            )

    def update_title(self, session_id: str, title: str) -> None:
        clean_title = title.strip() or DEFAULT_CHAT_TITLE
        now = time.time()
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (clean_title, now, session_id),
            )

    def delete_session(self, session_id: str) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            return cursor.rowcount > 0

    def load_messages(self, session_id: str) -> list[dict[str, Any]]:
        with self._db.read() as conn:
            rows = conn.execute(
                """
                SELECT payload_json
                FROM messages
                WHERE session_id = ?
                ORDER BY seq ASC, id ASC
                """,
                (session_id,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            if isinstance(payload, dict):
                result.append(payload)
        return result

    def save_messages(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        """Atomically replace stored messages for a session and auto-title from first user turn."""
        now = time.time()
        with self._db.transaction() as conn:
            session_row = conn.execute(
                "SELECT title FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if session_row is None:
                raise KeyError(f"Unknown session: {session_id}")

            conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            if messages:
                rows = [
                    (
                        session_id,
                        seq,
                        str(msg.get("role") or ""),
                        json.dumps(msg, ensure_ascii=False),
                        now,
                    )
                    for seq, msg in enumerate(messages)
                ]
                conn.executemany(
                    """
                    INSERT INTO messages (session_id, seq, role, payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    rows,
                )

            new_title = _derive_auto_title(messages, str(session_row["title"]))
            if not messages:
                conn.execute(
                    "UPDATE sessions SET title = ?, summary = '', updated_at = ? WHERE id = ?",
                    (new_title, now, session_id),
                )
            else:
                conn.execute(
                    "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                    (new_title, now, session_id),
                )

    def get_settings(self) -> dict[str, Any]:
        """Return all persisted key-value runtime settings."""
        with self._db.read() as conn:
            rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
        result: dict[str, Any] = {}
        for row in rows:
            try:
                result[str(row["key"])] = json.loads(row["value_json"])
            except json.JSONDecodeError:
                continue
        return result

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Persist runtime settings atomically and return the full stored dict."""
        now = time.time()
        with self._db.transaction() as conn:
            for key, value in updates.items():
                conn.execute(
                    """
                    INSERT INTO settings (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (str(key), json.dumps(value, ensure_ascii=False), now),
                )
        return self.get_settings()
