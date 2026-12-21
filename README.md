# RoninAssistant

Local-first AI workspace assistant built around a single shared Python core with three interfaces: a **Windows Desktop App** (`pywebview` + system tray + global hotkey), a **Web UI** (`FastAPI` + `WebSocket`, Vanilla ES Modules), and a **Terminal CLI** (`Rich` + `prompt_toolkit`).

> **Project Status (Pre-Beta):** RoninAssistant is under active development and currently intended for local loopback (`127.0.0.1`) use. Windows packaging (NSIS/Portable), local API authentication hardening, DPAPI credential storage, SSRF protection, and a durable autonomous task harness are tracked in [QUALITY_ROADMAP.md](QUALITY_ROADMAP.md).

---

## Key Features

- **Sandboxed Workspace Tools**: Read, create, edit, and search files strictly inside `workspace/` (`list_files`, `create_directory`, `read_file`, `write_file`, `replace_in_file`, `search_files`, `search_in_file`), plus `run_command` with interactive confirmation for sensitive actions.
- **Multi-Chat, Streaming & Images**: Persistent SQLite (`WAL`) chat sessions, live token streaming, configurable reasoning levels, rolling session summaries, instant cancellation, and multimodal image attachments (validated and auto-resized to max 1024px via Pillow).
- **Long-Term Memory**: Dedicated SQLite memory store (`data/memory.db`) with FTS5 (`unicode61` BM25 + `trigram` fallback) search, key-based versioning (`superseded`), pinned facts injected into context, soft-delete/restore, Markdown export/import, on-demand extraction from chat, and 4 agent memory tools (`memory_save`, `memory_search`, `memory_update`, `memory_forget`).
- **AI Podcasts Studio**: Six-stage two-host podcast generator (`ingesting` -> `planning` -> `scripting` -> `fact_checking` -> `synthesizing` -> `mastering`) from topics, web URLs, YouTube transcripts, or uploaded files (`.txt`, `.md`, `.pdf`, `.docx`, `.epub`, `.fb2`). Synthesizes audio locally offline with **Piper TTS** (ONNX) + **FFmpeg**, complete with a dual-track synchronized transcript player and MP3 export.
- **AI Council**: 3-stage multi-persona debate (parallel independent opinions -> parallel cross-debate -> moderator verdict) with per-persona LLM models, custom personas, live streaming, and run history.
- **Background Tasks**: Scheduled autonomous jobs (`manual`, `interval`, `daily`, `once`) running in isolated `MainAgent` worker threads with step-by-step plans and live execution logs.
- **Agent Profiles & Modular UI**: Editable `agents/<name>/AGENT.md` system prompt profiles, 7 dedicated views (`Chat`, `Tasks`, `Agents`, `Council`, `Podcasts`, `Memory`, `Settings`), and a Dark/Light theme toggle with zero frontend build step.

---

## Prerequisites

