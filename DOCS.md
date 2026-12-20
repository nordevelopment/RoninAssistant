# RoninAgent (PyAIAssistant) — Documentation (EN)


```mermaid
flowchart LR
    CLI["CLI (main.py)"] --> Agent["MainAgent (core/agent.py)"]
    Desktop["Desktop App (ui/desktop.py + win_tray.py)"] --> Server["FastAPI Entrypoint (server.py)"]
    Browser["Web UI (ui/*.html, js, css)"] <--> Server
    Server --> Bridge["AgentBridge (bridge/)"]
    Bridge --> Agent
    Bridge --> Tasks["TaskManager (core/tasks.py)"]
    Bridge --> Council["CouncilRunner (core/council.py)"]
    Agent --> Tools["Tools Sandbox (tools/)"]
    Tasks --> Agent
    Tools --> Workspace["workspace/"]
    Bridge --> DB[("SQLite WAL (data/chats.db)")]
    Tasks --> DB
    Council --> DB
```

---

## 1. Project Overview

- **What it is**: RoninAgent is a local AI assistant that works inside an isolated folder (`workspace/`). It supports workspace tools, background tasks, a multi-persona AI Council, and image inputs.
- **Three interfaces, one core**: a terminal CLI (`main.py`), a browser Web UI (`server.py` + `ui/`), and a Windows desktop app with a system tray icon and global hotkey (`ui/desktop.py`).
- **Tech stack**: Python 3.11+, OpenAI SDK (any OpenAI-compatible API), FastAPI + Uvicorn + WebSocket, SQLite (WAL), Pillow, pywebview + Win32 `ctypes`, and a plain Vanilla ES Modules frontend with no build step.

---

## 2. Where Everything Lives (Project Structure)

### Project Root

- `config.py` — loads `.env` and stores model settings, limits (`MAX_HISTORY_TURNS`, `MAX_TOOL_ROUNDS`, `TEMPERATURE`, `REASONING_LEVEL`), the `workspace` path, and the default system prompt. It provides one central place for config and checks required keys via `get_missing_config()`.
- `compat.py` — switches `stdout` and `stderr` to UTF-8 on Windows. This prevents `UnicodeEncodeError` crashes when printing non-ASCII text, emojis, or Rich panels in the Windows console.
- `helpers.py` — formats turn stats (`format_stats`), short tool call/result labels (`describe_tool_call`, `describe_tool_result`), and debug logs (`log_event`). Keeping it shared ensures CLI, server, and core show tool steps the same way.
- `main.py` — interactive terminal CLI built with `Rich` and `prompt_toolkit`, including slash-command completion (`/clear`, `/reasoning`, `/help`, `/exit`) and input history in `.chat_history`. It lets you run `MainAgent` directly without starting the web server.
- `server.py` — thin FastAPI + Uvicorn HTTP/WebSocket entrypoint (`create_app`, `lifespan`, `/`, `/static`, `/health`, `/ws`, MIME setup). It wires HTTP transport to `AgentBridge` without holding domain or command-routing logic.
- `requirements.txt` — Python package list with pinned major version ranges.
- `.env` — local secrets and API settings (`AI_API_KEY`, `AI_API_URL`, `AI_MODEL`, and optional limits). It stays local and is not committed to git.
- `.chat_history` — saved terminal prompt history used by `prompt_toolkit` in CLI mode.

### Core Engine (`core/`)

