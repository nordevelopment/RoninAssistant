import json
import os
import uuid
from pathlib import Path

from tools.registry import registry


def _file_path(path: str, workspace: Path) -> Path:
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path must be a non-empty string")
    relative_path = Path(path)
    if relative_path.is_absolute():
        raise ValueError("Use a path relative to workspace directory.")
    resolved = (workspace / relative_path).resolve()
    if not resolved.is_relative_to(workspace.resolve()):
        raise ValueError("Path must stay inside workspace directory.")
    return resolved


@registry.tool
def list_files(path: str, workspace: Path) -> str:
    """List names in a directory inside workspace directory. Use a relative path, or '.' for the root."""
    target = _file_path(path, workspace)
    return json.dumps(sorted(item.name for item in target.iterdir()), ensure_ascii=False)


@registry.tool
def create_directory(path: str, workspace: Path) -> str:
    """Creates a directory inside workspace directory."""
    target = _file_path(path, workspace)
    target.mkdir(parents=True, exist_ok=True)
    return f"Created {target.relative_to(workspace).as_posix()}"


@registry.tool
def read_file(path: str, workspace: Path, start_line: int = 1, max_lines: int = 250) -> str:
    """Read a UTF-8 text file inside workspace directory with optional pagination.

    start_line: 1-based index of the first line to read (default: 1).
    max_lines: maximum number of lines to return (default: 250).
    """
    target = _file_path(path, workspace)
    if not target.is_file():
        raise ValueError(f"Path '{path}' is not a file")

    content = target.read_text(encoding="utf-8", errors="replace")
    all_lines = content.splitlines(keepends=True)
    total_lines = len(all_lines)

    if total_lines == 0:
        return ""

    if start_line < 1:
        start_line = 1

    start_idx = start_line - 1
    end_idx = min(start_idx + max_lines, total_lines)
    selected_lines = all_lines[start_idx:end_idx]

    result = "".join(selected_lines)
    # Safety limit: truncate if output exceeds 20 000 characters
    if len(result) > 20000:
        result = result[:20000] + "\n... [Output truncated at 20000 characters. Use pagination]"

    return result


@registry.tool
def write_file(path: str, content: str, workspace: Path) -> str:
    """Create a new UTF-8 text file inside workspace directory. Fails if file already exists."""
    target = _file_path(path, workspace)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as output:
        output.write(content)
    return f"Created {target.relative_to(workspace).as_posix()}"


@registry.tool
def replace_in_file(path: str, old_text: str, new_text: str, workspace: Path) -> str:
    """Replace an exact unique block of text inside an existing UTF-8 file."""
    target = _file_path(path, workspace)
    if not target.is_file():
        raise ValueError(f"Path '{path}' is not a file")
    content = target.read_text(encoding="utf-8")
    if old_text not in content:
        raise ValueError(f"Target text not found in '{path}'")
    count = content.count(old_text)
    if count > 1:
        raise ValueError(
            f"Target text found {count} times in '{path}'. Provide more context lines to ensure unique replacement."
        )
    updated = content.replace(old_text, new_text, 1)

    # Atomic write to prevent file corruption upon unexpected termination
    temp_file = target.with_name(f".{target.name}.tmp_{os.getpid()}_{uuid.uuid4().hex[:8]}")
    try:
        temp_file.write_text(updated, encoding="utf-8")
        os.replace(temp_file, target)
    finally:
        if temp_file.exists():
            try:
                temp_file.unlink()
            except OSError:
                pass

    return f"Successfully updated {target.relative_to(workspace).as_posix()}"


@registry.tool
def search_files(path: str, query: str, workspace: Path) -> str:
    """Search files by filename pattern inside workspace directory."""
    target = _file_path(path, workspace)
    results = [item.relative_to(workspace).as_posix() for item in target.rglob(f"*{query}*") if item.is_file()]
    return json.dumps(sorted(results), ensure_ascii=False)


@registry.tool
def search_in_file(path: str, query: str, workspace: Path) -> str:
    """Search text inside a specific file in workspace directory."""
    target = _file_path(path, workspace)
    if not target.is_file():
        raise ValueError(f"Path '{path}' is not a file")
    content = target.read_text(encoding="utf-8", errors="replace")
    lines = [line for line in content.splitlines() if query in line]
    return json.dumps(lines, ensure_ascii=False)

