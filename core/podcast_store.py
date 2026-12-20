"""SQLite-backed persistence for generated AI podcasts, dialogue turns, and sources."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import shutil
import sqlite3
import time
from typing import Any
import uuid

import config
from core.db import SQLiteDatabase
from core.storage import DEFAULT_DB_PATH

log = logging.getLogger("pyaiagent.podcast_store")

VALID_PODCAST_STATUSES = frozenset({"running", "completed", "cancelled", "error"})
VALID_PODCAST_STYLES = frozenset({"simple", "deep", "debate"})
VALID_DURATION_PRESETS = frozenset({"5m", "10m", "20m"})
VALID_LANGUAGES = frozenset({"auto", "ru", "en"})
PODCAST_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")


def _safe_json_loads(raw: Any, fallback: Any) -> Any:
    if not isinstance(raw, str) or not raw.strip():
        return fallback
    try:
        parsed = json.loads(raw)
        return parsed if type(parsed) is type(fallback) else fallback
    except json.JSONDecodeError:
        return fallback


def is_valid_podcast_id(podcast_id: str) -> bool:
    return isinstance(podcast_id, str) and bool(PODCAST_ID_RE.match(podcast_id))


class PodcastStore:
    """Thread-safe SQLite store for podcast episodes, synchronized turns, and sources."""

    MIGRATION_NAMESPACE = "podcasts"

    def __init__(
        self,
        db_path: Path | None = None,
        podcasts_dir: Path | None = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self.podcasts_dir = Path(podcasts_dir) if podcasts_dir is not None else config.PODCASTS_DIR
        self.podcasts_dir.mkdir(parents=True, exist_ok=True)
        self._db = SQLiteDatabase(self.db_path)
        self._db.apply_migrations(self.MIGRATION_NAMESPACE)
        self._recover_interrupted_podcasts()

    @property
    def _conn(self) -> sqlite3.Connection:
        return self._db.connection

    def episode_dir(self, podcast_id: str) -> Path:
        if not is_valid_podcast_id(podcast_id):
            raise ValueError(f"Invalid podcast_id: {podcast_id!r}")
        return (self.podcasts_dir / podcast_id).resolve()

    def _recover_interrupted_podcasts(self) -> None:
        now = time.time()
        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE podcasts
                SET status = 'cancelled',
                    stage = 'cancelled',
                    error = COALESCE(error, 'Генерация подкаста была прервана при перезапуске приложения'),
                    updated_at = ?
                WHERE status = 'running'
                """,
                (now,),
            )

    def _row_to_summary(self, row: sqlite3.Row) -> dict[str, Any]:
        host_a = _safe_json_loads(row["host_a_json"], {})
        host_b = _safe_json_loads(row["host_b_json"], {})
        omitted_notes = _safe_json_loads(row["omitted_notes_json"], [])
        audio_path = str(row["audio_path"] or "")
        has_audio = bool(audio_path and Path(audio_path).is_file())
        return {
            "id": str(row["id"]),
            "title": str(row["title"]),
            "topic": str(row["topic"]),
            "source_summary": str(row["source_summary"] or ""),
            "duration_preset": str(row["duration_preset"]),
            "style": str(row["style"]),
            "language": str(row["language"]),
            "host_a": host_a,
            "host_b": host_b,
            "status": str(row["status"]),
            "stage": str(row["stage"]),
            "stage_detail": str(row["stage_detail"] or ""),
            "error": row["error"],
            "audio_path": audio_path,
            "has_audio": has_audio,
            "audio_url": f"/api/podcasts/{row['id']}/audio" if has_audio else "",
            "download_url": f"/api/podcasts/{row['id']}/download" if has_audio else "",
            "duration_s": float(row["duration_s"] or 0.0),
            "corrections_count": int(row["corrections_count"] or 0),
            "omitted_notes": omitted_notes,
            "last_position_s": float(row["last_position_s"] or 0.0),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def create_podcast(
        self,
        *,
        title: str,
        topic: str,
        duration_preset: str,
        style: str,
        language: str,
        host_a: dict[str, Any],
        host_b: dict[str, Any],
        source_summary: str = "",
        podcast_id: str | None = None,
    ) -> dict[str, Any]:
        pid = podcast_id or uuid.uuid4().hex[:12]
        if not is_valid_podcast_id(pid):
            raise ValueError(f"Invalid podcast_id: {pid!r}")
        norm_duration = duration_preset if duration_preset in VALID_DURATION_PRESETS else "10m"
        norm_style = style if style in VALID_PODCAST_STYLES else "simple"
        norm_lang = language if language in VALID_LANGUAGES else "auto"
        now = time.time()

        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO podcasts (
                    id, title, topic, source_summary, duration_preset, style, language,
                    host_a_json, host_b_json, status, stage, stage_detail, error,
                    audio_path, duration_s, corrections_count, omitted_notes_json,
                    last_position_s, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', 'ingesting', '', NULL, '', 0.0, 0, '[]', 0.0, ?, ?)
                """,
                (
                    pid,
                    (title or topic or "Новый подкаст").strip()[:160],
                    topic.strip(),
                    source_summary.strip(),
                    norm_duration,
                    norm_style,
                    norm_lang,
                    json.dumps(host_a, ensure_ascii=False),
                    json.dumps(host_b, ensure_ascii=False),
                    now,
                    now,
                ),
            )

        self.episode_dir(pid).mkdir(parents=True, exist_ok=True)
        created = self.get_podcast(pid)
        assert created is not None
        return created

    def update_podcast(
        self,
        podcast_id: str,
        *,
        title: str | None = None,
        source_summary: str | None = None,
        status: str | None = None,
        stage: str | None = None,
        stage_detail: str | None = None,
        error: str | None = ...,  # type: ignore[assignment]
        audio_path: str | None = None,
        duration_s: float | None = None,
        corrections_count: int | None = None,
        omitted_notes: list[str] | None = None,
    ) -> dict[str, Any] | None:
        if not is_valid_podcast_id(podcast_id):
            return None
        fields: list[str] = []
        values: list[Any] = []

        if title is not None:
            fields.append("title = ?")
            values.append(title.strip()[:200])
        if source_summary is not None:
            fields.append("source_summary = ?")
            values.append(source_summary.strip()[:500])
        if status is not None:
            if status not in VALID_PODCAST_STATUSES:
                raise ValueError(f"Invalid podcast status: {status!r}")
            fields.append("status = ?")
            values.append(status)
        if stage is not None:
            fields.append("stage = ?")
            values.append(stage)
        if stage_detail is not None:
            fields.append("stage_detail = ?")
            values.append(stage_detail[:300])
        if error is not ...:
            fields.append("error = ?")
            values.append(error)
        if audio_path is not None:
            fields.append("audio_path = ?")
            values.append(audio_path)
        if duration_s is not None:
            fields.append("duration_s = ?")
            values.append(max(0.0, float(duration_s)))
        if corrections_count is not None:
            fields.append("corrections_count = ?")
            values.append(max(0, int(corrections_count)))
        if omitted_notes is not None:
            fields.append("omitted_notes_json = ?")
            values.append(json.dumps([str(n).strip() for n in omitted_notes if str(n).strip()], ensure_ascii=False))

        if not fields:
            return self.get_podcast(podcast_id)

        fields.append("updated_at = ?")
        values.append(time.time())
        values.append(podcast_id)

        with self._db.transaction() as conn:
            conn.execute(f"UPDATE podcasts SET {', '.join(fields)} WHERE id = ?", values)

        return self.get_podcast(podcast_id)

    def replace_turns(self, podcast_id: str, turns: list[dict[str, Any]]) -> None:
        if not is_valid_podcast_id(podcast_id):
            raise ValueError(f"Invalid podcast_id: {podcast_id!r}")
        now = time.time()
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM podcast_turns WHERE podcast_id = ?", (podcast_id,))
            conn.executemany(
                """
                INSERT INTO podcast_turns (
                    podcast_id, turn_index, speaker, speaker_name, text, say_text, start_s, end_s
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        podcast_id,
                        idx,
                        str(turn.get("speaker") or "a"),
                        str(turn.get("speaker_name") or ""),
                        str(turn.get("text") or ""),
                        str(turn.get("say") or turn.get("say_text") or turn.get("text") or ""),
                        float(turn.get("start_s") or 0.0),
                        float(turn.get("end_s") or 0.0),
                    )
                    for idx, turn in enumerate(turns)
                ],
            )
            conn.execute("UPDATE podcasts SET updated_at = ? WHERE id = ?", (now, podcast_id))

    def save_sources(self, podcast_id: str, sources: list[dict[str, Any]]) -> None:
        if not is_valid_podcast_id(podcast_id):
            raise ValueError(f"Invalid podcast_id: {podcast_id!r}")
        now = time.time()
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM podcast_sources WHERE podcast_id = ?", (podcast_id,))
            conn.executemany(
                """
                INSERT INTO podcast_sources (id, podcast_id, kind, label, ref, char_count, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(src.get("id") or uuid.uuid4().hex[:12]),
                        podcast_id,
                        str(src.get("kind") or "text"),
                        str(src.get("label") or "")[:200],
                        str(src.get("ref") or "")[:500],
                        max(0, int(src.get("char_count") or 0)),
                        now,
                    )
                    for src in sources
                ],
            )

    def update_progress(self, podcast_id: str, position_s: float) -> bool:
        if not is_valid_podcast_id(podcast_id):
            return False
        pos = max(0.0, float(position_s))
        with self._db.transaction() as conn:
            cur = conn.execute(
                "UPDATE podcasts SET last_position_s = ?, updated_at = ? WHERE id = ?",
                (pos, time.time(), podcast_id),
            )
            return cur.rowcount > 0

    def list_podcasts(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(500, int(limit)))
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT * FROM podcasts ORDER BY created_at DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [self._row_to_summary(row) for row in rows]

    def get_podcast(self, podcast_id: str) -> dict[str, Any] | None:
        if not is_valid_podcast_id(podcast_id):
            return None
        with self._db.read() as conn:
            row = conn.execute("SELECT * FROM podcasts WHERE id = ?", (podcast_id,)).fetchone()
            if row is None:
                return None
            turn_rows = conn.execute(
                """
                SELECT turn_index, speaker, speaker_name, text, say_text, start_s, end_s
                FROM podcast_turns
                WHERE podcast_id = ?
                ORDER BY turn_index ASC
                """,
                (podcast_id,),
            ).fetchall()
            source_rows = conn.execute(
                """
                SELECT id, kind, label, ref, char_count, created_at
                FROM podcast_sources
                WHERE podcast_id = ?
                ORDER BY created_at ASC
                """,
                (podcast_id,),
            ).fetchall()

        summary = self._row_to_summary(row)
        summary["turns"] = [
            {
                "index": int(tr["turn_index"]),
                "speaker": str(tr["speaker"]),
                "speaker_name": str(tr["speaker_name"]),
                "text": str(tr["text"]),
                "say": str(tr["say_text"]),
                "start_s": float(tr["start_s"]),
                "end_s": float(tr["end_s"]),
            }
            for tr in turn_rows
        ]
        summary["sources"] = [
            {
                "id": str(sr["id"]),
                "kind": str(sr["kind"]),
                "label": str(sr["label"]),
                "ref": str(sr["ref"]),
                "char_count": int(sr["char_count"]),
            }
            for sr in source_rows
        ]
        return summary

    def delete_podcast(self, podcast_id: str) -> bool:
        if not is_valid_podcast_id(podcast_id):
            return False
        with self._db.transaction() as conn:
            cur = conn.execute("DELETE FROM podcasts WHERE id = ?", (podcast_id,))
            deleted = cur.rowcount > 0
        if deleted:
            ep_dir = self.episode_dir(podcast_id)
            if ep_dir.is_dir():
                try:
                    shutil.rmtree(ep_dir)
                except OSError:
                    log.warning("Could not remove podcast folder %s", ep_dir, exc_info=True)
        return deleted

    def close(self) -> None:
        self._db.close()