- `core/__init__.py` — exports the public core symbols `MainAgent` and `AgentCancelledError`.
- `core/agent.py` — UI-agnostic `MainAgent` engine. It runs the LLM loop with streaming, merges streamed `tool_calls` and `reasoning_details`, enforces round limits, supports cancellation, locks turns with `RLock`, and pauses for dangerous tool approval.
- `core/profiles.py` — `AgentProfileStore` managing `agents/<name>/AGENT.md` files (name validation, list, read, save, delete with path-traversal checks). Shared by both `MainAgent` and `AgentBridge` so prompt storage has a single source of truth.
- `core/db/` - shared `SQLiteDatabase` connection layer (WAL, `foreign_keys=ON`, `busy_timeout=5000`, `RLock`, nested `SAVEPOINT` transactions) and versioned `.sql` migration runner (`core/db/migrations/{chats,tasks,council,memory}/`).
- `core/memory.py` - local long-term memory repository (`MemoryStore`) on `data/memory.db` with `key`-based upsert (`superseded`), soft-delete/restore, `get_pinned_block()`, Markdown export/import, and pluggable `MemoryRetriever` (`FtsMemoryRetriever` using FTS5 `unicode61` BM25 + `trigram` fallback + importance/recency decay).
- `core/storage.py` - SQLite-backed `ChatStore` (via `SQLiteDatabase`). Saves chat sessions, rolling session summaries, full OpenAI message histories, auto-generated titles, and runtime UI settings (`settings`).
- `core/images.py` — validates base64 images (max 4 per message, max 15 MB each), fixes EXIF rotation, and resizes width to at most 1024px with Pillow. This reduces payload size and token cost while blocking broken or oversized images.
- `core/tasks.py` — `TaskStore` and `TaskManager` for autonomous background jobs with schedules (`manual`, `interval`, `daily`, `once`). Each run executes in a worker thread (`ThreadPoolExecutor`) with its own `MainAgent`: first it creates a step plan, then runs each step in order.
- `core/council.py` — `CouncilRunner`, a 3-stage AI Council engine: parallel independent opinions, parallel cross-debate, and a final moderator summary. It supports different LLM models per persona, live token streaming, and instant cancellation.
- `core/council_store.py` — SQLite-backed `CouncilStore` for council personas (seeded with 3 defaults: Pragmatist, Skeptic, Strategist), past council runs, and stage entries.

### WebSocket Orchestration (`bridge/`)

- `bridge/__init__.py` — exports `AgentBridge`, `VALID_REASONING_LEVELS`, `build_display_history`, and `mask_api_url`.
- `bridge/bridge.py` — `AgentBridge` runtime: manages lifecycle (`start`/`stop`), thread-safe state, confirmation gate, ordered event queue (`_broadcast_loop`), client connections, and WebSocket command dispatch.
- `bridge/presenters.py` — pure UI projection helpers (`build_display_history`, `mask_api_url`) that convert raw OpenAI history and config URLs into frontend-friendly payloads.
- `bridge/handlers/` - domain-split WebSocket command handlers registered in `COMMAND_HANDLERS`: `chat.py` (chat turns, sessions, confirmations, reasoning), `agents.py` (profiles and settings), `tasks.py` (background task control), `council.py` (AI Council personas and runs), and `memory.py` (memory CRUD, search, Markdown export/import, on-demand chat extraction).

### Workspace Tools (`tools/`)

- `tools/__init__.py` - imports tool modules (`files`, `shell`, `memory`) to register them, and exposes `TOOLS` schemas, `get_tools_info()`, and `call_function()`.
- `tools/registry.py` - `ToolRegistry` with `@registry.tool` decorator that builds OpenAI JSON Schemas (including `Literal` enums) from Python type hints and docstrings, plus `get_tools_info()` for UI metadata. It hides internal host arguments (`workspace`, `confirmed`, `memory_store`, `agent_name`, `session_id`) from the LLM and injects them safely at runtime.
- `tools/memory.py` - 4 long-term memory tools: `memory_save`, `memory_search`, `memory_update`, and `memory_forget` (soft-delete).
- `tools/files.py` — 7 file tools: `list_files`, `create_directory`, `read_file` (with line pagination and a 20,000-char safety cap), `write_file` (new files only), `replace_in_file` (exact unique match with atomic temp-file swap), `search_files`, and `search_in_file`. Every path goes through `_file_path()` so the model cannot escape `workspace`.
- `tools/shell.py` — `run_command` tool for running shell commands inside `workspace` with a 30-second timeout. In CLI mode it asks `y/N` in the terminal; in Web/Desktop mode it runs with `confirmed=True` only after user approval in the UI.

### Profiles, Data & Sandbox

