"""Thread-safe WebSocket bridge connecting MainAgent, TaskManager, CouncilRunner, and SQLite."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import threading
from typing import Any, Callable

from dotenv import dotenv_values
from fastapi import WebSocket

import config
from bridge.handlers import COMMAND_HANDLERS
from bridge.presenters import build_display_history, mask_api_key, mask_api_url
from core.agent import AgentCancelledError, DANGEROUS_TOOLS, MainAgent
from core.council import CouncilCancelledError, CouncilRunner
from core.council_store import CouncilStore
from core.memory import MemoryStore, VALID_MEMORY_CATEGORIES
from core.podcast import PodcastCancelledError, PodcastRunner
from core.podcast_sources import UploadedSourceStaging
from core.podcast_store import PodcastStore
from core.profiles import AgentProfileStore, is_valid_agent_name
from core.storage import ChatStore, DEFAULT_CHAT_TITLE
from core.tasks import TaskManager, TaskStore
from core.tts import TTSCatalog
from tools import get_tools_info

log = logging.getLogger("pyaiagent.bridge")

VALID_REASONING_LEVELS = frozenset({"off", "none", "low", "medium", "high", "auto", "default"})
VALID_THEMES = frozenset({"dark", "light"})
DEFAULT_THEME = "dark"


class AgentBridge:
    """Thread-safe bridge between MainAgent, SQLite stores, background runners, and WebSocket clients."""

    VALID_REASONING_LEVELS = VALID_REASONING_LEVELS
    VALID_THEMES = VALID_THEMES
    DEFAULT_THEME = DEFAULT_THEME

    def __init__(
        self,
        agent: MainAgent,
        store: ChatStore | None = None,
        db_path: Path | None = None,
        task_store: TaskStore | None = None,
        task_agent_factory: Callable[[], MainAgent] | None = None,
        agents_dir: Path | None = None,
        council_store: CouncilStore | None = None,
        memory_store: MemoryStore | None = None,
        memory_db_path: Path | None = None,
        podcast_store: PodcastStore | None = None,
        podcasts_dir: Path | None = None,
        tts_catalog: TTSCatalog | None = None,
        env_file: Path | None = None,
    ) -> None:
        self.agent = agent
        self.profile_store = AgentProfileStore(agents_dir=agents_dir)
        self._owns_store = store is None
        self.store = store if store is not None else ChatStore(db_path=db_path)
        effective_db_path = db_path if db_path is not None else self.store.db_path
        if env_file is not None:
            self.env_file = Path(env_file)
        elif db_path is not None:
            self.env_file = Path(db_path).parent / ".env"
        else:
            self.env_file = config.ENV_FILE
        self._owns_task_store = task_store is None
        self.task_store = task_store if task_store is not None else TaskStore(db_path=effective_db_path)
        self._owns_council_store = council_store is None
        self.council_store = (
            council_store if council_store is not None else CouncilStore(db_path=effective_db_path)
        )
        self._owns_memory_store = memory_store is None
        if memory_store is not None:
            self.memory_store = memory_store
        elif memory_db_path is not None:
            self.memory_store = MemoryStore(db_path=memory_db_path)
        elif db_path is not None:
            # Keep tests passing an isolated db_path isolated from the user's real data/memory.db.
            self.memory_store = MemoryStore(db_path=Path(db_path).parent / "memory.db")
        else:
            self.memory_store = MemoryStore()

        self._owns_podcast_store = podcast_store is None
        if podcasts_dir is not None:
            effective_podcasts_dir = Path(podcasts_dir)
        elif podcast_store is not None:
            effective_podcasts_dir = podcast_store.podcasts_dir
        elif db_path is not None:
            effective_podcasts_dir = Path(db_path).parent / "podcasts"
        else:
            effective_podcasts_dir = config.PODCASTS_DIR
        self.podcast_store = (
            podcast_store
            if podcast_store is not None
            else PodcastStore(db_path=effective_db_path, podcasts_dir=effective_podcasts_dir)
        )
        self.tts_catalog = (
            tts_catalog
            if tts_catalog is not None
            else TTSCatalog(podcasts_dir=effective_podcasts_dir)
        )
        self.upload_staging = UploadedSourceStaging(root_dir=effective_podcasts_dir)
        self.podcast_runner = PodcastRunner(
            store=self.podcast_store,
            tts_catalog=self.tts_catalog,
            upload_staging=self.upload_staging,
            client_getter=self._get_llm_client,
            default_model_getter=lambda: self.agent.model,
            on_event=self._on_podcast_event,
        )
        self.council_runner = CouncilRunner(
            store=self.council_store,
            client_getter=self._get_llm_client,
            default_model_getter=lambda: self.agent.model,
            default_temperature_getter=lambda: float(getattr(self.agent, "temperature", config.TEMPERATURE)),
            reasoning_level_getter=lambda: self.agent.reasoning_level,
            on_event=self._on_council_event,
        )
        self.task_manager = TaskManager(
            store=self.task_store,
            workspace=self.agent.workspace,
            agent_factory=task_agent_factory or self._build_task_agent,
            on_event=self._on_task_event,
        )
        self._clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._event_queue: asyncio.Queue[dict[str, Any] | None] | None = None
        self._broadcaster_task: asyncio.Task[None] | None = None
        self._chat_task: asyncio.Task[None] | None = None
        self._council_task: asyncio.Task[None] | None = None
        self._podcast_task: asyncio.Task[None] | None = None

        self._state_lock = threading.Lock()
        self._status: str = "idle"
        self._current_round: int | None = None
        self._is_busy: bool = False
        self._active_session_id: str = ""
        self._theme: str = DEFAULT_THEME
        self._pending_confirms: dict[str, tuple[threading.Event, dict[str, Any]]] = {}

    def _get_llm_client(self) -> Any:
        if hasattr(self.agent, "require_client"):
            return self.agent.require_client()
        return self.agent.client

    def _build_task_agent(self) -> MainAgent:
        task_agent = MainAgent(
            workspace=self.agent.workspace,
            agent_name=getattr(self.agent, "agent_name", "main"),
            memory_store=self.memory_store,
            api_key=getattr(self.agent, "api_key", None),
            api_url=getattr(self.agent, "api_url", None),
            allow_missing_config=True,
        )
        task_agent.model = self.agent.model
        task_agent.reasoning_level = self.agent.reasoning_level
        task_agent.temperature = getattr(self.agent, "temperature", config.TEMPERATURE)
        task_agent.max_tool_rounds = getattr(self.agent, "max_tool_rounds", config.MAX_TOOL_ROUNDS)
        task_agent.max_history_turns = getattr(self.agent, "max_history_turns", config.MAX_HISTORY_TURNS)
        return task_agent

    def _apply_saved_settings(self) -> None:
        env_values: dict[str, str | None] = {}
        if self.env_file.is_file():
            try:
                env_values = dict(dotenv_values(self.env_file))
            except OSError:
                log.warning("Could not read .env file at %s", self.env_file, exc_info=True)

        saved = self.store.get_settings()
        env_api_key = env_values.get("AI_API_KEY")
        next_api_key = (
            env_api_key.strip()
            if isinstance(env_api_key, str) and config.is_configured_api_key(env_api_key)
            else None
        )

        saved_api_url = saved.get("api_url")
        env_api_url = env_values.get("AI_API_URL")
        next_api_url: str | None = None
        if isinstance(saved_api_url, str) and saved_api_url.strip():
            next_api_url = saved_api_url.strip()
        elif isinstance(env_api_url, str) and env_api_url.strip():
            next_api_url = env_api_url.strip()

        if (next_api_key is not None or next_api_url is not None) and hasattr(self.agent, "update_api_config"):
            try:
                self.agent.update_api_config(api_key=next_api_key, api_url=next_api_url)
            except ValueError:
                log.warning("Ignoring invalid persisted API configuration")

        model = saved.get("model")
        if isinstance(model, str) and model.strip():
            self.agent.model = model.strip()
        else:
            env_model = env_values.get("AI_MODEL")
            if isinstance(env_model, str) and env_model.strip():
                self.agent.model = env_model.strip()
        if "temperature" in saved:
            try:
                self.agent.temperature = float(saved["temperature"])
            except (TypeError, ValueError):
                pass
        if "max_tool_rounds" in saved:
            try:
                self.agent.max_tool_rounds = max(1, int(saved["max_tool_rounds"]))
            except (TypeError, ValueError):
                pass
        if "max_history_turns" in saved:
            try:
                self.agent.max_history_turns = max(1, int(saved["max_history_turns"]))
            except (TypeError, ValueError):
                pass
        agent_name = saved.get("agent_name")
        if isinstance(agent_name, str) and is_valid_agent_name(agent_name):
            if self.profile_store.exists(agent_name):
                self.agent.agent_name = agent_name
        theme = saved.get("theme")
        if isinstance(theme, str):
            normalized_theme = theme.strip().lower()
            if normalized_theme in VALID_THEMES:
                with self._state_lock:
                    self._theme = normalized_theme

    def get_theme(self) -> str:
        with self._state_lock:
            return self._theme

    def set_theme(self, theme: str) -> str:
        normalized = str(theme or "").strip().lower()
        if normalized not in VALID_THEMES:
            raise ValueError(f"Invalid theme: {theme!r}")
        self.store.update_settings({"theme": normalized})
        with self._state_lock:
            self._theme = normalized
        return normalized

    async def start(self) -> None:
        """Initialize store session, bind event loop, and start ordered broadcaster."""
        self._loop = asyncio.get_running_loop()
        self._event_queue = asyncio.Queue()

        self._apply_saved_settings()

        sessions = self.store.list_sessions()
        if not sessions:
            initial = self.store.create_session(
                title=DEFAULT_CHAT_TITLE,
                reasoning_level=self.agent.reasoning_level,
            )
            sessions = [initial]
        active = sessions[0]
        self._active_session_id = active["id"]
        self.agent.messages = self.store.load_messages(self._active_session_id)
        self.agent.session_summary = str(active.get("summary") or "")
        self.agent.session_id = self._active_session_id
        self.agent.reasoning_level = active["reasoning_level"]
        if getattr(self.agent, "memory_store", None) is None:
            self.agent.memory_store = self.memory_store

        self.agent.on_event = self._on_agent_event
        self.agent.confirm_callback = self._confirm_action
        self._broadcaster_task = asyncio.create_task(self._broadcast_loop())
        self.task_manager.start()

    async def stop(self) -> None:
        """Unblock pending confirmations, cancel active turn/tasks/council, stop broadcaster, and close DB."""
        self.task_manager.stop()
        self.resolve_all_confirms(allowed=False)
        active_tasks: list[asyncio.Task[None]] = []
        if self._council_task is not None and not self._council_task.done():
            self.council_runner.cancel()
            active_tasks.append(self._council_task)
        if self._podcast_task is not None and not self._podcast_task.done():
            self.podcast_runner.cancel()
            active_tasks.append(self._podcast_task)
        if self._chat_task is not None and not self._chat_task.done():
            self.agent.cancel()
            active_tasks.append(self._chat_task)

        if active_tasks:
            done, pending = await asyncio.wait(active_tasks, timeout=3.0)
            for task in pending:
                task.cancel()
            for task in done:
                if not task.cancelled():
                    task.exception()

        if self._event_queue is not None:
            await self._event_queue.put(None)
        if self._broadcaster_task is not None:
            try:
                await asyncio.wait_for(self._broadcaster_task, timeout=1.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._broadcaster_task.cancel()

        for ws in list(self._clients):
            try:
                await ws.close()
            except Exception:
                pass
        self._clients.clear()

        if self._owns_podcast_store:
            self.podcast_store.close()
        if self._owns_memory_store:
            self.memory_store.close()
        if self._owns_council_store:
            self.council_store.close()
        if self._owns_task_store:
            self.task_store.close()
        if self._owns_store:
            self.store.close()

    def is_busy(self) -> bool:
        with self._state_lock:
            return self._is_busy

    def get_active_session_id(self) -> str:
        with self._state_lock:
            return self._active_session_id

    def set_active_session_id(self, session_id: str) -> None:
        with self._state_lock:
            self._active_session_id = session_id
        self.agent.session_id = session_id

    def get_state(self) -> dict[str, Any]:
        """Return a snapshot of current agent status, active session, and configuration."""
        with self._state_lock:
            status = self._status
            current_round = self._current_round
            busy = self._is_busy
            session_id = self._active_session_id
        missing_config = (
            self.agent.get_missing_config()
            if hasattr(self.agent, "get_missing_config")
            else config.get_missing_config()
        )
        active_agent_name = getattr(self.agent, "agent_name", "main")
        return {
            "status": status,
            "busy": busy,
            "round": current_round,
            "active_session_id": session_id,
            "agent_name": active_agent_name,
            "agent_display_name": self.profile_store.get_display_name(active_agent_name),
            "model": self.agent.model,
            "reasoning_level": self.agent.reasoning_level,
            "history_length": len(self.agent.messages),
            "last_stats": dict(self.agent.last_stats),
            "api_configured": len(missing_config) == 0,
            "missing_config": missing_config,
        }

    def get_sessions_payload(self) -> dict[str, Any]:
        return {
            "type": "sessions",
            "active_session_id": self.get_active_session_id(),
            "sessions": self.store.list_sessions(),
        }

    def get_history_payload(self) -> dict[str, Any]:
        return {
            "type": "history",
            "session_id": self.get_active_session_id(),
            "messages": build_display_history(self.agent.messages),
        }

    def get_tasks_payload(self) -> dict[str, Any]:
        return {
            "type": "tasks",
            "tasks": self.task_manager.list_tasks_with_details(),
        }

    def get_agents_payload(self) -> dict[str, Any]:
        active_name = getattr(self.agent, "agent_name", "main")
        return {
            "type": "agents",
            "active_agent": active_name,
            "agents": self.profile_store.list_profiles(active_name=active_name),
            "tools": get_tools_info(DANGEROUS_TOOLS),
        }

    def get_settings_payload(self) -> dict[str, Any]:
        raw_api_key = getattr(self.agent, "api_key", None)
        if raw_api_key is None:
            raw_api_key = config.API_KEY
        missing_config = (
            self.agent.get_missing_config()
            if hasattr(self.agent, "get_missing_config")
            else config.get_missing_config()
        )
        return {
            "type": "settings",
            "settings": {
                "model": self.agent.model,
                "reasoning_level": self.agent.reasoning_level,
                "temperature": float(getattr(self.agent, "temperature", config.TEMPERATURE)),
                "max_tool_rounds": int(getattr(self.agent, "max_tool_rounds", config.MAX_TOOL_ROUNDS)),
                "max_history_turns": int(getattr(self.agent, "max_history_turns", config.MAX_HISTORY_TURNS)),
                "workspace": str(self.agent.workspace),
                "api_url": mask_api_url(getattr(self.agent, "api_url", None) or config.API_URL),
                "api_key_configured": config.is_configured_api_key(raw_api_key),
                "api_key_masked": mask_api_key(raw_api_key),
                "api_configured": len(missing_config) == 0,
                "missing_config": missing_config,
                "env_file": str(self.env_file),
            },
        }

    def get_council_personas_payload(self) -> dict[str, Any]:
        return {
            "type": "council_personas",
            "default_model": self.agent.model,
            "personas": self.council_store.list_personas(),
        }

    def get_councils_payload(self) -> dict[str, Any]:
        return {
            "type": "councils",
            "running_council_id": self.council_runner.running_council_id,
            "councils": self.council_store.list_councils(),
        }

    def get_podcasts_payload(self) -> dict[str, Any]:
        return {
            "type": "podcasts",
            "running_podcast_id": self.podcast_runner.running_podcast_id,
            "podcasts": self.podcast_store.list_podcasts(),
        }

    def get_memories_payload(
        self,
        *,
        scope: str | None = None,
        category: str | None = None,
        status: str | None = "active",
        pinned: bool | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        active_name = getattr(self.agent, "agent_name", "main")
        agent_scopes = [
            f"agent:{profile['name']}"
            for profile in self.profile_store.list_profiles(active_name=active_name)
        ]
        return {
            "type": "memories",
            "items": self.memory_store.list(
                scope=scope,
                category=category,
                status=status,
                pinned=pinned,
                limit=limit,
            ),
            "scopes": ["global", *agent_scopes],
            "categories": sorted(VALID_MEMORY_CATEGORIES),
            "active_agent": active_name,
        }

    def _on_council_event(self, event: dict[str, Any]) -> None:
        loop = self._loop
        queue = self._event_queue
        if loop is None or queue is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
            if event.get("type") in {"council_started", "council_done"}:
                loop.call_soon_threadsafe(queue.put_nowait, self.get_councils_payload())
        except RuntimeError:
            pass

    def _on_podcast_event(self, event: dict[str, Any]) -> None:
        loop = self._loop
        queue = self._event_queue
        if loop is None or queue is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
            if event.get("type") in {"podcast_started", "podcast_done", "podcast_error"}:
                loop.call_soon_threadsafe(queue.put_nowait, self.get_podcasts_payload())
        except RuntimeError:
            pass

    def _on_task_event(self, event: dict[str, Any]) -> None:
        loop = self._loop
        queue = self._event_queue
        if loop is None or queue is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
        except RuntimeError:
            pass

    def _confirm_action(self, payload: dict[str, Any]) -> bool:
        """Pause the agent worker thread until UI responds or turn is cancelled."""
        confirm_id = str(payload["confirm_id"])
        waiter = threading.Event()
        holder: dict[str, Any] = {"allowed": False, "payload": payload}
        with self._state_lock:
            self._pending_confirms[confirm_id] = (waiter, holder)
        try:
            waiter.wait()
            return bool(holder["allowed"])
        finally:
            with self._state_lock:
                self._pending_confirms.pop(confirm_id, None)

    def resolve_confirm(self, confirm_id: str, allowed: bool) -> bool:
        with self._state_lock:
            entry = self._pending_confirms.get(confirm_id)
            if entry is None:
                return False
            waiter, holder = entry
            holder["allowed"] = allowed
            waiter.set()
            return True

    def resolve_all_confirms(self, allowed: bool) -> None:
        with self._state_lock:
            entries = list(self._pending_confirms.values())
        for waiter, holder in entries:
            holder["allowed"] = allowed
            waiter.set()

    def _on_agent_event(self, event: dict[str, Any]) -> None:
        """Called synchronously from the agent worker thread to track state and queue broadcast."""
        if event.get("type") == "status":
            with self._state_lock:
                self._status = str(event.get("state") or "idle")
                self._current_round = event.get("round")

        loop = self._loop
        queue = self._event_queue
        if loop is None or queue is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
        except RuntimeError:
            pass

    async def _broadcast_loop(self) -> None:
        assert self._event_queue is not None
        while True:
            event = await self._event_queue.get()
            if event is None:
                break
            await self._broadcast(event)

    async def enqueue_broadcast(self, payload: dict[str, Any]) -> None:
        if self._event_queue is not None:
            await self._event_queue.put(payload)
        else:
            await self._broadcast(payload)

    async def _broadcast(self, payload: dict[str, Any]) -> None:
        stale: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self._clients.discard(ws)

    async def send_error(self, ws: WebSocket, message: str, stage: str = "server") -> None:
        await ws.send_json({"type": "error", "stage": stage, "error": message})

    def start_chat_turn(
        self,
        *,
        text: str,
        detailed: bool,
        images: list[str] | None = None,
    ) -> bool:
        """Atomically mark agent busy and launch a background chat turn; returns False if already busy."""
        with self._state_lock:
            if self._is_busy:
                return False
            self._is_busy = True
            self._status = "thinking"
            self._current_round = 1
            session_id = self._active_session_id
        self._chat_task = asyncio.create_task(self._run_chat(text, detailed, session_id, images))
        return True

    def start_council_run(
        self,
        *,
        question: str,
        persona_ids: list[str],
        moderator_id: str | None,
    ) -> bool:
        """Validate participants and launch a background AI Council run; returns False if already running."""
        if self.council_runner.is_running or (self._council_task is not None and not self._council_task.done()):
            return False
        self.council_runner.prepare_participants(persona_ids, moderator_id)
        self._council_task = asyncio.create_task(self._run_council(question, persona_ids, moderator_id))
        return True

    def start_podcast_run(
        self,
        *,
        topic: str,
        upload_ids: list[str],
        duration_preset: str,
        style: str,
        language: str,
        host_a: dict[str, Any],
        host_b: dict[str, Any],
        fact_check: bool = True,
    ) -> bool:
        """Validate inputs and launch a background podcast generation run; returns False if already running."""
        if self.podcast_runner.is_running or (self._podcast_task is not None and not self._podcast_task.done()):
            return False
        self.podcast_runner.validate_request(
            topic=topic,
            upload_ids=upload_ids,
            duration_preset=duration_preset,
            style=style,
            language=language,
            host_a=host_a,
            host_b=host_b,
        )
        self._podcast_task = asyncio.create_task(
            self._run_podcast(
                topic=topic,
                upload_ids=upload_ids,
                duration_preset=duration_preset,
                style=style,
                language=language,
                host_a=host_a,
                host_b=host_b,
                fact_check=fact_check,
            )
        )
        return True

    async def _run_chat(
        self,
        text: str,
        detailed: bool,
        session_id: str,
        images: list[str] | None = None,
    ) -> None:
        succeeded = False
        try:
            if images:
                await asyncio.to_thread(self.agent.chat, text, detailed, images)
            else:
                await asyncio.to_thread(self.agent.chat, text, detailed)
            succeeded = True
        except AgentCancelledError:
            pass
        except Exception as exc:
            log.exception("Agent chat execution failed")
            with self._state_lock:
                already_idle = self._status == "idle"
            if not already_idle:
                self._on_agent_event({"type": "error", "stage": "server", "error": str(exc)})
                self._on_agent_event({"type": "status", "state": "idle"})
        finally:
            if succeeded:
                self.store.save_messages(session_id, list(self.agent.messages))
                self.store.update_summary(session_id, getattr(self.agent, "session_summary", ""))
            with self._state_lock:
                self._is_busy = False
                self._status = "idle"
                self._current_round = None
            self._chat_task = None
            if succeeded:
                await self.enqueue_broadcast(self.get_sessions_payload())

    async def _run_council(
        self,
        question: str,
        persona_ids: list[str],
        moderator_id: str | None,
    ) -> None:
        try:
            await asyncio.to_thread(
                self.council_runner.run,
                question=question,
                persona_ids=persona_ids,
                moderator_id=moderator_id,
            )
        except CouncilCancelledError:
            pass
        except Exception as exc:
            log.exception("Council execution failed")
            await self.enqueue_broadcast({"type": "council_error", "council_id": None, "error": str(exc)})
            await self.enqueue_broadcast(self.get_councils_payload())
        finally:
            self._council_task = None

    async def _run_podcast(
        self,
        *,
        topic: str,
        upload_ids: list[str],
        duration_preset: str,
        style: str,
        language: str,
        host_a: dict[str, Any],
        host_b: dict[str, Any],
        fact_check: bool,
    ) -> None:
        try:
            await asyncio.to_thread(
                self.podcast_runner.run,
                topic=topic,
                upload_ids=upload_ids,
                duration_preset=duration_preset,
                style=style,
                language=language,
                host_a=host_a,
                host_b=host_b,
                fact_check=fact_check,
            )
        except PodcastCancelledError:
            pass
        except Exception as exc:
            log.exception("Podcast execution failed")
            if not self.podcast_runner.running_podcast_id:
                await self.enqueue_broadcast(self.get_podcasts_payload())
        finally:
            self._podcast_task = None

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)
        await ws.send_json({"type": "state", **self.get_state()})
        await ws.send_json(self.get_sessions_payload())
        await ws.send_json(self.get_history_payload())
        await ws.send_json(self.get_tasks_payload())

        with self._state_lock:
            pending_payloads = [holder["payload"] for _, holder in self._pending_confirms.values()]
        for payload in pending_payloads:
            await ws.send_json({"type": "confirm_request", **payload})

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def handle_message(self, ws: WebSocket, raw_text: str) -> None:
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError:
            await self.send_error(ws, "Invalid JSON payload", stage="protocol")
            return

        if not isinstance(data, dict):
            await self.send_error(ws, "Message must be a JSON object", stage="protocol")
            return

        cmd = data.get("type")
        handler = COMMAND_HANDLERS.get(cmd) if isinstance(cmd, str) else None
        if handler is None:
            await self.send_error(ws, f"Unknown command type: {cmd!r}", stage="protocol")
            return

        await handler(self, ws, data)
