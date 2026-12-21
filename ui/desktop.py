"""Desktop application launcher using pywebview, background FastAPI server, tray icon, and hotkey."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING
import urllib.error
import urllib.request

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import uvicorn
import webview

import config
from paths import ensure_user_data_layout
import server

if TYPE_CHECKING:
    from ui.win_tray import WinTrayController

log = logging.getLogger("pyaiagent.desktop")

DEFAULT_WINDOW_WIDTH = 1120
DEFAULT_WINDOW_HEIGHT = 760
MIN_WINDOW_WIDTH = 680
MIN_WINDOW_HEIGHT = 520
APP_BACKGROUND_COLOR = "#0b0e14"
WINDOW_STATE_PATH = config.WINDOW_STATE_PATH
# Exceeds uvicorn graceful shutdown (2s) + bridge.stop() task/broadcaster budget (4s) so SQLite closes cleanly.
EMBEDDED_SERVER_STOP_TIMEOUT = 8.0


@dataclass
class WindowGeometry:
    width: int = DEFAULT_WINDOW_WIDTH
    height: int = DEFAULT_WINDOW_HEIGHT
    x: int | None = None
    y: int | None = None
    maximized: bool = False


def load_window_geometry(state_path: Path) -> WindowGeometry:
    """Load persisted window geometry from disk, clamping coordinates on Windows."""
    geom = WindowGeometry()
    if not state_path.is_file():
        return geom
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return geom
    if not isinstance(raw, dict):
        return geom

    width = raw.get("width")
    height = raw.get("height")
    x = raw.get("x")
    y = raw.get("y")
    maximized = bool(raw.get("maximized", False))

    if isinstance(width, int) and width >= MIN_WINDOW_WIDTH:
        geom.width = width
    if isinstance(height, int) and height >= MIN_WINDOW_HEIGHT:
        geom.height = height
    if isinstance(x, int) and isinstance(y, int):
        if sys.platform == "win32":
            from ui.win_tray import clamp_window_bounds_to_monitor

            cx, cy, cw, ch = clamp_window_bounds_to_monitor(
                x, y, geom.width, geom.height, MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT
            )
            geom.x, geom.y, geom.width, geom.height = cx, cy, cw, ch
        else:
            geom.x, geom.y = x, y
    geom.maximized = maximized
    return geom


def save_window_geometry(state_path: Path, geom: WindowGeometry) -> None:
    """Persist window geometry atomically without crashing on filesystem issues."""
    payload = {
        "width": max(int(geom.width), MIN_WINDOW_WIDTH),
        "height": max(int(geom.height), MIN_WINDOW_HEIGHT),
        "x": geom.x,
        "y": geom.y,
        "maximized": bool(geom.maximized),
    }
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = state_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp_path.replace(state_path)
    except OSError:
        log.debug("Could not persist window geometry to %s", state_path, exc_info=True)


def _extract_window_hwnd(window: webview.Window) -> int | None:
    """Resolve the Win32 HWND for a pywebview window via its native handle or title."""
    native = getattr(window, "native", None)
    handle = getattr(native, "Handle", None)
    if handle is not None:
        for method_name in ("ToInt64", "ToInt32"):
            getter = getattr(handle, method_name, None)
            if callable(getter):
                try:
                    value = int(getter())
                    if value:
                        return value
                except (TypeError, ValueError, OSError):
                    pass
        try:
            value = int(handle)
            if value:
                return value
        except (TypeError, ValueError):
            pass

    title = getattr(window, "title", None)
    if isinstance(title, str) and title:
        from ui.win_tray import find_window_by_title

        return find_window_by_title(title)
    return None


def _enable_webview_context_menu(window: webview.Window) -> bool:
    """Enable native WebView2 right-click context menu (Copy/Paste) without enabling DevTools."""
    native = getattr(window, "native", None)
    webview_ctrl = getattr(native, "webview", None)
    if webview_ctrl is None:
        return False

    def _apply() -> bool:
        core = getattr(webview_ctrl, "CoreWebView2", None)
        settings = getattr(core, "Settings", None)
        if settings is None:
            return False
        settings.AreDefaultContextMenusEnabled = True
        return True

    try:
        if getattr(webview_ctrl, "InvokeRequired", False) is True:
            invoke = getattr(webview_ctrl, "Invoke", None)
            if not callable(invoke):
                return False
            applied = False

            def _run_on_ui_thread() -> None:
                nonlocal applied
                applied = _apply()

            try:
                import clr  # noqa: F401
                from System import Action

                invoke(Action(_run_on_ui_thread))
            except (ImportError, RuntimeError):
                invoke(_run_on_ui_thread)
            return applied
        return _apply()
    except Exception:
        log.debug("Could not enable WebView2 context menu", exc_info=True)
        return False


def is_server_running(host: str, port: int, timeout: float = 0.5) -> bool:
    """Check whether the RoninAgent bridge server is already responding on host:port."""
    url = f"http://{host}:{port}/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def ensure_server_started(
    host: str = server.DEFAULT_HOST,
    port: int = server.DEFAULT_PORT,
    startup_timeout: float = 10.0,
) -> tuple[uvicorn.Server | None, threading.Thread | None]:
    """Start uvicorn in a background daemon thread if the port is not already serving."""
    if is_server_running(host, port):
        log.info("Reusing running server on http://%s:%d", host, port)
        return None, None

    uv_kwargs: dict[str, object] = {}
    if sys.stderr is None or sys.stdout is None:
        # pythonw.exe has no console streams; uvicorn's default colorized formatter calls isatty() on stderr.
        uv_kwargs["log_config"] = None

    uv_config = uvicorn.Config(
        server.app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
        loop=server.EVENT_LOOP_FACTORY,
        ws=server.WS_PROTOCOL,
        ws_max_size=server.WS_MAX_MESSAGE_SIZE,
        timeout_graceful_shutdown=server.GRACEFUL_SHUTDOWN_TIMEOUT,
        **uv_kwargs,
    )
    uv_server = uvicorn.Server(uv_config)
    thread = threading.Thread(target=uv_server.run, name="UvicornBridge", daemon=True)
    thread.start()

    deadline = time.monotonic() + startup_timeout
    while time.monotonic() < deadline:
        if is_server_running(host, port, timeout=0.3):
            return uv_server, thread
        if not thread.is_alive():
            break
        time.sleep(0.1)

    uv_server.should_exit = True
    raise RuntimeError(f"Failed to start PyAIAgent server on http://{host}:{port} within {startup_timeout}s")


def stop_embedded_server(
    uv_server: uvicorn.Server | None,
    thread: threading.Thread | None,
) -> None:
    if uv_server is not None:
        uv_server.should_exit = True
    if thread is not None and thread.is_alive():
        thread.join(timeout=EMBEDDED_SERVER_STOP_TIMEOUT)


class DesktopWidgetApp:
    """Manages the pywebview window, dark DWM chrome, tray controller, and clean shutdown."""

    def __init__(
        self,
        host: str = server.DEFAULT_HOST,
        port: int = server.DEFAULT_PORT,
        state_path: Path | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.url = f"http://{host}:{port}/"
        self.state_path = state_path
        self.window: webview.Window | None = None
        self.tray: WinTrayController | None = None
        self._uv_server: uvicorn.Server | None = None
        self._server_thread: threading.Thread | None = None
        self._icon_path: Path | None = None
        self._geometry = WindowGeometry()
        self._visible = True
        self._minimized = False
        self._maximized = False
        self._hidden_to_tray = False
        self._quitting = False
        self._lock = threading.Lock()

    def _apply_window_chrome(self, window: webview.Window | None = None) -> None:
        if sys.platform != "win32":
            return
        target = window or self.window
        if target is None:
            return
        hwnd = _extract_window_hwnd(target)
        if not hwnd:
            return
        from ui.win_tray import apply_dark_window_chrome

        apply_dark_window_chrome(hwnd)

    def _focus_window(self, window: webview.Window, hwnd: int | None = None) -> None:
        if sys.platform != "win32":
            return
        target_hwnd = hwnd or _extract_window_hwnd(window)
        if not target_hwnd:
            return
        from ui.win_tray import bring_window_to_foreground

        bring_window_to_foreground(target_hwnd)

    def _persist_geometry(self) -> None:
        if self.state_path is None:
            return
        with self._lock:
            geom = WindowGeometry(
                width=self._geometry.width,
                height=self._geometry.height,
                x=self._geometry.x,
                y=self._geometry.y,
                maximized=self._maximized,
            )
        save_window_geometry(self.state_path, geom)

    def toggle_window(self) -> None:
        with self._lock:
            if self.window is None or self._quitting:
                return
            win = self.window
            currently_visible = self._visible and not self._minimized

        hwnd = _extract_window_hwnd(win) if sys.platform == "win32" else None
        if hwnd is not None:
            from ui.win_tray import is_window_visible_on_screen

            currently_visible = is_window_visible_on_screen(hwnd)

        if currently_visible:
            with self._lock:
                if self._quitting:
                    return
                self._visible = False
                self._minimized = False
                self._hidden_to_tray = True
            self._persist_geometry()
            win.hide()
        else:
            with self._lock:
                if self._quitting:
                    return
                self._visible = True
                self._minimized = False
                self._hidden_to_tray = False
            win.show()
            win.restore()
            self._apply_window_chrome(win)
            self._focus_window(win, hwnd)

    def quit_app(self) -> None:
        self._persist_geometry()
        with self._lock:
            if self._quitting:
                return
            self._quitting = True
            win = self.window
            tray = self.tray
        try:
            if tray is not None:
                tray.stop()
        finally:
            if win is not None:
                win.destroy()

    def _on_closing(self) -> bool:
        self._persist_geometry()
        with self._lock:
            if self._quitting:
                return True
            self._visible = False
            self._minimized = False
            self._hidden_to_tray = True
            win = self.window
        if win is not None:
            win.hide()
        return False

    def _on_minimized(self) -> None:
        with self._lock:
            if not self._quitting and not self._hidden_to_tray:
                self._minimized = True
                self._visible = False

    def _on_restored(self) -> None:
        with self._lock:
            if not self._quitting and not self._hidden_to_tray:
                self._minimized = False
                self._maximized = False
                self._visible = True
        self._apply_window_chrome()

    def _on_maximized(self) -> None:
        with self._lock:
            if not self._quitting and not self._hidden_to_tray:
                self._minimized = False
                self._maximized = True
                self._visible = True

    def _on_before_show(self) -> None:
        self._apply_window_chrome()

    def _on_shown(self) -> None:
        with self._lock:
            if not self._quitting and not self._hidden_to_tray and not self._minimized:
                self._visible = True
        self._apply_window_chrome()

    def _on_loaded(self) -> None:
        if sys.platform == "win32" and self.window is not None:
            _enable_webview_context_menu(self.window)

    def _on_resized(self, width: int, height: int) -> None:
        with self._lock:
            if self._maximized or self._minimized or self._hidden_to_tray:
                return
            if isinstance(width, int) and width >= MIN_WINDOW_WIDTH:
                self._geometry.width = width
            if isinstance(height, int) and height >= MIN_WINDOW_HEIGHT:
                self._geometry.height = height

    def _on_moved(self, x: int, y: int) -> None:
        with self._lock:
            if self._maximized or self._minimized or self._hidden_to_tray:
                return
            if isinstance(x, int) and isinstance(y, int) and x > -10000 and y > -10000:
                self._geometry.x = x
                self._geometry.y = y

    def run(self) -> None:
        if self.state_path is None:
            self.state_path = WINDOW_STATE_PATH
        self._geometry = load_window_geometry(self.state_path)
        self._maximized = self._geometry.maximized

        self._uv_server, self._server_thread = ensure_server_started(self.host, self.port)

        icon_arg: str | None = None
        if sys.platform == "win32":
            from ui.win_tray import create_app_icon_file

            try:
                self._icon_path = create_app_icon_file(prefix="ronin_win_")
                icon_arg = str(self._icon_path)
            except Exception:
                log.exception("Failed to generate desktop window icon")

        self.window = webview.create_window(
            "RoninAgent",
            self.url,
            width=self._geometry.width,
            height=self._geometry.height,
            x=self._geometry.x,
            y=self._geometry.y,
            min_size=(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT),
            maximized=self._geometry.maximized,
            background_color=APP_BACKGROUND_COLOR,
            text_select=True,
        )
        self.window.events.before_show += self._on_before_show
        self.window.events.closing += self._on_closing
        self.window.events.minimized += self._on_minimized
        self.window.events.restored += self._on_restored
        self.window.events.maximized += self._on_maximized
        self.window.events.shown += self._on_shown
        self.window.events.loaded += self._on_loaded
        self.window.events.resized += self._on_resized
        self.window.events.moved += self._on_moved

        if sys.platform == "win32":
            from ui.win_tray import WinTrayController

            self.tray = WinTrayController(
                tooltip="RoninAgent (Ctrl+Alt+Space)",
                on_toggle=self.toggle_window,
                on_exit=self.quit_app,
            )
            self.tray.start()

        try:
            # debug=True enables WebView2 DevTools (F12 / right-click -> Inspect).
            webview.start(
                icon=icon_arg,
                debug=config.DEBUG,
            )
        finally:
            self._persist_geometry()
            if self.tray is not None:
                self.tray.stop()
            if self._icon_path is not None:
                try:
                    self._icon_path.unlink(missing_ok=True)
                except OSError:
                    pass
                self._icon_path = None
            stop_embedded_server(self._uv_server, self._server_thread)


def _configure_desktop_logging() -> Path | None:
    """Route desktop logs to a rotating file so pythonw.exe never loses startup diagnostics."""
    try:
        ensure_user_data_layout(config.APP_PATHS)
        log_path = config.LOGS_DIR / "desktop.log"
        handler = RotatingFileHandler(
            log_path,
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.DEBUG if config.DEBUG else logging.INFO)
        root_logger.addHandler(handler)
        return log_path
    except OSError:
        return None


def _show_windows_message(title: str, text: str, *, flags: int = 0x10) -> int:
    """Display a native Win32 MessageBox without requiring a console window."""
    if sys.platform != "win32":
        return 0
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    return int(user32.MessageBoxW(None, text, title, flags))


def _ensure_env_template() -> Path:
    """Create a starter .env in install_root from .env.example if missing."""
    env_file = config.ENV_FILE
    if env_file.is_file():
        return env_file
    example = config.BASE_DIR / ".env.example"
    if example.is_file():
        try:
            env_file.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError:
            pass
    return env_file


def main() -> None:
    log_path = _configure_desktop_logging()
    env_file = _ensure_env_template()
    missing = config.get_missing_config()
    if missing:
        log.info(
            "Starting desktop UI with incomplete LLM config (%s); user can configure in Settings (env=%s)",
            ", ".join(missing),
            env_file,
        )

    try:
        DesktopWidgetApp().run()
    except Exception as exc:
        log.exception("Fatal error during RoninAssistant desktop startup")
        if sys.platform == "win32":
            detail = f"Не удалось запустить RoninAssistant:\n{exc}"
            if log_path is not None:
                detail += f"\n\nПодробности в логе:\n{log_path}"
            _show_windows_message("RoninAssistant - Ошибка запуска", detail, flags=0x10)
        raise


if __name__ == "__main__":
    main()