- `agents/` — agent profile folders where each folder holds an `AGENT.md` system prompt (for example, `agents/main/AGENT.md` and `agents/StoryWriter/AGENT.md`). This lets you switch or edit prompts from the UI without changing Python code.
- `skills/` — reserved empty directory for future skills support (not wired into the runtime yet).
- `data/` - local runtime storage: `chats.db` (sessions, tasks, council), dedicated `memory.db` (long-term memory + FTS5 indexes, WAL mode), and `window_state.json` for saved desktop window size and position.
- `workspace/` — sandbox folder where the agent reads, creates, edits files, and runs commands. It protects the rest of your computer from agent mistakes.

### UI & Desktop (`ui/`)

- `ui/desktop.py` — launches the desktop app with `pywebview` (WebView2 on Windows), starts an embedded `uvicorn` server if none is running, and saves window bounds to `data/window_state.json`. Clicking close (`X`) hides the window to the tray instead of exiting.
- `ui/win_tray.py` — pure Win32 (`ctypes`) system tray icon, right-click menu, global hotkey (`Ctrl+Alt+Space`, fallback `Ctrl+Alt+R`), dark title bar (DWM), and monitor bounds clamping. The `.ico` icon is drawn at runtime with Pillow so no static icon files are needed.
- `ui/index.html` — single-page app layout: sidebar (navigation + chat list), topbar (status, model, reasoning, theme toggle), 5 tab containers, and a task toast banner.
- `ui/app.js` — main frontend entry point: loads view HTML partials, connects the WebSocket client, owns shared state, and routes server events to each view.
- `ui/styles.css` & `ui/styles/` — modular CSS: `tokens.css` (design tokens: shared values plus `dark`/`light` palettes switched by `data-theme` on `<html>`), `base.css` (typography, buttons, inputs, markdown), and `shell.css` (layout, sidebar, topbar, responsive drawer).
- `ui/core/` — shared frontend helpers:
  - `state.js` — creates the shared UI state (`createAppState`) and lock check (`isUiLocked`).
  - `ws.js` — WebSocket client with automatic exponential backoff reconnect (0.5s up to 5s).
  - `view-loader.js` — fetches and mounts all 5 HTML view templates in parallel before binding JS controllers.
  - `markdown.js` — lightweight safe Markdown renderer (escapes HTML, sanitizes URLs, handles open code fences during streaming, adds copy buttons).
  - `image.js` — client-side file validation and Canvas downscaling to 1024px before sending over WebSocket.
  - `clipboard.js` — clipboard copy with `execCommand("copy")` fallback for WebView2 and global click delegation for `.copy-code-btn`.
  - `dom.js` — strict `requireEl()` helper that fails fast if a required DOM element is missing.
  - `format.js` — formats durations, timestamps, log times, and temporary saved banners.
- `ui/components/` - shared shell controllers: `sidebar.js` (tabs, chat sessions, task badge, mobile drawer), `topbar.js` (title, model badge, status pill, reasoning selector, global errors), `theme-toggle.js` (dark/light switch, persisted in SQLite `settings` via `/api/theme` and injected into `<html data-theme>` by `server.py` before first paint), and `toast.js` (background task completion popups).
- `ui/views/` - 6 self-contained screens (each with `.html`, `.css`, `.js`):
  - `chat/` - streaming chat, collapsible tool step logs, dangerous-tool confirm cards, image picker/paste/drag-and-drop, image lightbox, and one-click "Extract memories" action.
  - `council/` - AI Council launcher, 2-6 participant and moderator picker, persona editor modal, live 3-stage streaming cards, and council history.
  - `tasks/` - scheduled task form, live step plan checklist, run summary, and streaming log viewer.
  - `agents/` - create, edit, activate, and delete `AGENT.md` profiles, plus a read-only list of registered tools and confirmation tags.
  - `memory/` - browse, filter (scope/category/archive), live search, add/edit/pin/archive/restore long-term memories, and export/import Markdown.
  - `settings/` - edit and save runtime settings (model, reasoning, temperature, tool round limit, history limit) and view `workspace` and API URL.

### Tests (`tests/`)

- `tests/test_db.py` - tests `SQLiteDatabase` PRAGMAs, ordered `.sql` migrations, atomic rollback, triggers, nested savepoints, legacy DB upgrades, and multi-store WAL concurrency.
- `tests/test_memory.py` - tests `MemoryStore` CRUD, `key`-upsert (`superseded`), archive/restore, FTS5 `unicode61` + Russian `trigram` search, pinned char budget, Markdown round-trip, and pluggable `MemoryRetriever`.

