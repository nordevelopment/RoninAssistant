"""Local SQLite-backed long-term agent memory with FTS5 (unicode61 + trigram) retrieval."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Literal, Protocol, TypedDict, cast
import uuid

import config
from core.db import SQLiteDatabase
from core.profiles import is_valid_agent_name

VALID_MEMORY_CATEGORIES = frozenset({"preference", "fact", "project", "decision", "procedure"})
VALID_MEMORY_STATUSES = frozenset({"active", "superseded", "archived"})
MEMORY_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")
_QUERY_TOKEN_RE = re.compile(r"[\w.-]+", re.UNICODE)
_CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)
_MD_META_TOKEN_RE = re.compile(r"^\[([^\]]+)\]\s*")

MAX_CONTENT_CHARS = 4000
MAX_TAGS = 16
MAX_TAG_CHARS = 40

_UNSET = object()

MemoryCategory = Literal["preference", "fact", "project", "decision", "procedure"]
MemoryStatus = Literal["active", "superseded", "archived"]


class MemoryRecord(TypedDict):
    id: str
    scope: str
    category: str
    key: str | None
    content: str
    tags: list[str]
    importance: int
    pinned: bool
    source_session_id: str | None
    status: str
    created_at: float
    updated_at: float
    last_accessed_at: float | None
    access_count: int


class MemorySearchHit(MemoryRecord):
    score: float
    match_source: str


class ImportMarkdownResult(TypedDict):
    imported: int
    skipped: int
    ids: list[str]


def normalize_scope(scope: str | None) -> str:
    """Validate and normalize a memory scope ('global' or 'agent:<name>')."""
    if scope is None:
        return "global"
    clean = scope.strip()
    if not clean or clean.lower() == "global":
        return "global"
    if clean.startswith("agent:"):
        agent_name = clean[len("agent:") :].strip()
        if is_valid_agent_name(agent_name):
            return f"agent:{agent_name}"
        raise ValueError(f"Invalid agent name in scope: {scope!r}")
    raise ValueError(f"Invalid memory scope {scope!r}; expected 'global' or 'agent:<name>'")


def normalize_category(category: str | None) -> str:
    """Validate and normalize a memory category."""
    clean = (category or "fact").strip().lower()
    if clean not in VALID_MEMORY_CATEGORIES:
        allowed = ", ".join(sorted(VALID_MEMORY_CATEGORIES))
        raise ValueError(f"Invalid memory category {category!r}; allowed: {allowed}")
    return clean


def normalize_status(status: str) -> str:
    clean = status.strip().lower()
    if clean not in VALID_MEMORY_STATUSES:
        allowed = ", ".join(sorted(VALID_MEMORY_STATUSES))
        raise ValueError(f"Invalid memory status {status!r}; allowed: {allowed}")
    return clean


def normalize_key(key: str | None) -> str | None:
    """Validate and normalize an optional canonical upsert key."""
    if key is None:
        return None
    clean = key.strip().lower()
    if not clean:
        return None
    if not MEMORY_KEY_RE.match(clean):
        raise ValueError(
            f"Invalid memory key {key!r}; expected 1-80 lowercase letters, digits, '.', '_' or '-'"
        )
    return clean


def normalize_content(content: str) -> str:
    clean = " ".join(content.strip().splitlines()).strip()
    if not clean:
        raise ValueError("Memory content must be non-empty")
    if len(clean) > MAX_CONTENT_CHARS:
        raise ValueError(f"Memory content exceeds {MAX_CONTENT_CHARS} characters")
    return clean


def normalize_importance(importance: int) -> int:
    if isinstance(importance, bool) or not isinstance(importance, int):
        raise ValueError(f"Memory importance must be an integer 1..5, got {importance!r}")
    if not (1 <= importance <= 5):
        raise ValueError(f"Memory importance must be between 1 and 5, got {importance}")
    return importance


def normalize_tags(tags: Iterable[str] | str | None) -> list[str]:
    """Normalize tags into a deduplicated list of lowercase strings."""
    if tags is None:
        return []
    raw_items: Iterable[str] = tags.split(",") if isinstance(tags, str) else tags
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        clean = str(item).strip().lower()
        if not clean:
            continue
        if len(clean) > MAX_TAG_CHARS:
            clean = clean[:MAX_TAG_CHARS].strip()
        if clean and clean not in seen:
            seen.add(clean)
            normalized.append(clean)
            if len(normalized) >= MAX_TAGS:
                break
    return normalized


def _escape_fts_term(term: str) -> str:
    escaped = term.replace('"', '""')
    return f'"{escaped}"'


def _extract_query_tokens(query: str) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()
    for match in _QUERY_TOKEN_RE.findall(query or ""):
        token = match.strip(".-_").lower()
        if not token or token in seen:
            continue
        seen.add(token)
        tokens.append(token)
    return tokens


def _build_fts_query(tokens: Sequence[str]) -> str:
    if not tokens:
        return ""
    return " OR ".join(f"{_escape_fts_term(tok)}*" for tok in tokens)


def _build_trigram_query(tokens: Sequence[str]) -> str:
    """Build FTS5 trigram query with light Russian stem prefixes to survive inflections."""
    terms: list[str] = []
    seen: set[str] = set()

    def _add(term: str) -> None:
        if len(term) >= 3 and term not in seen:
            seen.add(term)
            terms.append(term)

    for token in tokens:
        _add(token)
        if _CYRILLIC_RE.search(token) and len(token) >= 5:
            # Russian inflections usually alter the last 1-2 characters (e.g. "проекта" -> "проект"/"проек").
            _add(token[:-1])
            if len(token) >= 6:
                _add(token[:-2])

    if not terms:
        return ""
    return " OR ".join(_escape_fts_term(term) for term in terms)


def _bm25_to_unit_score(raw_bm25: float) -> float:
    """Convert SQLite FTS5 bm25() (more negative = better) into a bounded (0, 1) score."""
    magnitude = abs(float(raw_bm25))
    return magnitude / (1.0 + magnitude)


class MemoryRetriever(Protocol):
    """Pluggable memory search interface (FTS5 now, hybrid local vectors later)."""

    def search(
        self,
        query: str,
        *,
        scopes: Sequence[str] | None = None,
        category: str | None = None,
        limit: int | None = None,
        touch: bool = True,
    ) -> list[MemorySearchHit]:
        ...


class FtsMemoryRetriever:
    """Zero-dependency retriever combining SQLite FTS5 unicode61 BM25, trigram fallback, and decay."""

    def __init__(self, store: MemoryStore) -> None:
        self._store = store

    def search(
        self,
        query: str,
        *,
        scopes: Sequence[str] | None = None,
        category: str | None = None,
        limit: int | None = None,
        touch: bool = True,
    ) -> list[MemorySearchHit]:
        tokens = _extract_query_tokens(query)
        if not tokens:
            return []

        effective_limit = max(1, int(limit if limit is not None else config.MEMORY_SEARCH_LIMIT))
        candidate_limit = max(effective_limit * 4, 24)
        normalized_scopes = [normalize_scope(s) for s in scopes] if scopes is not None else None
        normalized_category = normalize_category(category) if category is not None else None

        filter_clauses = ["m.status = 'active'"]
        filter_params: list[Any] = []
        if normalized_scopes is not None:
            if not normalized_scopes:
                return []
            placeholders = ", ".join("?" for _ in normalized_scopes)
            filter_clauses.append(f"m.scope IN ({placeholders})")
            filter_params.extend(normalized_scopes)
        if normalized_category is not None:
            filter_clauses.append("m.category = ?")
            filter_params.append(normalized_category)

        where_sql = " AND ".join(filter_clauses)
        fts_query = _build_fts_query(tokens)
        trigram_query = _build_trigram_query(tokens)

        fts_scores: dict[str, tuple[sqlite3.Row, float]] = {}
        trigram_scores: dict[str, tuple[sqlite3.Row, float]] = {}

        with self._store._db.read() as conn:
            if fts_query:
                rows = conn.execute(
                    f"""
                    SELECT m.*, bm25(memories_fts, 1.5, 1.0, 1.2) AS rank_score
                    FROM memories_fts
                    JOIN memories m ON m.rowid = memories_fts.rowid
                    WHERE memories_fts MATCH ? AND {where_sql}
                    ORDER BY rank_score ASC
                    LIMIT ?
                    """,
                    [fts_query, *filter_params, candidate_limit],
                ).fetchall()
                for row in rows:
                    fts_scores[str(row["id"])] = (row, _bm25_to_unit_score(row["rank_score"]))

            if trigram_query:
                rows = conn.execute(
                    f"""
                    SELECT m.*, bm25(memories_fts_trigram, 1.5, 1.0, 1.2) AS rank_score
                    FROM memories_fts_trigram
                    JOIN memories m ON m.rowid = memories_fts_trigram.rowid
                    WHERE memories_fts_trigram MATCH ? AND {where_sql}
                    ORDER BY rank_score ASC
                    LIMIT ?
                    """,
                    [trigram_query, *filter_params, candidate_limit],
                ).fetchall()
                for row in rows:
                    trigram_scores[str(row["id"])] = (row, _bm25_to_unit_score(row["rank_score"]) * 0.8)

        now = time.time()
        all_ids = set(fts_scores) | set(trigram_scores)
        ranked: list[MemorySearchHit] = []

        for memory_id in all_ids:
            in_fts = memory_id in fts_scores
            in_tri = memory_id in trigram_scores
            row = fts_scores[memory_id][0] if in_fts else trigram_scores[memory_id][0]
            fts_val = fts_scores[memory_id][1] if in_fts else 0.0
            tri_val = trigram_scores[memory_id][1] if in_tri else 0.0

            if in_fts and in_tri:
                text_score = max(fts_val, tri_val) + 0.1
                source = "fts+trigram"
            elif in_fts:
                text_score = fts_val
                source = "fts"
            else:
                text_score = tri_val
                source = "trigram"

            record = self._store._row_to_record(row)
            importance_boost = ((record["importance"] - 1) / 4.0) * 0.25 + (0.05 if record["pinned"] else 0.0)
            age_days = max(0.0, (now - record["updated_at"]) / 86400.0)
            recency_boost = 0.15 / (1.0 + age_days / 30.0)
            final_score = round(text_score + importance_boost + recency_boost, 4)

            hit: MemorySearchHit = {
                **record,
                "score": final_score,
                "match_source": source,
            }
            ranked.append(hit)

        ranked.sort(key=lambda item: (-item["score"], -item["updated_at"], item["id"]))
        top_hits = ranked[:effective_limit]

        if touch and top_hits:
            self._store.touch_memories([item["id"] for item in top_hits])
            touched_at = time.time()
            for item in top_hits:
                item["access_count"] += 1
                item["last_accessed_at"] = touched_at

        return top_hits


class MemoryStore:
    """Thread-safe local SQLite repository for long-term agent memories."""

    MIGRATION_NAMESPACE = "memory"

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        retriever: MemoryRetriever | None = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else config.MEMORY_DB_PATH
        self._db = SQLiteDatabase(self.db_path)
        self._db.apply_migrations(self.MIGRATION_NAMESPACE)
        self.retriever: MemoryRetriever = retriever if retriever is not None else FtsMemoryRetriever(self)

    @property
    def _conn(self) -> sqlite3.Connection:
        return self._db.connection

    def close(self) -> None:
        self._db.close()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> MemoryRecord:
        try:
            raw_tags = json.loads(row["tags_json"] or "[]")
            tags = [str(item) for item in raw_tags] if isinstance(raw_tags, list) else []
        except json.JSONDecodeError:
            tags = []
        return {
            "id": str(row["id"]),
            "scope": str(row["scope"]),
            "category": str(row["category"]),
            "key": str(row["key"]) if row["key"] is not None else None,
            "content": str(row["content"]),
            "tags": tags,
            "importance": int(row["importance"]),
            "pinned": bool(row["pinned"]),
            "source_session_id": str(row["source_session_id"]) if row["source_session_id"] is not None else None,
            "status": str(row["status"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
            "last_accessed_at": float(row["last_accessed_at"]) if row["last_accessed_at"] is not None else None,
            "access_count": int(row["access_count"]),
        }

    def save(
        self,
        content: str,
        *,
        category: str = "fact",
        key: str | None = None,
        tags: Iterable[str] | str | None = None,
        scope: str = "global",
        pinned: bool = False,
        importance: int = 3,
        source_session_id: str | None = None,
    ) -> MemoryRecord:
        """Create a memory; if an active memory with the same (scope, key) exists, supersede it."""
        clean_content = normalize_content(content)
        clean_category = normalize_category(category)
        clean_key = normalize_key(key)
        clean_tags = normalize_tags(tags)
        clean_scope = normalize_scope(scope)
        clean_importance = normalize_importance(importance)
        clean_session = source_session_id.strip() if isinstance(source_session_id, str) and source_session_id.strip() else None

        now = time.time()
        memory_id = uuid.uuid4().hex[:12]
        tags_json = json.dumps(clean_tags, ensure_ascii=False)
        tags_text = " ".join(clean_tags)

        with self._db.transaction() as conn:
            if clean_key is not None:
                conn.execute(
                    """
                    UPDATE memories
                    SET status = 'superseded', updated_at = ?
                    WHERE scope = ? AND key = ? AND status = 'active'
                    """,
                    (now, clean_scope, clean_key),
                )
            conn.execute(
                """
                INSERT INTO memories (
                    id, scope, category, key, content, tags_json, tags_text,
                    importance, pinned, source_session_id, status,
                    created_at, updated_at, last_accessed_at, access_count
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, NULL, 0)
                """,
                (
                    memory_id,
                    clean_scope,
                    clean_category,
                    clean_key,
                    clean_content,
                    tags_json,
                    tags_text,
                    clean_importance,
                    1 if pinned else 0,
                    clean_session,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        if row is None:
            raise RuntimeError(f"Failed to read created memory {memory_id!r}")
        return self._row_to_record(row)

    def get(self, memory_id: str) -> MemoryRecord | None:
        with self._db.read() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return self._row_to_record(row) if row is not None else None

    def update(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        category: str | None = None,
        key: Any = _UNSET,
        tags: Iterable[str] | str | None = None,
        scope: str | None = None,
        importance: int | None = None,
        pinned: bool | None = None,
    ) -> MemoryRecord | None:
        """Update fields of an existing memory record atomically."""
        now = time.time()
        with self._db.transaction() as conn:
            existing_row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
            if existing_row is None:
                return None
            current = self._row_to_record(existing_row)

            new_content = normalize_content(content) if content is not None else current["content"]
            new_category = normalize_category(category) if category is not None else current["category"]
            new_key = current["key"] if key is _UNSET else normalize_key(cast(str | None, key))
            new_tags = normalize_tags(tags) if tags is not None else current["tags"]
            new_scope = normalize_scope(scope) if scope is not None else current["scope"]
            new_importance = normalize_importance(importance) if importance is not None else current["importance"]
            new_pinned = bool(pinned) if pinned is not None else current["pinned"]

            if current["status"] == "active" and new_key is not None:
                conn.execute(
                    """
                    UPDATE memories
                    SET status = 'superseded', updated_at = ?
                    WHERE scope = ? AND key = ? AND status = 'active' AND id != ?
                    """,
                    (now, new_scope, new_key, memory_id),
                )

            conn.execute(
                """
                UPDATE memories
                SET scope = ?,
                    category = ?,
                    key = ?,
                    content = ?,
                    tags_json = ?,
                    tags_text = ?,
                    importance = ?,
                    pinned = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    new_scope,
                    new_category,
                    new_key,
                    new_content,
                    json.dumps(new_tags, ensure_ascii=False),
                    " ".join(new_tags),
                    new_importance,
                    1 if new_pinned else 0,
                    now,
                    memory_id,
                ),
            )
            updated_row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return self._row_to_record(updated_row) if updated_row is not None else None

    def archive(self, memory_id: str) -> bool:
        """Soft-delete a memory record by marking its status as 'archived'."""
        now = time.time()
        with self._db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE memories
                SET status = 'archived', updated_at = ?
                WHERE id = ? AND status != 'archived'
                """,
                (now, memory_id),
            )
            return cursor.rowcount > 0

    def restore(self, memory_id: str) -> MemoryRecord | None:
        """Restore an archived or superseded memory back to active status."""
        now = time.time()
        with self._db.transaction() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
            if row is None:
                return None
            record = self._row_to_record(row)
            if record["status"] != "active":
                if record["key"] is not None:
                    conn.execute(
                        """
                        UPDATE memories
                        SET status = 'superseded', updated_at = ?
                        WHERE scope = ? AND key = ? AND status = 'active' AND id != ?
                        """,
                        (now, record["scope"], record["key"], memory_id),
                    )
                conn.execute(
                    "UPDATE memories SET status = 'active', updated_at = ? WHERE id = ?",
                    (now, memory_id),
                )
            restored_row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return self._row_to_record(restored_row) if restored_row is not None else None

    def list(
        self,
        *,
        scope: str | None = None,
        scopes: Sequence[str] | None = None,
        category: str | None = None,
        status: str | None = "active",
        pinned: bool | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[MemoryRecord]:
        """List memories with optional filtering by scope, category, status, and pinned flag."""
        clauses: list[str] = []
        params: list[Any] = []

        effective_scopes: list[str] | None = None
        if scopes is not None:
            effective_scopes = [normalize_scope(s) for s in scopes]
        elif scope is not None:
            effective_scopes = [normalize_scope(scope)]

        if effective_scopes is not None:
            if not effective_scopes:
                return []
            placeholders = ", ".join("?" for _ in effective_scopes)
            clauses.append(f"scope IN ({placeholders})")
            params.extend(effective_scopes)

        if category is not None:
            clauses.append("category = ?")
            params.append(normalize_category(category))

        if status is not None:
            clauses.append("status = ?")
            params.append(normalize_status(status))

        if pinned is not None:
            clauses.append("pinned = ?")
            params.append(1 if pinned else 0)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, int(limit))
        safe_offset = max(0, int(offset))

        with self._db.read() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM memories
                {where_sql}
                ORDER BY pinned DESC, importance DESC, updated_at DESC, id ASC
                LIMIT ? OFFSET ?
                """,
                [*params, safe_limit, safe_offset],
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def search(
        self,
        query: str,
        *,
        scope: str | None = None,
        scopes: Sequence[str] | None = None,
        category: str | None = None,
        limit: int | None = None,
        touch: bool = True,
    ) -> list[MemorySearchHit]:
        """Search active memories via the configured retriever."""
        effective_scopes: Sequence[str] | None = scopes
        if effective_scopes is None and scope is not None:
            effective_scopes = [scope]
        return self.retriever.search(
            query,
            scopes=effective_scopes,
            category=category,
            limit=limit,
            touch=touch,
        )

    def touch_memories(self, memory_ids: Sequence[str]) -> None:
        """Increment access counters and update last_accessed_at for retrieved memories."""
        clean_ids = [mid for mid in memory_ids if mid]
        if not clean_ids:
            return
        now = time.time()
        with self._db.transaction() as conn:
            conn.executemany(
                """
                UPDATE memories
                SET access_count = access_count + 1,
                    last_accessed_at = ?
                WHERE id = ?
                """,
                [(now, mid) for mid in clean_ids],
            )

    def get_pinned_block(
        self,
        agent_name: str | None = None,
        max_chars: int | None = None,
    ) -> str:
        """Format active pinned memories for stable system-prompt injection within max_chars."""
        budget = max(80, int(max_chars if max_chars is not None else config.MEMORY_PINNED_MAX_CHARS))
        target_scopes = ["global"]
        if agent_name is not None and agent_name.strip():
            target_scopes.append(normalize_scope(f"agent:{agent_name.strip()}"))

        placeholders = ", ".join("?" for _ in target_scopes)
        with self._db.read() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM memories
                WHERE status = 'active' AND pinned = 1 AND scope IN ({placeholders})
                ORDER BY
                    CASE WHEN scope = 'global' THEN 0 ELSE 1 END ASC,
                    importance DESC,
                    updated_at DESC,
                    id ASC
                """,
                target_scopes,
            ).fetchall()

        if not rows:
            return ""

        header = "### Core Memory"
        lines: list[str] = [header]
        current_len = len(header)

        for row in rows:
            record = self._row_to_record(row)
            meta_parts = [record["category"]]
            if record["scope"] != "global":
                meta_parts.append(record["scope"])
            if record["key"]:
                meta_parts.append(record["key"])
            prefix = f"- [{' | '.join(meta_parts)}] "
            candidate = prefix + record["content"]
            projected = current_len + 1 + len(candidate)
            if projected > budget:
                remaining = budget - current_len - 1
                if len(lines) == 1 and remaining > len(prefix) + 8:
                    truncated = candidate[: remaining - 3].rstrip() + "..."
                    lines.append(truncated)
                break
            lines.append(candidate)
            current_len = projected

        if len(lines) == 1:
            return ""
        return "\n".join(lines)

    def export_markdown(
        self,
        scope: str | None = None,
        *,
        include_archived: bool = False,
    ) -> str:
        """Export memories into a readable, round-trip-safe Markdown document."""
        effective_scope = normalize_scope(scope) if scope is not None else None
        active_items = self.list(scope=effective_scope, status="active", limit=10_000)
        items = list(active_items)
        if include_archived:
            items.extend(self.list(scope=effective_scope, status="archived", limit=10_000))

        grouped: dict[str, dict[str, list[MemoryRecord]]] = {}
        for item in items:
            grouped.setdefault(item["scope"], {}).setdefault(item["category"], []).append(item)

        lines = ["# RoninAgent Memory Export"]
        if not grouped:
            lines.append("")
            lines.append("_No memories stored._")
            return "\n".join(lines) + "\n"

        ordered_scopes = sorted(grouped, key=lambda s: (0 if s == "global" else 1, s))
        for grp_scope in ordered_scopes:
            lines.append("")
            lines.append(f"## {grp_scope}")
            categories = grouped[grp_scope]
            for grp_cat in sorted(categories):
                lines.append("")
                lines.append(f"### {grp_cat}")
                for item in categories[grp_cat]:
                    tokens: list[str] = []
                    if item["pinned"]:
                        tokens.append("[pinned]")
                    if item["status"] == "archived":
                        tokens.append("[archived]")
                    tokens.append(f"[imp:{item['importance']}]")
                    if item["key"]:
                        tokens.append(f"[key:{item['key']}]")
                    if item["tags"]:
                        tokens.append(f"[tags:{','.join(item['tags'])}]")
                    meta = " ".join(tokens)
                    lines.append(f"- {meta} {item['content']}")

        return "\n".join(lines) + "\n"

    def import_markdown(
        self,
        markdown_text: str,
        *,
        default_scope: str = "global",
    ) -> ImportMarkdownResult:
        """Parse exported or hand-written Markdown memory notes and save them."""
        fallback_scope = normalize_scope(default_scope)
        current_scope = fallback_scope
        current_category = "fact"
        imported_ids: list[str] = []
        skipped = 0

        for raw_line in (markdown_text or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("## "):
                heading = line[3:].strip()
                try:
                    current_scope = normalize_scope(heading)
                except ValueError:
                    current_scope = fallback_scope
                continue
            if line.startswith("### "):
                heading = line[4:].strip().lower()
                current_category = heading if heading in VALID_MEMORY_CATEGORIES else "fact"
                continue
            if not (line.startswith("- ") or line.startswith("* ")):
                continue

            body = line[2:].strip()
            pinned = False
            archived = False
            importance = 3
            key: str | None = None
            tags: list[str] = []

            while True:
                match = _MD_META_TOKEN_RE.match(body)
                if match is None:
                    break
                token = match.group(1).strip()
                lower = token.lower()
                if lower == "pinned":
                    pinned = True
                elif lower == "archived":
                    archived = True
                elif lower.startswith("imp:"):
                    try:
                        parsed_imp = int(token.split(":", 1)[1].strip())
                        if 1 <= parsed_imp <= 5:
                            importance = parsed_imp
                    except ValueError:
                        pass
                elif lower.startswith("key:"):
                    raw_key = token.split(":", 1)[1].strip()
                    try:
                        key = normalize_key(raw_key)
                    except ValueError:
                        key = None
                elif lower.startswith("tags:"):
                    tags = normalize_tags(token.split(":", 1)[1])
                else:
                    # Unrecognized bracketed prefix belongs to the note text itself.
                    break
                body = body[match.end() :].strip()

            if not body:
                skipped += 1
                continue

            try:
                saved = self.save(
                    body,
                    category=current_category,
                    key=key,
                    tags=tags,
                    scope=current_scope,
                    pinned=pinned,
                    importance=importance,
                )
                if archived:
                    self.archive(saved["id"])
                imported_ids.append(saved["id"])
            except ValueError:
                skipped += 1

        return {
            "imported": len(imported_ids),
            "skipped": skipped,
            "ids": imported_ids,
        }