- **Python 3.11+** (tested on Python 3.13)
- An **OpenAI-compatible API** (`AI_API_KEY`, `AI_API_URL`, `AI_MODEL`)
- **FFmpeg** available on `PATH` and Piper `.onnx` + `.onnx.json` voice models (download from [rhasspy/piper-voices on Hugging Face](https://huggingface.co/rhasspy/piper-voices/tree/main) and place in `piper_tts/models/`) (optional; required for **AI Podcasts Studio** audio synthesis, mastering, and voice previews)
- **Windows 10/11 + WebView2 Runtime** for the Desktop App (`ui/desktop.py`). The Web UI and CLI run wherever Python and dependencies are installed.

---

## Installation

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

---

## Configuration (`.env`)

Copy [.env.example](.env.example) to `.env` in the project root and set at least `AI_API_KEY`, `AI_API_URL`, and `AI_MODEL` (`.env` is gitignored so your credentials stay local):

```powershell
# Windows (PowerShell)
Copy-Item .env.example .env
```

```bash
# macOS / Linux
cp .env.example .env
```

### Core Settings

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `AI_API_KEY` | Yes | - | API key for an OpenAI-compatible provider |
| `AI_API_URL` | Yes | - | Base URL of the OpenAI-compatible API |
| `AI_MODEL` | Yes | - | Default model identifier |
| `WORKSPACE_DIR` | No | `workspace` | Active workspace directory (relative to repo root or absolute) |
| `REASONING_LEVEL` | No | `medium` | Reasoning effort: `off`, `low`, `medium`, `high`, `auto` |
| `TEMPERATURE` | No | `0.2` | Sampling temperature |
| `MAX_HISTORY_TURNS` | No | `40` | Max user turns kept in active context |
| `MAX_TOOL_ROUNDS` | No | `6` | Max sequential tool-calling rounds per turn |
| `DEBUG` | No | `False` | Verbose logging (`true` / `1` / `yes`) |

### Optional Memory & Podcast Settings

| Variable | Default | Description |
| --- | --- | --- |
| `MEMORY_DB_PATH` | `data/memory.db` | SQLite database path for long-term memory |
| `MEMORY_PINNED_MAX_CHARS` | `2000` | Character budget for pinned memories injected into context |
| `MEMORY_SEARCH_LIMIT` | `8` | Default number of results returned by memory search |
| `PODCASTS_DIR` | `data/podcasts` | Output directory for generated podcast audio and voice samples |
| `PIPER_DIR` | `piper_tts` | Base directory for Piper TTS models and worker script |
| `PIPER_MODELS_DIR` | `piper_tts/models` | Directory containing Piper `.onnx` and `.onnx.json` voice models |
| `PIPER_PYTHON` | Current Python | Python executable used to run the Piper worker subprocess |
| `PIPER_WORKER_SCRIPT` | `piper_tts/piper_podcast_worker.py` | Path to the multi-speaker Piper synthesis worker |
| `PODCAST_MAX_UPLOAD_FILES` | `10` | Max uploaded source files per podcast (`1` to `20`) |
| `PODCAST_MAX_FILE_MB` | `25` | Max size per uploaded source file in MB (`1` to `100`) |

---

## Quick Start

### 1. Windows Desktop App (system tray + global hotkey)

```powershell
python ui/desktop.py
```

Without a console window:

```powershell
pythonw ui/desktop.py
```

- Automatically starts the local server on `http://127.0.0.1:8765` (or connects to an already running instance).
- Global show/hide hotkey: `Ctrl+Alt+Space` (fallback: `Ctrl+Alt+R`).
- Closing the window (`X`) minimizes to the system tray; right-click the tray icon -> **Exit** to quit completely.

### 2. Web UI / Bridge Server (browser only)

```powershell
python server.py
```

Open `http://127.0.0.1:8765/` in your browser.

### 3. CLI Mode (terminal)

```powershell
python main.py
```

Available slash commands:
- `/clear` - clear current conversation history
- `/reasoning [low|medium|high|off|auto]` - view or change reasoning level
- `/memory [list|search|add|pin|forget]` - inspect and manage long-term memories
- `/help` - list available commands
- `/exit`, `/quit` - exit CLI

### 4. Windows Installer & Portable Build

Build a self-contained Windows x64 installer (`dist/RoninAssistant-Setup-<ver>-x64.exe`, NSIS) and Portable ZIP (`dist/RoninAssistant-<ver>-win64-portable.zip`) with bundled `python-build-standalone` 3.13 + locked dependencies (no system Python, no `%LOCALAPPDATA%` required):

```powershell
.\packaging\windows\build.ps1
```

Both installed and portable layouts keep code (`app/`, `python/`) cleanly separated from user data (`data/`, `agents/`, `workspace/`, `.env`) inside the chosen folder (e.g. `C:\RoninAssistant` or `E:\App\RoninAssistant`), so upgrades replace only runtime/code directories and preserve user data.

### 5. Tests

Run the full unit and integration test suite:

```powershell
python -m unittest discover -s tests -v
```

---

## Project Structure

- `core/` - transport-agnostic agent loop (`agent.py`), SQLite connection/migrations (`db/`), chat storage (`storage.py`), long-term memory (`memory.py`), profiles (`profiles.py`), image processing (`images.py`), background tasks (`tasks.py`), AI Council (`council.py`, `council_store.py`), AI Podcasts (`podcast.py`, `podcast_sources.py`, `podcast_store.py`), and local TTS (`tts/`)
- `bridge/` - thread-safe WebSocket bridge (`bridge.py`), UI presenters (`presenters.py`), podcast HTTP routes (`podcast_routes.py`), and domain command handlers (`handlers/`)
- `tools/` - tool registry (`registry.py`) and tools for sandboxed files (`files.py`), shell (`shell.py`), and long-term memory (`memory.py`)
- `ui/` - Windows Desktop app (`desktop.py`, `win_tray.py`) and zero-bundler Vanilla ES Modules Web UI (`index.html`, `app.js`, `views/`, `components/`, `core/`, `styles/`)
- `agents/` - editable agent system prompt profiles (`agents/<name>/AGENT.md`)
- `piper_tts/` - Piper TTS worker script (`piper_podcast_worker.py`); place `.onnx` and `.onnx.json` voice models from [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices/tree/main) in `piper_tts/models/` (gitignored)
- `server.py` - thin FastAPI + Uvicorn HTTP/WebSocket entrypoint
- `main.py` - interactive terminal CLI client
- `config.py` - environment configuration and defaults
- `tests/` - unit and integration test suite

---

## Documentation & Roadmap

- **Architecture & Protocol Reference**: [DOCS.md](DOCS.md)
- **Quality & Release Roadmap**: [QUALITY_ROADMAP.md](QUALITY_ROADMAP.md)

---

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
