from collections.abc import Collection
import inspect
import json
from pathlib import Path
import types
from typing import Any, Callable, Literal, Union, get_args, get_origin, get_type_hints

INTERNAL_TOOL_PARAMS = frozenset({"workspace", "confirmed", "memory_store", "agent_name", "session_id"})

TYPE_MAPPING = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}


def _resolve_json_type(param_type: Any) -> tuple[str, dict[str, Any] | None]:
    """Resolves Python type annotation to JSON schema type and optional extra schema attributes."""
    origin = get_origin(param_type)

    # Handle Union / Optional (e.g. str | None, Optional[int])
    if origin is Union or isinstance(param_type, getattr(types, "UnionType", ())):
        args = [arg for arg in get_args(param_type) if arg is not type(None)]
        if args:
            return _resolve_json_type(args[0])
        return "string", None

    if origin is Literal:
        values = list(get_args(param_type))
        if values and all(isinstance(v, int) and not isinstance(v, bool) for v in values):
            return "integer", {"enum": values}
        return "string", {"enum": values}

    if origin in (list, tuple, set):
        args = get_args(param_type)
        if args:
            item_type, _ = _resolve_json_type(args[0])
            return "array", {"items": {"type": item_type}}
        return "array", None

    if origin in (dict,):
        return "object", None

    json_type = TYPE_MAPPING.get(param_type, "string")
    return json_type, None


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Callable] = {}
        self._schemas: list[dict[str, Any]] = []

    def tool(self, func: Callable) -> Callable:
        """Decorator to register a function as an LLM tool."""
        name = func.__name__
        doc = inspect.getdoc(func) or ""
        signature = inspect.signature(func)
        type_hints = get_type_hints(func)

        properties = {}
        required = []

        for param_name, param in signature.parameters.items():
            # Internal runtime context parameters are injected by the host, never by the LLM.
            if param_name in INTERNAL_TOOL_PARAMS:
                continue

            param_type = type_hints.get(param_name, str)
            json_type, extra = _resolve_json_type(param_type)

            prop = {
                "type": json_type,
                "description": f"Parameter: {param_name}",
            }
            if extra:
                prop.update(extra)

            properties[param_name] = prop

            if param.default is inspect.Parameter.empty:
                required.append(param_name)

        schema = {
            "type": "function",
            "function": {
                "name": name,
                "description": doc.strip(),
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                },
            },
        }

        self._tools[name] = func
        self._schemas.append(schema)
        return func

    def get_schemas(self) -> list[dict[str, Any]]:
        """Return all registered tools as OpenAI tool specifications."""
        return self._schemas

    def get_tools_info(self, dangerous_tools: Collection[str] = ()) -> list[dict[str, Any]]:
        """Return compact tool metadata for UI display (name, first docstring line, confirm flag)."""
        dangerous = set(dangerous_tools)
        items: list[dict[str, Any]] = []
        for schema in self._schemas:
            fn = schema.get("function") or {}
            name = str(fn.get("name") or "")
            desc = str(fn.get("description") or "").strip()
            first_line = desc.splitlines()[0].strip() if desc else ""
            items.append(
                {
                    "name": name,
                    "description": first_line,
                    "requires_confirm": name in dangerous,
                }
            )
        return items

    def execute(
        self,
        tool_call: dict,
        workspace: Path | None = None,
        confirmed: bool = False,
        *,
        memory_store: Any = None,
        agent_name: str | None = None,
        session_id: str | None = None,
    ) -> str:
        """Parse tool call arguments, inject runtime context, and execute."""
        function = tool_call.get("function") or {}
        name = function.get("name")
        func = self._tools.get(name)

        if func is None:
            return f"Tool error: Unknown function: {name}"

        try:
            raw_args = function.get("arguments") or "{}"
            arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            if not isinstance(arguments, dict):
                return "Tool error: Tool arguments must be a JSON object"

            sig = inspect.signature(func)
            kwargs = {k: v for k, v in arguments.items() if k not in INTERNAL_TOOL_PARAMS}
            host_context = {
                "workspace": workspace,
                "confirmed": confirmed,
                "memory_store": memory_store,
                "agent_name": agent_name,
                "session_id": session_id,
            }
            for param_name, value in host_context.items():
                if param_name in sig.parameters:
                    kwargs[param_name] = value

            result = func(**kwargs)
            return str(result)
        except (ValueError, OSError, UnicodeError) as error:
            return f"Tool error: {error}"
        except TypeError as error:
            return f"Tool error: Invalid arguments: {error}"
        except Exception as error:
            return f"Tool error: {error}"


registry = ToolRegistry()
