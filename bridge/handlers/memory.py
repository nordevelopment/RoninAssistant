"""WebSocket command handlers for inspecting, managing, exporting, and extracting memories."""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket

from core.images import extract_user_message_parts
from core.memory import MemoryRecord, VALID_MEMORY_CATEGORIES

if TYPE_CHECKING:
    from bridge.bridge import AgentBridge

_JSON_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*|\s*```$", re.MULTILINE)


def _format_chat_for_extraction(messages: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for msg in messages[-40:]:
        role = str(msg.get("role") or "")
        raw_content = msg.get("content")
        if role == "user":
            text_part, _ = extract_user_message_parts(raw_content)
            clean = " ".join(text_part.split())
            if clean:
                lines.append(f"User: {clean[:800]}")
        elif role == "assistant" and isinstance(raw_content, str) and raw_content.strip():
            lines.append(f"Assistant: {' '.join(raw_content.split())[:800]}")
    return "\n".join(lines)[:9000]


def _parse_extraction_operations(raw_text: str) -> list[dict[str, Any]]:
    cleaned = _JSON_FENCE_RE.sub("", (raw_text or "").strip()).strip()
    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", cleaned)
        if match:
            try:
                parsed = json.loads(match.group(1))
            except json.JSONDecodeError:
                return []
    if isinstance(parsed, dict) and isinstance(parsed.get("operations"), list):
        return [item for item in parsed["operations"] if isinstance(item, dict)]
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    return []


def _extract_facts_sync(
    bridge: AgentBridge,
    messages: list[dict[str, Any]],
    agent_name: str,
    session_id: str,
) -> dict[str, Any]:
    transcript = _format_chat_for_extraction(messages)
    if not transcript:
        return {"added": 0, "updated": 0, "skipped": 0, "items": []}

    existing = bridge.memory_store.list(
        scopes=["global", f"agent:{agent_name}"],
        status="active",
        limit=50,
    )
    existing_lines = [
        f"- [{item['scope']} | {item['category']} | key={item['key'] or '-'}] {item['content']}"
        for item in existing
    ]
    existing_block = "\n".join(existing_lines) if existing_lines else "(none)"

    client = bridge.agent.require_client() if hasattr(bridge.agent, "require_client") else bridge.agent.client
    response = client.chat.completions.create(
        model=bridge.agent.model,
        messages=[
            {
                "role": "system",
                "content": (
                    "Extract durable long-term facts, user preferences, project context, architectural decisions, "
                    "or reusable procedures from the conversation. Ignore transient chatter, raw logs, and secrets.\n"
                    "Compare against Existing Memories and output ONLY strict JSON:\n"
                    '{"operations": [{"action": "ADD"|"UPDATE"|"SKIP", "content": "...", '
                    '"category": "preference"|"fact"|"project"|"decision"|"procedure", '
                    '"key": "optional.slug.key", "tags": ["tag1"], "scope": "global"|"agent:' + agent_name + '", '
                    '"importance": 3, "pinned": false}]}\n'
                    "Use UPDATE with the existing key when updating a known fact. Return empty operations list if nothing durable."
                ),
            },
            {
                "role": "user",
                "content": f"Existing Memories:\n{existing_block}\n\nConversation:\n{transcript}",
            },
        ],
        temperature=0.1,
        stream=False,
    )
    choices = getattr(response, "choices", None) or []
    raw_content = ""
    if choices:
        msg = getattr(choices[0], "message", None)
        if msg is not None and isinstance(getattr(msg, "content", None), str):
            raw_content = msg.content

    operations = _parse_extraction_operations(raw_content)
    added = 0
    updated = 0
    skipped = 0
    saved_items: list[MemoryRecord] = []

    for op in operations[:12]:
        action = str(op.get("action") or "SKIP").strip().upper()
        if action not in {"ADD", "UPDATE"}:
            skipped += 1
            continue
        content = str(op.get("content") or "").strip()
        if not content:
            skipped += 1
            continue
        category = str(op.get("category") or "fact").strip().lower()
        if category not in VALID_MEMORY_CATEGORIES:
            category = "fact"
        raw_scope = str(op.get("scope") or "global").strip()
        scope = f"agent:{agent_name}" if raw_scope == "agent" else raw_scope
        raw_key = op.get("key")
        key = str(raw_key).strip() if isinstance(raw_key, str) and raw_key.strip() else None
        raw_tags = op.get("tags")
        tags = raw_tags if isinstance(raw_tags, (list, str)) else None
        raw_imp = op.get("importance", 3)
        importance = raw_imp if isinstance(raw_imp, int) and not isinstance(raw_imp, bool) and 1 <= raw_imp <= 5 else 3
        pinned = bool(op.get("pinned", False))

        try:
            saved = bridge.memory_store.save(
                content,
                category=category,
                key=key,
                tags=tags,
                scope=scope,
                pinned=pinned,
                importance=importance,
                source_session_id=session_id,
            )
        except ValueError:
            skipped += 1
            continue

        saved_items.append(saved)
        if action == "UPDATE":
            updated += 1
        else:
            added += 1

    return {"added": added, "updated": updated, "skipped": skipped, "items": saved_items}


async def handle_list_memories(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    raw_scope = data.get("scope")
    scope = str(raw_scope).strip() if isinstance(raw_scope, str) and raw_scope.strip() and raw_scope.strip() != "all" else None
    raw_category = data.get("category")
    category = (
        str(raw_category).strip().lower()
        if isinstance(raw_category, str) and raw_category.strip() and raw_category.strip().lower() != "all"
        else None
    )
    raw_status = data.get("status", "active")
    status: str | None
    if raw_status is None or str(raw_status).strip().lower() == "all":
        status = None
    else:
        status = str(raw_status).strip().lower()
    raw_pinned = data.get("pinned")
    pinned = bool(raw_pinned) if isinstance(raw_pinned, bool) else None
    raw_limit = data.get("limit", 200)
    limit = int(raw_limit) if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) else 200

    try:
        payload = bridge.get_memories_payload(
            scope=scope,
            category=category,
            status=status,
            pinned=pinned,
            limit=limit,
        )
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="memory")
        return
    await ws.send_json(payload)


async def handle_search_memories(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    query = str(data.get("query") or "").strip()
    raw_scope = data.get("scope")
    scope = str(raw_scope).strip() if isinstance(raw_scope, str) and raw_scope.strip() and raw_scope.strip() != "all" else None
    raw_category = data.get("category")
    category = (
        str(raw_category).strip().lower()
        if isinstance(raw_category, str) and raw_category.strip() and raw_category.strip().lower() != "all"
        else None
    )
    raw_limit = data.get("limit", 30)
    limit = int(raw_limit) if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) else 30

    try:
        items = (
            bridge.memory_store.search(query, scope=scope, category=category, limit=limit, touch=False)
            if query
            else bridge.memory_store.list(scope=scope, category=category, status="active", limit=limit)
        )
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="memory")
        return

    await ws.send_json(
        {
            "type": "memories_search_result",
            "query": query,
            "items": items,
        }
    )


async def handle_create_memory(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    content = str(data.get("content") or "")
    category = str(data.get("category") or "fact")
    raw_key = data.get("key")
    key = str(raw_key) if isinstance(raw_key, str) else None
    raw_tags = data.get("tags")
    tags = raw_tags if isinstance(raw_tags, (list, str)) else None
    scope = str(data.get("scope") or "global")
    pinned = bool(data.get("pinned", False))
    raw_imp = data.get("importance", 3)
    try:
        importance = int(raw_imp) if not isinstance(raw_imp, bool) else -1
        record = bridge.memory_store.save(
            content,
            category=category,
            key=key,
            tags=tags,
            scope=scope,
            pinned=pinned,
            importance=importance,
            source_session_id=bridge.get_active_session_id() or None,
        )
    except (TypeError, ValueError) as exc:
        await bridge.send_error(ws, str(exc), stage="memory")
        return

    await bridge.enqueue_broadcast({"type": "memory_saved", "memory": record})
    await bridge.enqueue_broadcast(
        {
            "type": "memory_updated",
            "tool": "create_memory",
            "memory_id": record["id"],
            "scope": record["scope"],
            "category": record["category"],
        }
    )


async def handle_update_memory(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    memory_id = str(data.get("id") or data.get("memory_id") or "").strip()
    if not memory_id:
        await bridge.send_error(ws, "Field 'id' is required", stage="memory")
        return

    kwargs: dict[str, Any] = {}
    if "content" in data and data["content"] is not None:
        kwargs["content"] = str(data["content"])
    if "category" in data and data["category"] is not None:
        kwargs["category"] = str(data["category"])
    if "key" in data:
        kwargs["key"] = str(data["key"]) if isinstance(data["key"], str) else None
    if "tags" in data and data["tags"] is not None:
        kwargs["tags"] = data["tags"] if isinstance(data["tags"], (list, str)) else []
    if "scope" in data and data["scope"] is not None:
        kwargs["scope"] = str(data["scope"])
    if "importance" in data and data["importance"] is not None:
        raw_imp = data["importance"]
        if isinstance(raw_imp, bool):
            await bridge.send_error(ws, "Field 'importance' must be an integer 1..5", stage="memory")
            return
        try:
            kwargs["importance"] = int(raw_imp)
        except (TypeError, ValueError):
            await bridge.send_error(ws, "Field 'importance' must be an integer 1..5", stage="memory")
            return
    if "pinned" in data and data["pinned"] is not None:
        kwargs["pinned"] = bool(data["pinned"])

    try:
        updated = bridge.memory_store.update(memory_id, **kwargs)
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="memory")
        return

    if updated is None:
        await bridge.send_error(ws, f"Unknown memory_id: {memory_id!r}", stage="memory")
        return

    await bridge.enqueue_broadcast({"type": "memory_saved", "memory": updated})
    await bridge.enqueue_broadcast(
        {
            "type": "memory_updated",
            "tool": "update_memory",
            "memory_id": updated["id"],
            "scope": updated["scope"],
            "category": updated["category"],
        }
    )


async def handle_delete_memory(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    memory_id = str(data.get("id") or data.get("memory_id") or "").strip()
    if not memory_id:
        await bridge.send_error(ws, "Field 'id' is required", stage="memory")
        return
    if not bridge.memory_store.archive(memory_id):
        await bridge.send_error(ws, f"Memory not found or already archived: {memory_id!r}", stage="memory")
        return
    await bridge.enqueue_broadcast({"type": "memory_archived", "id": memory_id})
    await bridge.enqueue_broadcast({"type": "memory_updated", "tool": "delete_memory", "memory_id": memory_id})


async def handle_restore_memory(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    memory_id = str(data.get("id") or data.get("memory_id") or "").strip()
    if not memory_id:
        await bridge.send_error(ws, "Field 'id' is required", stage="memory")
        return
    restored = bridge.memory_store.restore(memory_id)
    if restored is None:
        await bridge.send_error(ws, f"Unknown memory_id: {memory_id!r}", stage="memory")
        return
    await bridge.enqueue_broadcast({"type": "memory_restored", "memory": restored})
    await bridge.enqueue_broadcast(
        {
            "type": "memory_updated",
            "tool": "restore_memory",
            "memory_id": restored["id"],
            "scope": restored["scope"],
            "category": restored["category"],
        }
    )


async def handle_export_memories_md(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    raw_scope = data.get("scope")
    scope = str(raw_scope).strip() if isinstance(raw_scope, str) and raw_scope.strip() and raw_scope.strip() != "all" else None
    include_archived = bool(data.get("include_archived", False))
    try:
        markdown = bridge.memory_store.export_markdown(scope=scope, include_archived=include_archived)
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="memory")
        return
    await ws.send_json({"type": "memories_exported", "markdown": markdown})


async def handle_import_memories_md(bridge: AgentBridge, ws: WebSocket, data: dict[str, Any]) -> None:
    raw_md = data.get("markdown")
    if not isinstance(raw_md, str) or not raw_md.strip():
        await bridge.send_error(ws, "Field 'markdown' must be a non-empty string", stage="memory")
        return
    default_scope = str(data.get("default_scope") or "global")
    try:
        result = bridge.memory_store.import_markdown(raw_md, default_scope=default_scope)
    except ValueError as exc:
        await bridge.send_error(ws, str(exc), stage="memory")
        return
    await ws.send_json({"type": "memories_imported", **result})
    if result["imported"] > 0:
        await bridge.enqueue_broadcast({"type": "memory_updated", "tool": "import_memories_md"})


async def handle_extract_memories_from_chat(bridge: AgentBridge, ws: WebSocket, _data: dict[str, Any]) -> None:
    if bridge.is_busy():
        await bridge.send_error(ws, "Cannot extract memories while agent is running", stage="memory")
        return
    messages_snapshot = list(bridge.agent.messages)
    if not messages_snapshot:
        await ws.send_json({"type": "memories_extracted", "added": 0, "updated": 0, "skipped": 0, "items": []})
        return

    agent_name = getattr(bridge.agent, "agent_name", "main")
    session_id = bridge.get_active_session_id()
    try:
        result = await asyncio.to_thread(_extract_facts_sync, bridge, messages_snapshot, agent_name, session_id)
    except Exception as exc:
        await bridge.send_error(ws, f"Memory extraction failed: {exc}", stage="memory")
        return

    await ws.send_json({"type": "memories_extracted", **result})
    if result["added"] > 0 or result["updated"] > 0:
        await bridge.enqueue_broadcast(
            {
                "type": "memory_updated",
                "tool": "extract_memories_from_chat",
                "added": result["added"],
                "updated": result["updated"],
            }
        )


HANDLERS = {
    "list_memories": handle_list_memories,
    "search_memories": handle_search_memories,
    "create_memory": handle_create_memory,
    "update_memory": handle_update_memory,
    "delete_memory": handle_delete_memory,
    "restore_memory": handle_restore_memory,
    "export_memories_md": handle_export_memories_md,
    "import_memories_md": handle_import_memories_md,
    "extract_memories_from_chat": handle_extract_memories_from_chat,
}
