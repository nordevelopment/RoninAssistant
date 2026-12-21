"""FastAPI + WebSocket HTTP entrypoint serving the RoninAgent UI and AgentBridge."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import mimetypes
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.types import Scope

# Ensure ES modules and stylesheets get strict MIME types even when Windows registry overrides them.
mimetypes.init()
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")

from bridge import AgentBridge
from bridge.podcast_routes import router as podcast_router
from core.agent import MainAgent
from core.council_store import CouncilStore
from core.memory import MemoryStore
from core.podcast_store import PodcastStore
from core.storage import ChatStore
from core.tts import TTSCatalog

BASE_DIR = Path(__file__).resolve().parent
UI_DIR = BASE_DIR / "ui"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
WS_MAX_MESSAGE_SIZE = 24 * 1024 * 1024
WS_PROTOCOL = "websockets-sansio"
GRACEFUL_SHUTDOWN_TIMEOUT = 2
# uvicorn import string resolving to create_event_loop (uvicorn>=0.36 treats custom `loop` as a factory).
EVENT_LOOP_FACTORY = "server:create_event_loop"


def create_event_loop() -> asyncio.AbstractEventLoop:
    """Selector loop on every platform; uvicorn would pick ProactorEventLoop on Windows.

    Proactor's _call_connection_lost calls sock.shutdown() on sockets already reset by the peer
    (WebView2 aborting media Range requests, page reloads). The resulting WinError 10054 escapes
    before sock.close() and Server._detach(), leaking the handle and leaving Server.wait_closed()
    pending forever, so uvicorn never reaches lifespan shutdown. Selector transports close without
    shutdown(). Trade-offs are irrelevant here: no asyncio subprocesses, localhost-only sockets.
    """
    return asyncio.SelectorEventLoop()


class RevalidatingStaticFiles(StaticFiles):
    """Serve UI assets with Cache-Control: no-cache so HTML partials and ES modules never desync."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


class ThemePreferenceRequest(BaseModel):
    theme: Literal["dark", "light"]


def _render_index_html(theme: str) -> str:
    safe_theme = theme if theme in ("dark", "light") else "dark"
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    return html.replace('data-theme="dark"', f'data-theme="{safe_theme}"', 1)


def create_app(
    agent: MainAgent | None = None,
    agent_factory: Callable[[], MainAgent] | None = None,
    store: ChatStore | None = None,
    db_path: Path | None = None,
    task_agent_factory: Callable[[], MainAgent] | None = None,
    agents_dir: Path | None = None,
    council_store: CouncilStore | None = None,
    memory_store: MemoryStore | None = None,
    memory_db_path: Path | None = None,
    podcast_store: PodcastStore | None = None,
    podcasts_dir: Path | None = None,
    tts_catalog: TTSCatalog | None = None,
    env_file: Path | None = None,
) -> FastAPI:
    """Create the FastAPI application with WebSocket, UI static hosting, and health endpoints."""

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        active_agent = (
            agent
            if agent is not None
            else (agent_factory() if agent_factory else MainAgent(allow_missing_config=True))
        )
        bridge = AgentBridge(
            active_agent,
            store=store,
            db_path=db_path,
            task_agent_factory=task_agent_factory,
            agents_dir=agents_dir,
            council_store=council_store,
            memory_store=memory_store,
            memory_db_path=memory_db_path,
            podcast_store=podcast_store,
            podcasts_dir=podcasts_dir,
            tts_catalog=tts_catalog,
            env_file=env_file,
        )
        await bridge.start()
        application.state.bridge = bridge
        try:
            yield
        finally:
            await bridge.stop()

    application = FastAPI(title="PyAIAgent Bridge", lifespan=lifespan)
    application.include_router(podcast_router)

    if UI_DIR.is_dir():
        application.mount("/static", RevalidatingStaticFiles(directory=str(UI_DIR)), name="static")

    @application.get("/")
    async def index() -> HTMLResponse:
        bridge: AgentBridge | None = getattr(application.state, "bridge", None)
        theme = bridge.get_theme() if bridge is not None else "dark"
        return HTMLResponse(
            content=_render_index_html(theme),
            headers={"Cache-Control": "no-cache"},
        )

    @application.get("/api/theme")
    async def get_theme() -> dict[str, str]:
        bridge: AgentBridge | None = getattr(application.state, "bridge", None)
        if bridge is None:
            raise HTTPException(status_code=503, detail="Bridge is not initialized")
        return {"theme": bridge.get_theme()}

    @application.put("/api/theme")
    async def put_theme(payload: ThemePreferenceRequest) -> dict[str, str]:
        bridge: AgentBridge | None = getattr(application.state, "bridge", None)
        if bridge is None:
            raise HTTPException(status_code=503, detail="Bridge is not initialized")
        theme = bridge.set_theme(payload.theme)
        await bridge.enqueue_broadcast({"type": "theme", "theme": theme})
        return {"theme": theme}

    @application.get("/health")
    async def health() -> dict[str, Any]:
        bridge: AgentBridge = application.state.bridge
        return {"ok": True, **bridge.get_state()}

    @application.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        bridge: AgentBridge = application.state.bridge
        try:
            await bridge.connect(ws)
            while True:
                raw_text = await ws.receive_text()
                await bridge.handle_message(ws, raw_text)
        except WebSocketDisconnect:
            pass
        finally:
            bridge.disconnect(ws)

    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "server:app",
        host=DEFAULT_HOST,
        port=DEFAULT_PORT,
        reload=False,
        loop=EVENT_LOOP_FACTORY,
        ws=WS_PROTOCOL,
        ws_max_size=WS_MAX_MESSAGE_SIZE,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_TIMEOUT,
    )
