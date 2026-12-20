"""LLM-facing tools for reading, saving, updating, and archiving long-term agent memories."""

from __future__ import annotations

import json
from typing import Literal

from core.memory import MemoryStore
from tools.registry import registry

MemoryCategoryArg = Literal["preference", "fact", "project", "decision", "procedure"]
MemoryImportanceArg = Literal[1, 2, 3, 4, 5]
MEMORY_MUTATING_TOOLS = frozenset({"memory_save", "memory_update", "memory_forget"})


def _resolve_scope_arg(raw_scope: str | None, agent_name: str | None) -> str:
    clean = (raw_scope or "global").strip()
    if clean.lower() == "agent":
        return f"agent:{(agent_name or 'main').strip() or 'main'}"
    return clean


@registry.tool
def memory_save(
    content: str,
    category: MemoryCategoryArg = "fact",
    key: str | None = None,
    tags: list[str] | None = None,
    scope: str = "global",
    pinned: bool = False,
    importance: MemoryImportanceArg = 3,
    memory_store: MemoryStore | None = None,
    agent_name: str | None = None,
    session_id: str | None = None,
) -> str:
    """Save a durable fact, user preference, project detail, decision, or procedure to long-term memory.
    Reuse the same canonical `key` (e.g. 'user.editor', 'project.stack') when updating an existing fact to avoid duplicates.
    Use scope='global' for user-wide knowledge or scope='agent' / 'agent:<name>' for profile-specific notes.
    Set `importance` on a 1..5 scale (1=low, 3=normal, 5=critical).
    Set pinned=true only for core rules or profile facts that must always stay in the system prompt.
    """
    if memory_store is None:
        return "Tool error: Long-term memory is not enabled for this session"

    resolved_scope = _resolve_scope_arg(scope, agent_name)
    record = memory_store.save(
        content,
        category=category,
        key=key,
        tags=tags,
        scope=resolved_scope,
        pinned=bool(pinned),
        importance=importance,
        source_session_id=session_id,
    )
    return json.dumps(
        {
            "saved": True,
            "id": record["id"],
            "scope": record["scope"],
            "category": record["category"],
            "key": record["key"],
            "pinned": record["pinned"],
            "importance": record["importance"],
            "tags": record["tags"],
        },
        ensure_ascii=False,
    )


@registry.tool
def memory_search(
    query: str,
    scope: str | None = None,
    category: MemoryCategoryArg | None = None,
    limit: int = 8,
    memory_store: MemoryStore | None = None,
    agent_name: str | None = None,
) -> str:
    """Search long-term memory for relevant past facts, preferences, project notes, or decisions.
    By default searches both 'global' and the active agent's scope. Pass scope='all' to search every scope.
    """
    if memory_store is None:
        return "Tool error: Long-term memory is not enabled for this session"

    clean_limit = max(1, min(20, int(limit)))
    scopes: list[str] | None
    if scope is None or not scope.strip():
        scopes = ["global"]
        if agent_name and agent_name.strip():
            scopes.append(f"agent:{agent_name.strip()}")
    elif scope.strip().lower() == "all":
        scopes = None
    else:
        scopes = [_resolve_scope_arg(scope, agent_name)]

    hits = memory_store.search(
        query,
        scopes=scopes,
        category=category,
        limit=clean_limit,
        touch=True,
    )
    payload = [
        {
            "id": hit["id"],
            "scope": hit["scope"],
            "category": hit["category"],
            "key": hit["key"],
            "content": hit["content"],
            "tags": hit["tags"],
            "importance": hit["importance"],
            "pinned": hit["pinned"],
            "score": hit["score"],
        }
        for hit in hits
    ]
    return json.dumps(payload, ensure_ascii=False)


@registry.tool
def memory_update(
    memory_id: str,
    content: str | None = None,
    category: MemoryCategoryArg | None = None,
    tags: list[str] | None = None,
    importance: MemoryImportanceArg | None = None,
    pinned: bool | None = None,
    memory_store: MemoryStore | None = None,
) -> str:
    """Update an existing memory entry by its ID (content, category, tags, importance 1..5, or pinned state)."""
    if memory_store is None:
        return "Tool error: Long-term memory is not enabled for this session"

    if all(v is None for v in (content, category, tags, importance, pinned)):
        raise ValueError("Provide at least one field to update")

    updated = memory_store.update(
        memory_id.strip(),
        content=content,
        category=category,
        tags=tags,
        importance=importance,
        pinned=bool(pinned) if pinned is not None else None,
    )
    if updated is None:
        return f"Tool error: Memory not found: {memory_id}"

    return json.dumps(
        {
            "updated": True,
            "id": updated["id"],
            "scope": updated["scope"],
            "category": updated["category"],
            "key": updated["key"],
            "pinned": updated["pinned"],
            "importance": updated["importance"],
            "tags": updated["tags"],
        },
        ensure_ascii=False,
    )


@registry.tool
def memory_forget(
    memory_id: str,
    memory_store: MemoryStore | None = None,
) -> str:
    """Soft-delete (archive) an outdated or incorrect memory entry by its ID."""
    if memory_store is None:
        return "Tool error: Long-term memory is not enabled for this session"

    archived = memory_store.archive(memory_id.strip())
    if not archived:
        return f"Tool error: Memory not found or already archived: {memory_id}"
    return json.dumps({"archived": True, "id": memory_id.strip()}, ensure_ascii=False)
