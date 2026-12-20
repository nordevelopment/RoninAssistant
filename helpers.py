import json
from datetime import datetime
import config


def log_event(stage, detail):
    if not getattr(config, "DEBUG", False):
        return
    timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    print(f"[{timestamp}] [{stage}] {detail}", flush=True)

def format_stats(stats: dict) -> str:
    """Format turn execution stats into a compact, aesthetic line."""
    if not stats or stats.get("elapsed") is None:
        return ""
    elapsed = stats.get("elapsed", 0.0)
    p_tokens = stats.get("prompt_tokens", 0)
    c_tokens = stats.get("completion_tokens", 0)
    t_tokens = stats.get("total_tokens", p_tokens + c_tokens)
    cost = stats.get("cost")
    rounds = stats.get("rounds", 1)

    parts = [f"[dim]⏱[/dim] [bold green]{elapsed:.2f}s[/bold green]"]
    if t_tokens > 0:
        parts.append(
            f"[dim]🪙[/dim] [bold cyan]{t_tokens:,}[/bold cyan] tokens "
            f"([dim]{p_tokens:,} in / {c_tokens:,} out[/dim])"
        )
    if cost is not None:
        parts.append(f"[dim]💰[/dim] [bold yellow]${cost:.6f}[/bold yellow]")
    if rounds > 1:
        parts.append(f"[dim]🔄 {rounds} rounds[/dim]")

    return "  •  ".join(parts)


def describe_tool_call(tool_call):
    function = tool_call.get("function") or {}
    name = function.get("name") or "<unknown>"
    try:
        arguments = json.loads(function.get("arguments") or "{}")
    except (TypeError, json.JSONDecodeError):
        arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}

    if name == "run_command":
        cmd = arguments.get("command")
        return name, f"command={cmd!r}" if isinstance(cmd, str) else "command=<invalid>"

    if name == "memory_save":
        parts = []
        if isinstance(arguments.get("category"), str):
            parts.append(f"category={arguments['category']!r}")
        if isinstance(arguments.get("key"), str) and arguments["key"].strip():
            parts.append(f"key={arguments['key']!r}")
        if isinstance(arguments.get("scope"), str):
            parts.append(f"scope={arguments['scope']!r}")
        if arguments.get("pinned"):
            parts.append("pinned=True")
        return name, ", ".join(parts) or "content=<memory>"

    if name == "memory_search":
        q = arguments.get("query")
        details = f"query={q!r}" if isinstance(q, str) else "query=<invalid>"
        if isinstance(arguments.get("scope"), str):
            details += f", scope={arguments['scope']!r}"
        return name, details

    if name in {"memory_update", "memory_forget"}:
        mid = arguments.get("memory_id")
        return name, f"memory_id={mid!r}" if isinstance(mid, str) else "memory_id=<invalid>"

    path = arguments.get("path")
    details = f"path={path!r}" if isinstance(path, str) else "path=<invalid>"
    if name == "write_file":
        content = arguments.get("content")
        details += f", content={len(content)} chars" if isinstance(content, str) else ", content=<invalid>"
    elif name == "replace_in_file":
        old_text = arguments.get("old_text")
        new_text = arguments.get("new_text")
        old_len = len(old_text) if isinstance(old_text, str) else "<invalid>"
        new_len = len(new_text) if isinstance(new_text, str) else "<invalid>"
        details += f", replace={old_len}->{new_len} chars"
    return name, details


def describe_tool_result(name, result):
    if result.startswith("Tool error:"):
        return result
    if name == "read_file":
        return f"read {len(result)} chars"
    if name == "list_files":
        try:
            return f"found {len(json.loads(result))} entries"
        except (json.JSONDecodeError, TypeError):
            return result
    if name == "memory_search":
        try:
            items = json.loads(result)
            if isinstance(items, list):
                return f"found {len(items)} memories"
        except (json.JSONDecodeError, TypeError):
            return result
    return result

def show_formatted_response(response, detailed=False):
    """Print a compact response summary, or all fields in detailed mode."""
    if not getattr(config, "DEBUG", False) and not detailed:
        return

    data = response.model_dump() if hasattr(response, "model_dump") else response

    if not detailed:
        choices = data.get("choices") or []
        choice = choices[0] if choices else {}
        message = choice.get("message") or {}
        names = [
            call.get("function", {}).get("name", "<unknown>")
            for call in message.get("tool_calls") or []
        ]
        parts = [f"finish={choice.get('finish_reason') or 'unknown'}"]
        if names:
            parts.append(f"tools={', '.join(names)}")

        usage = data.get("usage") or {}
        if usage:
            tokens = f"tokens={usage.get('prompt_tokens', '?')} in / {usage.get('completion_tokens', '?')} out"
            reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
            if reasoning:
                tokens += f" ({reasoning} reasoning)"
            parts.append(tokens)
            if isinstance(usage.get("cost"), (int, float)):
                parts.append(f"cost=${usage['cost']:.8f}")
        print(f"[RESPONSE] {' | '.join(parts)}")

        reasoning_text = message.get("reasoning")
        if not reasoning_text:
            for detail in message.get("reasoning_details") or []:
                if isinstance(detail, dict) and isinstance(detail.get("text"), str):
                    reasoning_text = detail["text"]
                    break
        if isinstance(reasoning_text, str) and reasoning_text.strip():
            print("[REASONING]")
            print(reasoning_text.strip())
        return

    def show(label, value, depth=0):
        pad = "  " * depth
        print(f"\n{pad}{label}:")
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "arguments" and isinstance(item, str):
                    try:
                        arguments = json.loads(item)
                    except json.JSONDecodeError:
                        arguments = None
                    if isinstance(arguments, dict) and isinstance(arguments.get("content"), str):
                        arguments["content"] = f"<{len(arguments['content'])} chars>"
                        item = json.dumps(arguments, ensure_ascii=False)
                show(key, item, depth + 1)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                show(f"[{index}]", item, depth + 1)
        elif isinstance(value, str):
            print("\n".join(f"{pad}  {line}" for line in value.splitlines()) or f"{pad}  ")
        else:
            print(f"{pad}  {value}")

    for index, choice in enumerate(data.get("choices") or []):
        for key, value in choice.items():
            if key == "message" and isinstance(value, dict):
                value = {**(value.get("provider_specific_fields") or {}), **value}
                value.pop("provider_specific_fields", None)
            show(f"choices[{index}].{key}", value)

    usage = data.get("usage") or {}
    for key, value in usage.items():
        if key == "cost" and isinstance(value, (int, float)):
            value = f"${value:.10f}"
        show(f"usage.{key}", value)
    if not usage:
        show("usage", "<not returned>")
