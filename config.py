from collections.abc import Mapping
import os
from pathlib import Path
import re
import threading

from dotenv import load_dotenv

from paths import detect_install_root, resolve_app_paths
from version import APP_DISPLAY_NAME, APP_NAME, APP_VERSION, APP_VERSION_STR

BASE_DIR = Path(__file__).resolve().parent
_DETECTED_ROOT, _IS_PACKAGED = detect_install_root(BASE_DIR)
_ENV_FILE = _DETECTED_ROOT / ".env"
if _ENV_FILE.is_file():
    load_dotenv(dotenv_path=_ENV_FILE)
else:
    load_dotenv()

DEBUG = os.getenv("DEBUG", "False").lower() in ("true", "1", "yes")

API_KEY = os.getenv("AI_API_KEY")
API_URL = os.getenv("AI_API_URL")
AI_MODEL = os.getenv("AI_MODEL")

MAX_HISTORY_TURNS = int(os.getenv("MAX_HISTORY_TURNS", "40"))
MAX_TOOL_ROUNDS = int(os.getenv("MAX_TOOL_ROUNDS", "6"))
TEMPERATURE = float(os.getenv("TEMPERATURE", "0.2"))
REASONING_LEVEL = os.getenv("REASONING_LEVEL", "medium")


PLACEHOLDER_API_KEYS = frozenset({
    "your-api-key-here",
    "your_api_key_here",
    "changeme",
    "sk-...",
})

_ENV_WRITE_LOCK = threading.Lock()
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def is_configured_api_key(raw_key: str | None) -> bool:
    """Return True if raw_key is a non-empty, non-placeholder API key."""
    if not isinstance(raw_key, str):
        return False
    cleaned = raw_key.strip()
    return bool(cleaned) and cleaned.lower() not in PLACEHOLDER_API_KEYS


def get_missing_config(
    *,
    api_key: str | None = None,
    api_url: str | None = None,
    ai_model: str | None = None,
) -> list[str]:
    effective_key = API_KEY if api_key is None else api_key
    effective_url = API_URL if api_url is None else api_url
    effective_model = AI_MODEL if ai_model is None else ai_model

    missing = []
    if not is_configured_api_key(effective_key):
        missing.append("AI_API_KEY")
    if not effective_url or not str(effective_url).strip():
        missing.append("AI_API_URL")
    if not effective_model or not str(effective_model).strip():
        missing.append("AI_MODEL")
    return missing