- `tests/test_agent.py` — tests file tools, path sandboxing, tool registry, `replace_in_file`, and history trimming.
- `tests/test_core_agent.py` — tests `MainAgent` streaming, `tool_calls`/`reasoning_details` merging, cancellation, confirmations, and thread safety.
- `tests/test_storage.py` — tests chat session CRUD, cascade message deletion, auto-titling, and persisted `settings`.
- `tests/test_images.py` — tests image validation, EXIF rotation, resizing, alpha handling, and multimodal payloads.
- `tests/test_tasks.py` — tests schedule math (`interval`/`daily`/`once`), plan parsing, task execution, cancellation, and restart recovery.
- `tests/test_council.py` — tests `CouncilStore`, parallel 3-stage `CouncilRunner` runs, cancellation, role separation, and council WebSocket commands.
- `tests/test_server.py` — integration tests for FastAPI + WebSocket: chat flow, confirmations, switching chats/agents, settings, and static files.
- `tests/test_bridge_modules.py` — unit tests for `AgentProfileStore`, `tools.get_tools_info`, `bridge.presenters`, and `COMMAND_HANDLERS`.
- `tests/test_desktop.py` — tests window geometry save/load, server health check, `DesktopWidgetApp` lifecycle, and WebView2 context menu activation.

---

## 3. How Core Subsystems Work

### Agent Loop & Streaming (`core/agent.py`)
1. `MainAgent.chat()` acquires `RLock`, snapshots `messages` for safe rollback, appends the user turn (text or multimodal image parts), and calls `run_agent_loop()`.
2. For up to `max_tool_rounds` rounds, it calls the OpenAI-compatible API with `stream=True` and `stream_options={"include_usage": True}`.
3. Stream chunks immediately emit `token` events while merging `tool_calls` and `reasoning_details` by `index`; when no tool calls remain, it records stats and trims history to the last `max_history_turns` user turns.

### Tool Sandbox & Confirmations (`tools/` + `bridge/`)
1. Every file path passes through `_file_path()`, which allows only relative paths that resolve inside `workspace.resolve()` — blocking `../` escapes and absolute paths.
2. Tools in `DANGEROUS_TOOLS` (`run_command`, `replace_in_file`) pause the agent worker thread on a `threading.Event` and send a `confirm_request` card with a command or diff preview to the UI.
3. Clicking Allow or Reject sends `confirm_response` to wake the worker thread; cancelling the turn or stopping the server auto-rejects all pending waits so threads never deadlock.

### FastAPI + WebSocket Bridge (`server.py` + `bridge/`)
1. `AgentBridge` runs blocking `MainAgent` and `CouncilRunner` calls inside worker threads via `asyncio.to_thread` so the FastAPI event loop stays responsive.
2. Worker threads push events safely into an `asyncio.Queue` using `loop.call_soon_threadsafe`, and a single `_broadcast_loop` task sends JSON frames in strict order to all connected clients.
3. When a new client connects, the server immediately pushes the full snapshot: `state`, `sessions`, `history`, `tasks`, and any active `confirm_request`.

### Background Tasks (`core/tasks.py`)
1. A daemon `TaskScheduler` thread checks SQLite every second (`list_due_tasks`) and submits due jobs to a `ThreadPoolExecutor` (up to 2 workers).
2. Each run spins up an isolated `MainAgent` instance so background work never touches the user's active chat history.
3. First the agent generates a 2–5 step JSON plan, then executes each step sequentially while writing logs to `task_logs` and broadcasting updates; dangerous tools run only if `auto_approve=True`.

### AI Council (`core/council.py` + `core/council_store.py`)
1. The user writes a question, picks 2–6 personas, and chooses a moderator; each persona can use its own LLM model or fall back to the default model.
2. **Stage 1 (Opinions)** runs all personas in parallel, **Stage 2 (Debate)** gives each persona its own opinion plus the others' opinions with strict rules not to argue with itself, and **Stage 3 (Summary)** asks the moderator for a structured 3-section Markdown verdict.
3. Tokens stream live into each speaker's card, and clicking Cancel closes all open HTTP streams immediately.

