import json
import logging
import threading
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import urlparse
import uuid

from openai import OpenAI

import config
from core.images import build_user_message_content, extract_user_message_parts
from core.memory import MemoryStore
from core.profiles import AgentProfileStore
from helpers import describe_tool_call, describe_tool_result
import tools
from tools import MEMORY_MUTATING_TOOLS, TOOLS, call_function

log = logging.getLogger("pyaiagent.core")

EventCallback = Callable[[dict[str, Any]], None]
ConfirmCallback = Callable[[dict[str, Any]], bool]
DANGEROUS_TOOLS = frozenset({"run_command", "replace_in_file"})


class AgentCancelledError(Exception):
    """Raised when an active agent turn is cancelled."""


def normalize_api_key(raw_key: str | None) -> str:
    """Validate and normalize an LLM API key."""
    if not isinstance(raw_key, str):
        raise ValueError("API key must be a non-empty string")
    cleaned = raw_key.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("API key must not be empty or contain whitespace")
    if not config.is_configured_api_key(cleaned):
        raise ValueError("Please enter a real API key instead of a placeholder value")
    return cleaned


def normalize_api_url(raw_url: str | None) -> str:
    """Validate and normalize an OpenAI-compatible HTTP(S) base URL."""
    if not isinstance(raw_url, str):
        raise ValueError("API endpoint must be a valid http:// or https:// URL")
    cleaned = raw_url.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("API endpoint must be a valid http:// or https:// URL")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("API endpoint must be a valid http:// or https:// URL")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("API endpoint has an invalid port") from exc
    return cleaned


def _parse_tool_arguments(tool_call: dict[str, Any]) -> dict[str, Any]:
    function = tool_call.get("function") or {}
    raw_args = function.get("arguments") or "{}"
    try:
        parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _to_plain(obj: Any) -> Any:
    """Convert Pydantic models or SimpleNamespace mocks into plain Python containers."""
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True)
    if isinstance(obj, SimpleNamespace):
        return {k: _to_plain(v) for k, v in vars(obj).items() if v is not None}
    if isinstance(obj, list):
        return [_to_plain(item) for item in obj]
    return obj


def _merge_reasoning_details(
    merged_by_index: dict[int, dict[str, Any]],
    unindexed: list[dict[str, Any]],
    details: Any,
) -> None:
    """Merge streamed reasoning_details fragments by their index when available."""
    if not isinstance(details, list):
        return
    for raw_item in details:
        item = _to_plain(raw_item)
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        if not isinstance(idx, int):
            unindexed.append(dict(item))
            continue
        existing = merged_by_index.get(idx)
        if existing is None:
            merged_by_index[idx] = dict(item)
            continue
        for key, value in item.items():
            if value is None:
                continue
            if key in {"text", "summary", "data"} and isinstance(value, str):
                existing[key] = f"{existing.get(key, '')}{value}"
            else:
                existing[key] = value