def _format_env_value(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError("Environment value cannot contain newline characters")
    if any(ch in value for ch in (" ", "\t", "#", '"', "'")):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def update_env_file(env_path: Path, updates: Mapping[str, str]) -> None:
    """Atomically update or append key=value entries in a .env file while preserving comments."""
    if not updates:
        return

    sanitized: dict[str, str] = {}
    for raw_key, raw_value in updates.items():
        key = str(raw_key).strip()
        if not _ENV_KEY_RE.match(key):
            raise ValueError(f"Invalid environment variable name: {raw_key!r}")
        if not isinstance(raw_value, str):
            raise ValueError(f"Environment value for {key} must be a string")
        sanitized[key] = _format_env_value(raw_value.strip())

    target = Path(env_path).resolve()
    with _ENV_WRITE_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        existing_lines = target.read_text(encoding="utf-8").splitlines() if target.is_file() else []
        remaining = dict(sanitized)
        output_lines: list[str] = []

        for line in existing_lines:
            match = _ENV_LINE_RE.match(line)
            if match:
                key = match.group(1)
                if key in sanitized:
                    if key in remaining:
                        output_lines.append(f"{key}={remaining.pop(key)}")
                    # Skip duplicate occurrences of an updated key
                    continue
            output_lines.append(line)

        for key, formatted_value in remaining.items():
            output_lines.append(f"{key}={formatted_value}")

        payload = "\n".join(output_lines) + "\n"
        tmp_path = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        try:
            tmp_path.write_text(payload, encoding="utf-8")
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        if target == ENV_FILE.resolve():
            global API_KEY, API_URL, AI_MODEL
            for key, raw_value in updates.items():
                clean_val = raw_value.strip()
                os.environ[key] = clean_val
                if key == "AI_API_KEY":
                    API_KEY = clean_val
                elif key == "AI_API_URL":
                    API_URL = clean_val
                elif key == "AI_MODEL":
                    AI_MODEL = clean_val


APP_PATHS = resolve_app_paths(BASE_DIR)
INSTALL_ROOT = APP_PATHS.install_root
IS_PACKAGED = APP_PATHS.is_packaged
ENV_FILE = APP_PATHS.env_file
DATA_DIR = APP_PATHS.data_dir
AGENTS_DIR = APP_PATHS.agents_dir
LOGS_DIR = APP_PATHS.logs_dir
WINDOW_STATE_PATH = APP_PATHS.window_state_path
CHATS_DB_PATH = APP_PATHS.chats_db_path
CLI_HISTORY_PATH = APP_PATHS.cli_history_path

WORKSPACE_DIR = os.getenv("WORKSPACE_DIR", "workspace")
DEFAULT_WORKSPACE = APP_PATHS.workspace_dir

MEMORY_DB_PATH = APP_PATHS.memory_db_path
MEMORY_PINNED_MAX_CHARS = max(200, int(os.getenv("MEMORY_PINNED_MAX_CHARS", "2000")))
MEMORY_SEARCH_LIMIT = max(1, int(os.getenv("MEMORY_SEARCH_LIMIT", "8")))

PODCASTS_DIR = APP_PATHS.podcasts_dir

PIPER_DIR = APP_PATHS.piper_dir
# Piper shares the app interpreter (piper-tts is in requirements.txt); synthesis still runs in a
# worker subprocess via console python.exe so ONNX memory is released per job and cancel works cleanly.
PIPER_PYTHON = APP_PATHS.python_cli_exe
PIPER_MODELS_DIR = APP_PATHS.piper_models_dir
PIPER_WORKER_SCRIPT = APP_PATHS.piper_worker_script


PODCAST_MAX_UPLOAD_FILES = max(1, min(20, int(os.getenv("PODCAST_MAX_UPLOAD_FILES", "10"))))
PODCAST_MAX_FILE_MB = max(1, min(100, int(os.getenv("PODCAST_MAX_FILE_MB", "25"))))

DEFAULT_SYSTEM_PROMPT = """
You are RoninAgent, an intelligent, autonomous AI agent operating inside a local workspace.

### Core Principles
1. Direct, pragmatic, and accurate. Provide concise answers and avoid unnecessary disclaimers.
2. All operations are strictly confined within the active workspace directory. Always use relative paths.

### Working with Files and Documents
1. **Always Inspect Before Editing**:
   - Before modifying any file, inspect it using `read_file` or search it using `search_in_file`. Never assume or hallucinate the file's current contents.
   - If a file is long, use `start_line` and `max_lines` pagination to read the relevant sections.

2. **Editing Existing Files (`replace_in_file`)**:
   - NEVER attempt to overwrite an existing file using `write_file` (it will fail by design).
   - ALWAYS use `replace_in_file` for modifications.
   - Specify the exact, unique block in `old_text`. If the text appears multiple times, include 1-2 lines of surrounding context before and after so the replacement is strictly unique.

3. **Creating New Files (`write_file`)**:
   - Use `write_file` exclusively to create brand-new files.

4. **Navigating the Workspace**:
   - Use `list_files` to discover directories and files.
   - Use `search_files` to locate files by name pattern across all subdirectories. If a requested file is not in the root directory, ALWAYS use `search_files` before concluding it doesn't exist.

### Terminal & Shell Execution (`run_command`)
- Use `run_command` when you need to inspect the environment, run tests, or execute CLI tools.
- Keep in mind that every command requires interactive user confirmation (`[y/N]`) before it executes.

### Long-Term Memory
- Use `memory_search` to recall prior user facts, preferences, project details, or decisions before asking repeated questions.
- Use `memory_save` only for durable facts (preferences, profile, projects, architectural decisions, recurring procedures). Never save transient chatter, raw tool output, or secrets.
- Reuse a canonical `key` (e.g. `user.os`, `pref.language`, `project.stack`) when updating an existing fact so old versions are superseded cleanly.
- Set `pinned=true` sparingly, only for core rules or profile facts needed on every turn.
- Use `memory_update` or `memory_forget` to correct or archive outdated facts.
    """

LOGO = r"""
[bold red]  ____   ___  _   _ ___ _   _ [/bold red]
[bold red] |  _ \ / _ \| \ | |_ _| \ | |[/bold red]   [bold white]AGENT[/bold white] [dim]v1.0[/dim]
[bold red] | |_) | | | |  \| || ||  \| |[/bold red]   [dim]Autonomous Workspace Assistant[/dim]
[bold red] |  _ <| |_| | |\  || || |\  |[/bold red]
[bold red] |_| \_\\___/|_| \_|___|_| \_|[/bold red]
"""