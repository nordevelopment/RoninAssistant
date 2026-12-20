import os
import sys
from dotenv import load_dotenv
from pathlib import Path

load_dotenv()
DEBUG = os.getenv("DEBUG", "False").lower() in ("true", "1", "yes")

API_KEY = os.getenv("AI_API_KEY")
API_URL = os.getenv("AI_API_URL")
AI_MODEL = os.getenv("AI_MODEL")

MAX_HISTORY_TURNS = int(os.getenv("MAX_HISTORY_TURNS", "40"))
MAX_TOOL_ROUNDS = int(os.getenv("MAX_TOOL_ROUNDS", "6"))
TEMPERATURE = float(os.getenv("TEMPERATURE", "0.2"))
REASONING_LEVEL = os.getenv("REASONING_LEVEL", "medium")

APP_VERSION = 1.0

def get_missing_config() -> list[str]:
    missing = []
    if not API_KEY or not str(API_KEY).strip():
        missing.append("AI_API_KEY")
    if not API_URL or not str(API_URL).strip():
        missing.append("AI_API_URL")
    if not AI_MODEL or not str(AI_MODEL).strip():
        missing.append("AI_MODEL")
    return missing


BASE_DIR = Path(__file__).resolve().parent
WORKSPACE_DIR = os.getenv("WORKSPACE_DIR", "workspace")
DEFAULT_WORKSPACE = (
    Path(WORKSPACE_DIR) if Path(WORKSPACE_DIR).is_absolute() else BASE_DIR / WORKSPACE_DIR
).resolve()

_RAW_MEMORY_DB_PATH = os.getenv("MEMORY_DB_PATH", "data/memory.db")
MEMORY_DB_PATH = (
    Path(_RAW_MEMORY_DB_PATH)
    if Path(_RAW_MEMORY_DB_PATH).is_absolute()
    else BASE_DIR / _RAW_MEMORY_DB_PATH
).resolve()
MEMORY_PINNED_MAX_CHARS = max(200, int(os.getenv("MEMORY_PINNED_MAX_CHARS", "2000")))
MEMORY_SEARCH_LIMIT = max(1, int(os.getenv("MEMORY_SEARCH_LIMIT", "8")))

_RAW_PODCASTS_DIR = os.getenv("PODCASTS_DIR", "data/podcasts")
PODCASTS_DIR = (
    Path(_RAW_PODCASTS_DIR)
    if Path(_RAW_PODCASTS_DIR).is_absolute()
    else BASE_DIR / _RAW_PODCASTS_DIR
).resolve()


_RAW_PIPER_DIR = os.getenv("PIPER_DIR", "piper_tts")
PIPER_DIR = (
    Path(_RAW_PIPER_DIR).expanduser()
    if Path(_RAW_PIPER_DIR).expanduser().is_absolute()
    else (BASE_DIR / _RAW_PIPER_DIR).resolve()
)

# Piper shares the app interpreter (piper-tts is in requirements.txt); synthesis still runs in a
# worker subprocess so ONNX memory is released per job and cancel can terminate it safely.
PIPER_PYTHON = Path(os.getenv("PIPER_PYTHON", sys.executable)).expanduser()
PIPER_MODELS_DIR = Path(
    os.getenv("PIPER_MODELS_DIR", str(PIPER_DIR / "models"))
).expanduser()
PIPER_WORKER_SCRIPT = Path(
    os.getenv("PIPER_WORKER_SCRIPT", str(PIPER_DIR / "piper_podcast_worker.py"))
).expanduser()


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