class MainAgent:
    """Transport-agnostic agent loop with streaming, thread locking, and cancellation."""

    def __init__(
        self,
        workspace: Path | None = None,
        agent_name: str = "main",
        on_event: EventCallback | None = None,
        confirm_callback: ConfirmCallback | None = None,
        memory_store: MemoryStore | None = None,
        session_id: str | None = None,
        api_key: str | None = None,
        api_url: str | None = None,
        allow_missing_config: bool = False,
    ) -> None:
        if api_key is not None:
            effective_api_key = normalize_api_key(api_key) if api_key.strip() else ""
        else:
            effective_api_key = (
                str(config.API_KEY).strip()
                if config.is_configured_api_key(config.API_KEY)
                else ""
            )

        if api_url is not None:
            effective_api_url = normalize_api_url(api_url) if api_url.strip() else ""
        else:
            effective_api_url = str(config.API_URL or "").strip()

        effective_model = str(config.AI_MODEL or "").strip()

        if not allow_missing_config:
            missing = config.get_missing_config(
                api_key=effective_api_key,
                api_url=effective_api_url,
                ai_model=effective_model,
            )
            if missing:
                raise ValueError(f"Missing required .env variables: {', '.join(missing)}")

        self.workspace: Path = workspace if workspace is not None else tools.WORKSPACE
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.agent_name: str = agent_name
        self.on_event: EventCallback | None = on_event
        self.confirm_callback: ConfirmCallback | None = confirm_callback
        self.memory_store: MemoryStore | None = memory_store
        self.session_id: str | None = session_id
        self.session_summary: str = ""
        self.messages: list[dict[str, Any]] = []
        self.last_stats: dict[str, Any] = {}
        self.api_key: str = effective_api_key
        self.api_url: str = effective_api_url
        self.client: Any = (
            OpenAI(api_key=self.api_key, base_url=self.api_url)
            if (config.is_configured_api_key(self.api_key) and self.api_url)
            else None
        )
        self.model: str = effective_model
        self.reasoning_level: str = config.REASONING_LEVEL
        self.temperature: float = config.TEMPERATURE
        self.max_tool_rounds: int = config.MAX_TOOL_ROUNDS
        self.max_history_turns: int = config.MAX_HISTORY_TURNS

        self._lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._active_stream: Any = None

    def get_missing_config(self) -> list[str]:
        """Return required LLM configuration keys that are not yet set on this agent."""
        return config.get_missing_config(
            api_key=self.api_key,
            api_url=self.api_url,
            ai_model=self.model,
        )

    def is_configured(self) -> bool:
        """Return True when API key, endpoint URL, and model are all configured."""
        return len(self.get_missing_config()) == 0

    def require_client(self) -> Any:
        """Return the active OpenAI client or raise a clear configuration error."""
        with self._lock:
            client = self.client
            missing = self.get_missing_config()
        if client is None or missing:
            missing_str = ", ".join(missing) if missing else "client"
            raise RuntimeError(
                f"LLM API is not configured (missing: {missing_str}). "
                "Open Settings to enter your API key, endpoint, and model."
            )
        return client

    def update_api_config(
        self,
        *,
        api_key: str | None = None,
        api_url: str | None = None,
        close_previous: bool = True,
    ) -> None:
        """Atomically update API key and/or base URL and rebuild the OpenAI client safely."""
        next_key = normalize_api_key(api_key) if api_key is not None else None
        next_url = normalize_api_url(api_url) if api_url is not None else None

        old_client: Any = None
        with self._lock:
            target_key = self.api_key if next_key is None else next_key
            target_url = self.api_url if next_url is None else next_url
            if (
                target_key == self.api_key
                and target_url == self.api_url
                and self.client is not None
            ):
                return

            new_client: Any = (
                OpenAI(api_key=target_key, base_url=target_url)
                if (config.is_configured_api_key(target_key) and target_url)
                else None
            )
            old_client = self.client
            self.client = new_client
            self.api_key = target_key
            self.api_url = target_url

        if close_previous and old_client is not None and callable(getattr(old_client, "close", None)):
            try:
                old_client.close()
            except Exception:
                log.debug("Ignoring error while closing previous OpenAI client", exc_info=True)

    def set_api_key(self, api_key: str, *, close_previous: bool = True) -> str:
        """Update the API key and rebuild the OpenAI client safely."""
        cleaned = normalize_api_key(api_key)
        self.update_api_config(api_key=cleaned, close_previous=close_previous)
        return cleaned

    def set_api_url(self, api_url: str, *, close_previous: bool = True) -> str:
        """Update the API base URL and rebuild the OpenAI client safely."""
        cleaned = normalize_api_url(api_url)
        self.update_api_config(api_url=cleaned, close_previous=close_previous)
        return cleaned

    def _emit(self, event_type: str, **payload: Any) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event({"type": event_type, **payload})
        except Exception:
            log.exception("on_event callback failed for event %s", event_type)

    def cancel(self) -> None:
        """Request cancellation of the active turn and close any open response stream."""
        self._cancel_event.set()
        with self._state_lock:
            stream = self._active_stream
        if stream is not None and hasattr(stream, "close"):
            try:
                stream.close()
            except Exception:
                log.debug("Ignoring error while closing cancelled stream", exc_info=True)

    def clear_history(self) -> None:
        """Reset conversation history safely under the agent lock."""
        with self._lock:
            self.messages = []
            self.session_summary = ""
            self.last_stats = {}

    def _check_cancelled(self) -> None:
        if self._cancel_event.is_set():
            raise AgentCancelledError("Request cancelled by user")

    def _set_active_stream(self, stream: Any | None) -> bool:
        """Register or clear the active stream; returns False if already cancelled."""
        with self._state_lock:
            if stream is not None and self._cancel_event.is_set():
                return False
            self._active_stream = stream
            return True

    def get_system_prompt(self) -> str:
        base_prompt = AgentProfileStore().read_prompt(self.agent_name)
        if self.memory_store is None:
            return base_prompt
        pinned_block = self.memory_store.get_pinned_block(
            agent_name=self.agent_name,
            max_chars=config.MEMORY_PINNED_MAX_CHARS,
        )
        if not pinned_block:
            return base_prompt
        return f"{base_prompt}\n\n{pinned_block}"

    def chat(
        self,
        user_text: str,
        detailed: bool = False,
        images: list[str] | None = None,
    ) -> str:
        with self._lock:
            self._cancel_event.clear()
            previous_messages = list(self.messages)
            content = build_user_message_content(user_text, images)
            self.messages = [*previous_messages, {"role": "user", "content": content}]
            try:
                answer = self.run_agent_loop(detailed=detailed, _defer_idle_status=True)
            except Exception:
                self.messages = previous_messages
                self._emit("status", state="idle")
                raise
            self.messages = self.trim_messages_history()
            self._emit("status", state="idle")
            return answer

    @staticmethod
    def _format_evicted_transcript(evicted: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for msg in evicted:
            role = str(msg.get("role") or "")
            raw_content = msg.get("content")
            if role == "user":
                text_part, image_parts = extract_user_message_parts(raw_content)
                text = " ".join(text_part.split())
                if image_parts and not text:
                    text = f"[{len(image_parts)} image(s)]"
                elif image_parts:
                    text = f"{text} [+{len(image_parts)} image(s)]"
                if text:
                    lines.append(f"User: {text[:600]}")
            elif role == "assistant":
                if isinstance(raw_content, str) and raw_content.strip():
                    lines.append(f"Assistant: {' '.join(raw_content.split())[:600]}")
            elif role == "tool":
                if isinstance(raw_content, str) and raw_content.strip():
                    lines.append(f"Tool: {' '.join(raw_content.split())[:240]}")
        return "\n".join(lines)[:6000]

    def _compact_evicted_messages(self, evicted: list[dict[str, Any]]) -> None:
        """Fold evicted conversation turns into rolling session_summary; degrade safely on error."""
        transcript = self._format_evicted_transcript(evicted)
        if not transcript:
            return
        existing = self.session_summary.strip()
        user_payload = (
            f"Previous summary:\n{existing}\n\nNew turns to fold into the summary:\n{transcript}"
            if existing
            else f"Conversation turns to summarize:\n{transcript}"
        )
        try:
            response = self.require_client().chat.completions.create(
                model=self.model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Summarize the conversation history into concise factual bullet points "
                            "(goals, decisions, file paths, open items). Keep under 1500 characters. "
                            "Preserve the language of the conversation. Output only the summary."
                        ),
                    },
                    {"role": "user", "content": user_payload},
                ],
                temperature=0.1,
                stream=False,
            )
            choices = getattr(response, "choices", None) or []
            if not choices:
                return
            msg = getattr(choices[0], "message", None)
            content = getattr(msg, "content", None) if msg is not None else None
            if isinstance(content, str) and content.strip():
                self.session_summary = content.strip()[:2500]
        except Exception:
            log.warning("Rolling session compaction failed; continuing without summary update", exc_info=True)

    def trim_messages_history(self, *, compact: bool = True) -> list[dict[str, Any]]:
        """Keep complete user turns, compacting evicted turns into session_summary when enabled."""
        user_positions = [index for index, message in enumerate(self.messages) if message["role"] == "user"]
        max_turns = max(1, int(self.max_history_turns))
        if len(user_positions) <= max_turns:
            return self.messages
        cutoff = user_positions[-max_turns]
        evicted = self.messages[:cutoff]
        kept = self.messages[cutoff:]
        if compact and evicted:
            self._compact_evicted_messages(evicted)
        return kept

    def chat_completion(self, system_prompt: str | None = None, stream: bool = True) -> Any:
        prompt = (
            system_prompt.strip()
            if isinstance(system_prompt, str) and system_prompt.strip()
            else self.get_system_prompt()
        )
        request_messages: list[dict[str, Any]] = [{"role": "system", "content": prompt}]
        if self.session_summary.strip():
            request_messages.append(
                {
                    "role": "system",
                    "content": f"### Earlier Conversation Summary\n{self.session_summary.strip()}",
                }
            )
        request_messages.extend(self.messages)

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": request_messages,
            "temperature": self.temperature,
            "tools": TOOLS,
            "stream": stream,
        }
        if stream:
            kwargs["stream_options"] = {"include_usage": True}
        if self.reasoning_level:
            level = str(self.reasoning_level).lower()
            if level in {"off", "none"}:
                kwargs["extra_body"] = {"reasoning": {"effort": "none"}}
            elif level not in {"auto", "default"}:
                kwargs["extra_body"] = {"reasoning": {"effort": level}}

        return self.require_client().chat.completions.create(**kwargs)

    @staticmethod
    def _build_stats(
        loop_started: float,
        prompt_tokens: int,
        completion_tokens: int,
        total_cost: float,
        has_cost: bool,
        rounds: int,
    ) -> dict[str, Any]:
        return {
            "elapsed": perf_counter() - loop_started,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "cost": total_cost if has_cost else None,
            "rounds": rounds,
        }

    def _consume_stream(self, stream: Any, round_number: int) -> tuple[dict[str, Any], dict[str, Any]]:
        if not self._set_active_stream(stream):
            if hasattr(stream, "close"):
                stream.close()
            raise AgentCancelledError("Request cancelled by user")

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        reasoning_by_index: dict[int, dict[str, Any]] = {}
        reasoning_unindexed: list[dict[str, Any]] = []
        tool_calls_by_index: dict[int, dict[str, Any]] = {}
        round_usage: dict[str, Any] = {}
        saw_choice = False

        try:
            for chunk in stream:
                self._check_cancelled()
                data = _to_plain(chunk)
                if not isinstance(data, dict):
                    continue

                chunk_usage = data.get("usage")
                if not chunk_usage and hasattr(chunk, "usage") and chunk.usage:
                    chunk_usage = _to_plain(chunk.usage)
                if isinstance(chunk_usage, dict) and chunk_usage:
                    round_usage = chunk_usage

                choices = data.get("choices") or []
                if not choices:
                    continue
                saw_choice = True

                delta = choices[0].get("delta") or {}
                if not isinstance(delta, dict):
                    continue

                content_piece = delta.get("content")
                if isinstance(content_piece, str) and content_piece:
                    content_parts.append(content_piece)
                    self._emit("token", text=content_piece, round=round_number)

                reasoning_piece = delta.get("reasoning")
                if isinstance(reasoning_piece, str) and reasoning_piece:
                    reasoning_parts.append(reasoning_piece)

                if delta.get("reasoning_details"):
                    _merge_reasoning_details(
                        reasoning_by_index,
                        reasoning_unindexed,
                        delta["reasoning_details"],
                    )

                for raw_tc in delta.get("tool_calls") or []:
                    tc = _to_plain(raw_tc)
                    if not isinstance(tc, dict):
                        continue
                    idx = tc.get("index")
                    if not isinstance(idx, int):
                        idx = len(tool_calls_by_index)
                    entry = tool_calls_by_index.setdefault(
                        idx,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if tc.get("id"):
                        entry["id"] = tc["id"]
                    if tc.get("type"):
                        entry["type"] = tc["type"]
                    fn = tc.get("function") or {}
                    if isinstance(fn, dict):
                        if fn.get("name"):
                            entry["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            entry["function"]["arguments"] += fn["arguments"]
        finally:
            self._set_active_stream(None)
            if hasattr(stream, "close"):
                try:
                    stream.close()
                except Exception:
                    log.debug("Ignoring error while closing stream", exc_info=True)

        self._check_cancelled()
        if not saw_choice:
            raise RuntimeError("The model returned no choices")

        content_text = "".join(content_parts)
        tool_calls = [tool_calls_by_index[idx] for idx in sorted(tool_calls_by_index)]
        message: dict[str, Any] = {
            "role": "assistant",
            "content": content_text if content_text else None,
            **({"tool_calls": tool_calls} if tool_calls else {}),
        }
        reasoning_details = [reasoning_by_index[idx] for idx in sorted(reasoning_by_index)] + reasoning_unindexed
        if reasoning_details:
            message["reasoning_details"] = reasoning_details
        elif reasoning_parts:
            message["reasoning"] = "".join(reasoning_parts)

        return message, round_usage

    def _consume_response(self, response: Any, round_number: int) -> tuple[dict[str, Any], dict[str, Any]]:
        """Consume either a streaming iterator or a single completion response."""
        if hasattr(response, "choices") and not hasattr(response, "__iter__"):
            if not response.choices:
                raise RuntimeError("The model returned no choices")
            data = response.model_dump() if hasattr(response, "model_dump") else {}
            usage = data.get("usage") or {}
            if hasattr(response, "usage") and response.usage:
                usage = response.usage.model_dump() if hasattr(response.usage, "model_dump") else usage
            raw_message = response.choices[0].message
            message = raw_message.model_dump(exclude_none=True) if hasattr(raw_message, "model_dump") else _to_plain(raw_message)
            content = message.get("content")
            if isinstance(content, str) and content:
                self._emit("token", text=content, round=round_number)
            return message, usage if isinstance(usage, dict) else {}

        return self._consume_stream(response, round_number)

    def run_agent_loop(self, detailed: bool = False, _defer_idle_status: bool = False) -> str:
        with self._lock:
            system_prompt = self.get_system_prompt()
            if detailed:
                self._emit("system_prompt", content=system_prompt)

            loop_started = perf_counter()
            total_prompt_tokens = 0
            total_completion_tokens = 0
            total_cost = 0.0
            has_cost = False
            current_round = 0

            max_rounds = max(1, int(self.max_tool_rounds))
            try:
                for round_number in range(1, max_rounds + 1):
                    current_round = round_number
                    self._check_cancelled()
                    log.debug("request #%d sent (%d messages)", round_number, len(self.messages) + 1)
                    self._emit("status", state="thinking", round=round_number)
                    started = perf_counter()
                    try:
                        response = self.chat_completion(system_prompt)
                        message, usage = self._consume_response(response, round_number)
                    except AgentCancelledError:
                        raise
                    except Exception as exc:
                        if self._cancel_event.is_set():
                            raise AgentCancelledError("Request cancelled by user") from exc
                        elapsed = perf_counter() - started
                        log.warning("request #%d failed after %.2fs: %s", round_number, elapsed, exc)
                        self._emit("error", stage="model", round=round_number, error=str(exc))
                        if not _defer_idle_status:
                            self._emit("status", state="idle")
                        raise

                    elapsed = perf_counter() - started
                    log.debug("response #%d received in %.2fs", round_number, elapsed)

                    if isinstance(usage, dict):
                        total_prompt_tokens += usage.get("prompt_tokens", 0) or 0
                        total_completion_tokens += usage.get("completion_tokens", 0) or 0
                        cost = usage.get("cost")
                        if isinstance(cost, (int, float)):
                            total_cost += cost
                            has_cost = True

                    tool_calls = message.get("tool_calls") or []
                    assistant_message: dict[str, Any] = {
                        "role": "assistant",
                        "content": message.get("content"),
                        **({"tool_calls": tool_calls} if tool_calls else {}),
                    }
                    if message.get("reasoning_details"):
                        assistant_message["reasoning_details"] = message["reasoning_details"]
                    elif message.get("reasoning"):
                        assistant_message["reasoning"] = message["reasoning"]
                    self.messages.append(assistant_message)

                    if not tool_calls:
                        self.last_stats = self._build_stats(
                            loop_started,
                            total_prompt_tokens,
                            total_completion_tokens,
                            total_cost,
                            has_cost,
                            round_number,
                        )
                        answer = message.get("content") or "[No text response returned]"
                        self._emit("stats", **self.last_stats)
                        self._emit("answer", text=answer)
                        if not _defer_idle_status:
                            self._emit("status", state="idle")
                        return answer

                    for tool_call in tool_calls:
                        self._check_cancelled()
                        name, details = describe_tool_call(tool_call)
                        log.debug("tool call %s(%s)", name, details)
                        self._emit("tool_call", name=name, details=details, round=round_number)
                        tool_started = perf_counter()

                        if name in DANGEROUS_TOOLS and self.confirm_callback is not None:
                            confirm_id = uuid.uuid4().hex[:12]
                            confirm_payload = {
                                "confirm_id": confirm_id,
                                "tool": name,
                                "details": details,
                                "arguments": _parse_tool_arguments(tool_call),
                                "round": round_number,
                            }
                            self._emit("status", state="waiting_confirm", round=round_number)
                            self._emit("confirm_request", **confirm_payload)
                            allowed = bool(self.confirm_callback(confirm_payload))
                            self._check_cancelled()
                            self._emit("status", state="thinking", round=round_number)
                            if not allowed:
                                result = "Execution rejected by user."
                            else:
                                result = call_function(
                                    tool_call,
                                    workspace=self.workspace,
                                    confirmed=True,
                                    memory_store=self.memory_store,
                                    agent_name=self.agent_name,
                                    session_id=self.session_id,
                                )
                        else:
                            result = call_function(
                                tool_call,
                                workspace=self.workspace,
                                memory_store=self.memory_store,
                                agent_name=self.agent_name,
                                session_id=self.session_id,
                            )

                        if name in MEMORY_MUTATING_TOOLS and not result.startswith("Tool error:"):
                            meta: dict[str, Any] = {}
                            try:
                                parsed_meta = json.loads(result)
                                if isinstance(parsed_meta, dict):
                                    meta = parsed_meta
                            except json.JSONDecodeError:
                                pass
                            self._emit(
                                "memory_updated",
                                tool=name,
                                memory_id=meta.get("id"),
                                scope=meta.get("scope"),
                                category=meta.get("category"),
                                round=round_number,
                            )

                        tool_elapsed = perf_counter() - tool_started
                        summary = describe_tool_result(name, result)
                        log.debug("tool result %s -> %s (%.3fs)", name, summary, tool_elapsed)
                        self._emit(
                            "tool_result",
                            name=name,
                            summary=summary,
                            elapsed=tool_elapsed,
                            round=round_number,
                        )
                        self.messages.append({
                            "role": "tool",
                            "tool_call_id": tool_call["id"],
                            "content": result,
                        })
                        self._check_cancelled()

                self.last_stats = self._build_stats(
                    loop_started,
                    total_prompt_tokens,
                    total_completion_tokens,
                    total_cost,
                    has_cost,
                    max_rounds,
                )
                warning_msg = (
                    f"[Execution stopped: reached limit of {max_rounds} tool rounds. "
                    f"All intermediate actions have been preserved.]"
                )
                log.warning(warning_msg)
                self._emit("stats", **self.last_stats)
                self._emit("answer", text=warning_msg)
                if not _defer_idle_status:
                    self._emit("status", state="idle")
                return warning_msg
            except AgentCancelledError:
                elapsed = perf_counter() - loop_started
                log.info("agent loop cancelled in round %d after %.2fs", current_round, elapsed)
                self._emit("cancelled", round=current_round)
                if not _defer_idle_status:
                    self._emit("status", state="idle")
                raise
            finally:
                self._set_active_stream(None)
                self._cancel_event.clear()