### AI Podcasts Studio
- **Pipeline (`core/podcast.py`)**: Six-stage two-host podcast generator (`ingesting` -> `planning` -> `scripting` -> `fact_checking` -> `synthesizing` -> `mastering`) from topics, URLs/YouTube links, or up to 10 uploaded files (`PDF`, `DOCX`, `EPUB`, `FB2`, `TXT`, `MD`).
- **Local TTS Engines (`core/tts/`)**:
  - **Piper TTS**: Runs from `E:\Apps\PiperTTS` (`PIPER_DIR`, `PIPER_PYTHON`, `PIPER_MODELS_DIR`) via single-process multi-speaker worker `E:\Apps\PiperTTS\piper_podcast_worker.py`.
- **Storage & API**:
  - SQLite migration `core/db/migrations/podcasts/001_init.sql` (`podcasts`, `podcast_turns`, `podcast_sources`) managed by `core/podcast_store.py`.
  - WebSocket commands (`bridge/handlers/podcasts.py`): `list_podcasts`, `get_podcast`, `start_podcast`, `cancel_podcast`, `delete_podcast`, `update_podcast_progress`.
  - HTTP routes (`bridge/podcast_routes.py`): `/api/podcasts/voices`, `/api/podcasts/voice-sample`, `/api/podcasts/sources/upload`, `/api/podcasts/{id}/audio` (HTTP Range seeking), `/api/podcasts/{id}/download`, `/api/podcasts/{id}/open-folder`.
- **UI (`ui/views/podcasts/`)**: Dual-track speaker timeline audio player, click-to-seek synchronized transcript, voice preview buttons, episode history with progress bars, and MP3 download.


### Desktop Shell & System Tray (`ui/desktop.py` + `ui/win_tray.py`)
1. `ensure_server_started()` pings `GET /health` on `127.0.0.1:8765`: if the bridge server is already up, it reuses it; otherwise it starts an embedded `uvicorn` server in a daemon thread.
2. `WinTrayController` runs a hidden Win32 window and `GetMessageW` loop on a background thread to host the tray icon, handle the global hotkey (`Ctrl+Alt+Space`), and restore the icon if Windows Explorer restarts (`TaskbarCreated`).
3. When the page finishes loading, `desktop.py` applies dark DWM title bar colors and enables the native WebView2 right-click menu (Copy/Paste) without enabling DevTools.

---

## 4. SQLite Database (`data/chats.db`)

All stores share one SQLite file in `WAL` mode (`PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`) for safe concurrent reads and writes across threads.

| Table | Owner | Purpose |
| --- | --- | --- |
| `sessions` | `ChatStore` | Chat sessions (`id`, `title`, `reasoning_level`, timestamps). |
| `messages` | `ChatStore` | Full OpenAI message history (including `tool_calls`, tool results, and images) with cascade delete. |
| `settings` | `ChatStore` | Key-value runtime settings updated from UI (`model`, `temperature`, `max_tool_rounds`, `max_history_turns`, `agent_name`). |
| `tasks` | `TaskStore` | Background task definitions, schedule (`manual`/`interval`/`daily`/`once`), `auto_approve`, and `next_run_at`. |
| `task_runs` | `TaskStore` | Execution history: trigger (`manual`/`auto`), status, JSON step plan, summary, and error. |
| `task_logs` | `TaskStore` | Line-by-line execution logs (`info`, `step`, `tool`, `done`, `error`) per run. |
| `council_personas` | `CouncilStore` | AI Council personas (name, role, prompt, color, optional model); auto-seeded with 3 defaults on first run. |
| `councils` | `CouncilStore` | Council run metadata: question, participant snapshot, moderator, stage, status, and token/cost stats. |
| `council_entries` | `CouncilStore` | Individual speaker outputs for `opinion`, `debate`, and `summary` stages. |

---

## 5. HTTP & WebSocket Protocol

### HTTP Endpoints (`server.py`)
- `GET /` — serves `ui/index.html`.
- `GET /static/*` — serves files from `ui/` with explicit MIME types for `.js`, `.mjs`, and `.css` (protects against broken Windows registry MIME mappings).
- `GET /health` — returns `{"ok": true, ...state}` so the desktop launcher knows when the server is ready.
- `WS /ws` — main bidirectional JSON channel (`24 MB` max message size to support attached images).

