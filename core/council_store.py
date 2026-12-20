"""SQLite-backed persistence for AI Council personas, sessions, and stage entries."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Any
import uuid

from core.db import SQLiteDatabase
from core.storage import DEFAULT_DB_PATH

VALID_PERSONA_COLORS = frozenset({"blue", "rose", "violet", "emerald", "amber", "cyan"})
VALID_COUNCIL_STAGES = frozenset({"opinion", "debate", "summary"})
VALID_COUNCIL_STATUSES = frozenset({"running", "completed", "cancelled", "error"})
PERSONA_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}$")

DEFAULT_PERSONAS: tuple[dict[str, Any], ...] = (
    {
        "id": "pragmatist",
        "name": "Артём",
        "role": "Прагматик",
        "color": "blue",
        "model": "",
        "prompt": (
            "Ты практичный инженер и предприниматель. Смотришь на задачу через призму ресурсов, "
            "сроков, измеримого результата и быстрой проверки гипотез. Не любишь абстрактную "
            "теорию — предлагаешь конкретные первые шаги с минимальными потерями."
        ),
        "sort_order": 0,
    },
    {
        "id": "skeptic",
        "name": "Вера",
        "role": "Скептик и критик",
        "color": "rose",
        "model": "",
        "prompt": (
            "Ты острый аналитик и адвокат дьявола. Твоя сила — видеть скрытые риски, "
            "слабые допущения, ловушки оптимизма и неочевидные издержки. Говоришь прямо и "
            "конструктивно: указываешь, где план сломается и какую защиту нужно заложить."
        ),
        "sort_order": 1,
    },
    {
        "id": "strategist",
        "name": "Макс",
        "role": "Стратег",
        "color": "violet",
        "model": "",
        "prompt": (
            "Ты системный стратег с горизонтом мышления 1–3 года. Ищешь асимметричные "
            "возможности, рычаги роста, нестандартные альтернативы и долгосрочные последствия "
            "решений. Помогаешь выйти за рамки очевидного выбора «или/или»."
        ),
        "sort_order": 2,
    },
)


def _normalize_color(raw_color: str | None) -> str:
    color = str(raw_color or "blue").strip().lower()
    return color if color in VALID_PERSONA_COLORS else "blue"


class CouncilStore:
    """Thread-safe SQLite store for council advisor personas and past council runs."""

    MIGRATION_NAMESPACE = "council"

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self._db = SQLiteDatabase(self.db_path)
        self._db.apply_migrations(self.MIGRATION_NAMESPACE)
        self._seed_default_personas_if_empty()
        self._recover_interrupted_councils()

    @property
    def _conn(self) -> sqlite3.Connection:
        return self._db.connection

    def _seed_default_personas_if_empty(self) -> None:
        with self._db.transaction() as conn:
            count_row = conn.execute("SELECT COUNT(*) AS cnt FROM council_personas").fetchone()
            if count_row is not None and int(count_row["cnt"]) > 0:
                return
            now = time.time()
            conn.executemany(
                """
                INSERT INTO council_personas
                    (id, name, role, prompt, model, color, is_default, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                """,
                [
                    (
                        item["id"],
                        item["name"],
                        item["role"],
                        item["prompt"],
                        item["model"],
                        item["color"],
                        item["sort_order"],
                        now,
                        now,
                    )
                    for item in DEFAULT_PERSONAS
                ],
            )

    def _recover_interrupted_councils(self) -> None:
        now = time.time()
        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE councils
                SET status = 'cancelled',
                    error = COALESCE(error, 'Совет был прерван при перезапуске приложения'),
                    completed_at = COALESCE(completed_at, ?)
                WHERE status = 'running'
                """,
                (now,),
            )

    def close(self) -> None:
        self._db.close()

    @staticmethod
    def _row_to_persona(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "role": str(row["role"]),
            "prompt": str(row["prompt"]),
            "model": str(row["model"] or ""),
            "color": _normalize_color(row["color"]),
            "is_default": bool(row["is_default"]),
            "sort_order": int(row["sort_order"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def list_personas(self) -> list[dict[str, Any]]:
        with self._db.read() as conn:
            rows = conn.execute(
                """
                SELECT id, name, role, prompt, model, color, is_default, sort_order, created_at, updated_at
                FROM council_personas
                ORDER BY sort_order ASC, created_at ASC, id ASC
                """
            ).fetchall()
        return [self._row_to_persona(row) for row in rows]

    def get_persona(self, persona_id: str) -> dict[str, Any] | None:
        with self._db.read() as conn:
            row = conn.execute(
                """
                SELECT id, name, role, prompt, model, color, is_default, sort_order, created_at, updated_at
                FROM council_personas
                WHERE id = ?
                """,
                (persona_id,),
            ).fetchone()
        return self._row_to_persona(row) if row is not None else None

    def save_persona(
        self,
        *,
        name: str,
        role: str,
        prompt: str,
        model: str = "",
        color: str = "blue",
        persona_id: str | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        clean_role = role.strip()
        clean_prompt = prompt.strip()
        clean_model = model.strip()
        clean_color = _normalize_color(color)

        if not clean_name:
            raise ValueError("Имя персонажа не может быть пустым")
        if len(clean_name) > 40:
            raise ValueError("Имя персонажа не должно превышать 40 символов")
        if not clean_role:
            raise ValueError("Роль персонажа не может быть пустой")
        if len(clean_role) > 60:
            raise ValueError("Роль персонажа не должна превышать 60 символов")
        if not clean_prompt:
            raise ValueError("Описание характера персонажа не может быть пустым")
        if len(clean_model) > 120:
            raise ValueError("Идентификатор модели слишком длинный")

        now = time.time()
        with self._db.transaction() as conn:
            if persona_id:
                clean_id = persona_id.strip()
                if not PERSONA_ID_RE.match(clean_id):
                    raise ValueError(f"Некорректный идентификатор персонажа: {clean_id!r}")
                existing = conn.execute(
                    "SELECT id FROM council_personas WHERE id = ?",
                    (clean_id,),
                ).fetchone()
                if existing is not None:
                    conn.execute(
                        """
                        UPDATE council_personas
                        SET name = ?, role = ?, prompt = ?, model = ?, color = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (clean_name, clean_role, clean_prompt, clean_model, clean_color, now, clean_id),
                    )
                    target_id = clean_id
                else:
                    max_order = conn.execute(
                        "SELECT COALESCE(MAX(sort_order), -1) AS max_ord FROM council_personas"
                    ).fetchone()
                    next_order = int(max_order["max_ord"]) + 1 if max_order is not None else 0
                    conn.execute(
                        """
                        INSERT INTO council_personas
                            (id, name, role, prompt, model, color, is_default, sort_order, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                        """,
                        (clean_id, clean_name, clean_role, clean_prompt, clean_model, clean_color, next_order, now, now),
                    )
                    target_id = clean_id
            else:
                target_id = f"persona_{uuid.uuid4().hex[:8]}"
                max_order = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) AS max_ord FROM council_personas"
                ).fetchone()
                next_order = int(max_order["max_ord"]) + 1 if max_order is not None else 0
                conn.execute(
                    """
                    INSERT INTO council_personas
                        (id, name, role, prompt, model, color, is_default, sort_order, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                    """,
                    (target_id, clean_name, clean_role, clean_prompt, clean_model, clean_color, next_order, now, now),
                )

        saved = self.get_persona(target_id)
        if saved is None:
            raise RuntimeError(f"Failed to load saved persona {target_id!r}")
        return saved

    def delete_persona(self, persona_id: str) -> bool:
        with self._db.transaction() as conn:
            count_row = conn.execute("SELECT COUNT(*) AS cnt FROM council_personas").fetchone()
            total = int(count_row["cnt"]) if count_row is not None else 0
            if total <= 2:
                raise ValueError("В совете должно оставаться минимум 2 персонажа")
            cursor = conn.execute("DELETE FROM council_personas WHERE id = ?", (persona_id,))
            return cursor.rowcount > 0

    @staticmethod
    def _row_to_council_summary(row: sqlite3.Row) -> dict[str, Any]:
        try:
            participants = json.loads(row["participants_json"])
            if not isinstance(participants, list):
                participants = []
        except json.JSONDecodeError:
            participants = []
        try:
            stats = json.loads(row["stats_json"] or "{}")
            if not isinstance(stats, dict):
                stats = {}
        except json.JSONDecodeError:
            stats = {}
        return {
            "id": str(row["id"]),
            "question": str(row["question"]),
            "moderator_id": str(row["moderator_id"]),
            "moderator_name": str(row["moderator_name"]),
            "status": str(row["status"]),
            "current_stage": str(row["current_stage"]),
            "participants": participants,
            "stats": stats,
            "error": row["error"],
            "created_at": float(row["created_at"]),
            "completed_at": float(row["completed_at"]) if row["completed_at"] is not None else None,
        }

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "council_id": str(row["council_id"]),
            "stage": str(row["stage"]),
            "speaker_id": str(row["speaker_id"]),
            "speaker_name": str(row["speaker_name"]),
            "speaker_role": str(row["speaker_role"]),
            "speaker_color": _normalize_color(row["speaker_color"]),
            "model": str(row["model"]),
            "content": str(row["content"]),
            "status": str(row["status"]),
            "error": row["error"],
            "seq": int(row["seq"]),
            "created_at": float(row["created_at"]),
        }

    def create_council(
        self,
        *,
        question: str,
        participants: list[dict[str, Any]],
        moderator_id: str,
        moderator_name: str,
    ) -> dict[str, Any]:
        council_id = uuid.uuid4().hex[:12]
        now = time.time()
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO councils (
                    id, question, moderator_id, moderator_name,
                    status, current_stage, participants_json, stats_json, error, created_at, completed_at
                )
                VALUES (?, ?, ?, ?, 'running', 'opinion', ?, '{}', NULL, ?, NULL)
                """,
                (
                    council_id,
                    question,
                    moderator_id,
                    moderator_name,
                    json.dumps(participants, ensure_ascii=False),
                    now,
                ),
            )
        created = self.get_council(council_id)
        if created is None:
            raise RuntimeError(f"Failed to load created council {council_id!r}")
        return created

    def update_council_stage(self, council_id: str, stage: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE councils SET current_stage = ? WHERE id = ?",
                (stage, council_id),
            )

    def finish_council(
        self,
        council_id: str,
        *,
        status: str,
        current_stage: str,
        stats: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        if status not in VALID_COUNCIL_STATUSES:
            raise ValueError(f"Invalid council status: {status!r}")
        now = time.time()
        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE councils
                SET status = ?,
                    current_stage = ?,
                    stats_json = ?,
                    error = ?,
                    completed_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    current_stage,
                    json.dumps(stats or {}, ensure_ascii=False),
                    error,
                    now,
                    council_id,
                ),
            )
        council = self.get_council(council_id)
        if council is None:
            raise KeyError(f"Unknown council_id: {council_id!r}")
        return council

    def add_entry(
        self,
        *,
        council_id: str,
        stage: str,
        speaker_id: str,
        speaker_name: str,
        speaker_role: str,
        speaker_color: str,
        model: str,
        content: str,
        status: str,
        seq: int,
        error: str | None = None,
    ) -> dict[str, Any]:
        if stage not in VALID_COUNCIL_STAGES:
            raise ValueError(f"Invalid council stage: {stage!r}")
        now = time.time()
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO council_entries (
                    council_id, stage, speaker_id, speaker_name, speaker_role, speaker_color,
                    model, content, status, error, seq, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    council_id,
                    stage,
                    speaker_id,
                    speaker_name,
                    speaker_role,
                    _normalize_color(speaker_color),
                    model,
                    content,
                    status,
                    error,
                    seq,
                    now,
                ),
            )
            entry_id = int(cursor.lastrowid)
            row = conn.execute(
                """
                SELECT id, council_id, stage, speaker_id, speaker_name, speaker_role, speaker_color,
                       model, content, status, error, seq, created_at
                FROM council_entries
                WHERE id = ?
                """,
                (entry_id,),
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed to read inserted council entry")
        return self._row_to_entry(row)

    def list_councils(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._db.read() as conn:
            rows = conn.execute(
                """
                SELECT id, question, moderator_id, moderator_name, status, current_stage,
                       participants_json, stats_json, error, created_at, completed_at
                FROM councils
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [self._row_to_council_summary(row) for row in rows]

    def get_council(self, council_id: str) -> dict[str, Any] | None:
        with self._db.read() as conn:
            row = conn.execute(
                """
                SELECT id, question, moderator_id, moderator_name, status, current_stage,
                       participants_json, stats_json, error, created_at, completed_at
                FROM councils
                WHERE id = ?
                """,
                (council_id,),
            ).fetchone()
            if row is None:
                return None
            entry_rows = conn.execute(
                """
                SELECT id, council_id, stage, speaker_id, speaker_name, speaker_role, speaker_color,
                       model, content, status, error, seq, created_at
                FROM council_entries
                WHERE council_id = ?
                ORDER BY
                    CASE stage WHEN 'opinion' THEN 0 WHEN 'debate' THEN 1 ELSE 2 END ASC,
                    seq ASC,
                    id ASC
                """,
                (council_id,),
            ).fetchall()
        council = self._row_to_council_summary(row)
        council["entries"] = [self._row_to_entry(entry_row) for entry_row in entry_rows]
        return council

    def delete_council(self, council_id: str) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM councils WHERE id = ?", (council_id,))
            return cursor.rowcount > 0
