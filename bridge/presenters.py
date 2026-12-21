"""UI projection and presentation helpers for converting core data into WebSocket payloads."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import config
from core.images import extract_user_message_parts
from helpers import describe_tool_call, describe_tool_result


def mask_api_key(raw_key: str | None) -> str:
    """Return a safe masked preview of an API key without exposing the secret."""
    if not config.is_configured_api_key(raw_key):
        return ""
    cleaned = str(raw_key).strip()
    if len(cleaned) <= 4:
        return "••••••"
    if len(cleaned) <= 8:
        return f"••••{cleaned[-2:]}"
    return f"{cleaned[:4]}••••{cleaned[-4:]}"


def mask_api_url(raw_url: str | None) -> str:
    """Strip query parameters/fragments from API URL before displaying it in UI settings."""
    if not raw_url:
        return ""
    parsed = urlparse(str(raw_url))
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return str(raw_url)


def build_display_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project OpenAI conversation messages into UI-friendly user/assistant turns with tool steps."""
    items: list[dict[str, Any]] = []
    current_assistant: dict[str, Any] | None = None
    pending_steps_by_id: dict[str, dict[str, Any]] = {}

    def flush_assistant() -> None:
        nonlocal current_assistant, pending_steps_by_id
        if current_assistant is not None:
            items.append(current_assistant)
            current_assistant = None
            pending_steps_by_id = {}

    for msg in messages:
        role = msg.get("role")
        if role == "user":
            flush_assistant()
            text, images = extract_user_message_parts(msg.get("content"))
            user_item: dict[str, Any] = {"role": "user", "text": text}
            if images:
                user_item["images"] = images
            items.append(user_item)
            continue

        if role == "assistant":
            if current_assistant is None:
                current_assistant = {"role": "assistant", "text": "", "steps": []}
            tool_calls = msg.get("tool_calls") or []
            for tc in tool_calls:
                name, details = describe_tool_call(tc)
                step = {"name": name, "details": details, "summary": ""}
                current_assistant["steps"].append(step)
                tc_id = tc.get("id")
                if isinstance(tc_id, str) and tc_id:
                    pending_steps_by_id[tc_id] = step
            content = msg.get("content")
            if isinstance(content, str) and content:
                current_assistant["text"] = content
            continue

        if role == "tool" and current_assistant is not None:
            tc_id = msg.get("tool_call_id")
            result = msg.get("content") or ""
            step = pending_steps_by_id.get(tc_id) if isinstance(tc_id, str) else None
            if step is not None:
                step["summary"] = describe_tool_result(step["name"], str(result))

    flush_assistant()
    return items