### Client -> Server Commands (`type`)
- **Chat & State**: `get_state`, `chat` (`text`, `images`, `detailed`), `cancel`, `clear`, `confirm_response`, `set_reasoning`, `list_sessions`, `new_chat`, `switch_chat`, `delete_chat`.
- **Agents & Settings**: `list_agents`, `set_agent`, `save_agent`, `delete_agent`, `get_settings`, `update_settings`.
- **Background Tasks**: `list_tasks`, `create_task`, `run_task`, `cancel_task`, `toggle_task`, `delete_task`, `get_task_logs`.
- **AI Council**: `list_council_personas`, `save_council_persona`, `delete_council_persona`, `list_councils`, `get_council`, `start_council`, `cancel_council`, `delete_council`.

### Server -> Client Events (`type`)
- **Chat**: `state`, `sessions`, `history`, `status`, `token`, `tool_call`, `tool_result`, `confirm_request`, `confirm_resolved`, `stats`, `answer`, `cleared`, `cancelled`, `error`.
- **Tasks**: `tasks`, `task_log`, `task_completed`.
- **Agents & Settings**: `agents`, `settings`.
- **AI Council**: `council_personas`, `council_persona_saved`, `councils`, `council_detail`, `council_started`, `council_stage`, `council_entry_start`, `council_token`, `council_entry_done`, `council_done`, `council_error`.

---

## 6. Key Architectural Decisions (Why It Is Built This Way)

- **Transport-agnostic core (`core/agent.py`)**: `MainAgent` talks to the outside world only via `on_event` and `confirm_callback`. This lets CLI, Web UI, Desktop, and background tasks reuse the exact same engine with zero duplicated logic.
- **History rollback on failure or cancel**: `MainAgent.chat()` saves a copy of `messages` before a turn and restores it if an error or cancel happens. This guarantees the OpenAI history never keeps broken `tool_calls` without matching `tool` responses.
- **Create-only `write_file` + atomic `replace_in_file`**: `write_file` uses `"x"` mode (fails if the file exists), while `replace_in_file` requires a unique match and swaps via a temp file + `os.replace`. This prevents accidental full-file overwrites and file corruption on crashes.
- **Two-stage image normalization (client + server)**: the browser shrinks images on Canvas for fast WebSocket uploads, and the server re-validates and re-encodes them with Pillow. The client saves bandwidth, while the server enforces strict security limits and fixes EXIF rotation.
- **Ordered event queue (`_broadcast_loop`)**: worker threads push events into an `asyncio.Queue` instead of calling `ws.send_json` directly. This preserves exact token/status order and prevents concurrent socket write races.
- **Isolated `ctypes.WinDLL` instances (`ui/win_tray.py`)**: the tray controller creates its own `WinDLL` handles with explicit 64-bit `argtypes`/`restype` instead of mutating global `ctypes.windll`. Mutating globals would break `pywebview` Win32 calls in the same process.
- **Automatic temperature lift in AI Council**: when the default coding temperature is low (`< 0.5`, default `0.2`), `CouncilRunner` raises it to `0.7`. Very low temperatures make all personas sound the same, while `0.7` keeps debate voices distinct.
- **Crash recovery on startup (`recover_interrupted_*`)**: `TaskStore` and `CouncilStore` mark any leftover `running` rows as `failed`/`cancelled` on boot. This prevents runs from staying stuck in "running" forever after a hard shutdown.
- **Zero-bundler frontend (Vanilla ES Modules + HTML partials)**: the UI loads straight from `ui/` without Node.js, npm, or webpack. This keeps setup minimal and lets you edit UI files with instant reload.

---

## 7. Running & Testing

- **Install**: `pip install -r requirements.txt` and create `.env` with `AI_API_KEY`, `AI_API_URL`, and `AI_MODEL`.
- **Desktop app (Windows + tray + hotkey)**: `python ui/desktop.py` (or `pythonw ui/desktop.py` without a console window).
- **Web UI**: `python server.py` -> open `http://127.0.0.1:8765/`.
- **CLI**: `python main.py`.
- **Tests**: `python -m unittest discover -s tests -v`.
