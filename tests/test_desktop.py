import asyncio
import ctypes
from ctypes import wintypes
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from ui import desktop


class DesktopTests(unittest.TestCase):
    def test_is_server_running_and_embedded_lifecycle(self) -> None:
        # Pick an ephemeral free port by binding momentarily
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]

        self.assertFalse(desktop.is_server_running("127.0.0.1", port, timeout=0.2))

        with tempfile.TemporaryDirectory() as tmp:
            import server
            from core.agent import MainAgent

            with patch("core.agent.OpenAI"):
                test_agent = MainAgent(workspace=Path(tmp))
            test_app = server.create_app(agent=test_agent, db_path=Path(tmp) / "desktop.db")

            with patch.object(server, "app", test_app):
                uv_server, thread = desktop.ensure_server_started("127.0.0.1", port, startup_timeout=5.0)
                try:
                    self.assertIsNotNone(uv_server)
                    self.assertEqual(uv_server.config.loop, server.EVENT_LOOP_FACTORY)
                    self.assertEqual(uv_server.config.ws, server.WS_PROTOCOL)
                    self.assertEqual(uv_server.config.timeout_graceful_shutdown, server.GRACEFUL_SHUTDOWN_TIMEOUT)
                    self.assertIsInstance(test_app.state.bridge._loop, asyncio.SelectorEventLoop)
                    self.assertTrue(desktop.is_server_running("127.0.0.1", port))
                    # Calling again while already running reuses the active server
                    reused_server, reused_thread = desktop.ensure_server_started("127.0.0.1", port)
                    self.assertIsNone(reused_server)
                    self.assertIsNone(reused_thread)
                finally:
                    desktop.stop_embedded_server(uv_server, thread)

        self.assertFalse(desktop.is_server_running("127.0.0.1", port, timeout=0.2))

    def test_desktop_widget_toggle_hide_on_close_and_quit(self) -> None:
        app = desktop.DesktopWidgetApp(host="127.0.0.1", port=8765)
        fake_window = Mock()
        fake_tray = Mock()
        app.window = fake_window
        app.tray = fake_tray

        # Closing while not quitting hides to tray instead of closing window
        self.assertFalse(app._on_closing())
        fake_window.hide.assert_called_once()
        self.assertFalse(app._visible)

        # Toggle brings window back
        app.toggle_window()
        fake_window.show.assert_called_once()
        fake_window.restore.assert_called_once()
        self.assertTrue(app._visible)

        # Toggle again hides it
        app.toggle_window()
        self.assertEqual(fake_window.hide.call_count, 2)
        self.assertFalse(app._visible)

        # Quit stops tray, destroys window, and allows closing event
        app.quit_app()
        fake_tray.stop.assert_called_once()
        fake_window.destroy.assert_called_once()
        self.assertTrue(app._on_closing())

    def test_quit_app_destroys_window_even_when_tray_stop_raises(self) -> None:
        app = desktop.DesktopWidgetApp(host="127.0.0.1", port=8765)
        fake_window = Mock()
        fake_tray = Mock()
        fake_tray.stop.side_effect = RuntimeError("tray stop failure")
        app.window = fake_window
        app.tray = fake_tray

        with self.assertRaises(RuntimeError):
            app.quit_app()

        fake_window.destroy.assert_called_once()
        self.assertTrue(app._on_closing())

    def test_visibility_sync_on_minimize_restore_and_foreground_focus(self) -> None:
        app = desktop.DesktopWidgetApp(host="127.0.0.1", port=8765)
        fake_window = Mock()
        fake_window.native = None
        fake_window.title = None
        app.window = fake_window

        # Minimizing marks window as not visible, so next toggle shows & restores instead of hiding
        app._on_minimized()
        self.assertFalse(app._visible)
        app.toggle_window()
        fake_window.show.assert_called_once()
        fake_window.restore.assert_called_once()
        fake_window.hide.assert_not_called()
        self.assertTrue(app._visible)

        # Minimize then restore via taskbar keeps _visible in sync so next toggle hides
        app._on_minimized()
        self.assertFalse(app._visible)
        app._on_restored()
        self.assertTrue(app._visible)
        app.toggle_window()
        fake_window.hide.assert_called_once()
        self.assertFalse(app._visible)

        # Late async restored event while hidden to tray must not flip _visible back to True
        app._on_restored()
        self.assertFalse(app._visible)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only foreground focus test")
    def test_toggle_window_shows_and_focuses_via_win32_handle(self) -> None:
        app = desktop.DesktopWidgetApp(host="127.0.0.1", port=8765)
        fake_window = Mock()
        fake_window.native.Handle.ToInt64.return_value = 0x12345678
        app.window = fake_window

        with (
            patch("ui.win_tray.is_window_visible_on_screen", return_value=False) as mock_vis,
            patch("ui.win_tray.bring_window_to_foreground", return_value=True) as mock_focus,
        ):
            app.toggle_window()

        mock_vis.assert_called_once_with(0x12345678)
        fake_window.show.assert_called_once()
        fake_window.restore.assert_called_once()
        mock_focus.assert_called_once_with(0x12345678)
        self.assertTrue(app._visible)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only tray test")
    def test_win_tray_isolated_dlls_and_64bit_signatures(self) -> None:
        from ui.win_tray import LRESULT, WinTrayController

        tray = WinTrayController(
            tooltip="RoninAgent Signatures Test",
            on_toggle=lambda: None,
            on_exit=lambda: None,
        )

        self.assertIsNot(tray._user32, ctypes.windll.user32)
        self.assertIsNot(tray._shell32, ctypes.windll.shell32)
        self.assertIsNot(tray._kernel32, ctypes.windll.kernel32)

        expected_user32 = {
            "DefWindowProcW": LRESULT,
            "RegisterClassW": wintypes.ATOM,
            "UnregisterClassW": wintypes.BOOL,
            "CreateWindowExW": wintypes.HWND,
            "DestroyWindow": wintypes.BOOL,
            "LoadImageW": wintypes.HICON,
            "DestroyIcon": wintypes.BOOL,
            "CreatePopupMenu": wintypes.HMENU,
            "AppendMenuW": wintypes.BOOL,
            "TrackPopupMenu": wintypes.BOOL,
            "DestroyMenu": wintypes.BOOL,
            "GetCursorPos": wintypes.BOOL,
            "SetForegroundWindow": wintypes.BOOL,
            "PostMessageW": wintypes.BOOL,
            "PostQuitMessage": None,
            "RegisterHotKey": wintypes.BOOL,
            "UnregisterHotKey": wintypes.BOOL,
            "GetMessageW": wintypes.BOOL,
            "TranslateMessage": wintypes.BOOL,
            "DispatchMessageW": LRESULT,
            "RegisterWindowMessageW": wintypes.UINT,
        }
        for func_name, restype in expected_user32.items():
            fn = getattr(tray._user32, func_name)
            self.assertIsNotNone(fn.argtypes, f"user32.{func_name} missing argtypes")
            self.assertEqual(fn.restype, restype, f"user32.{func_name} wrong restype")

        self.assertIsNotNone(tray._kernel32.GetModuleHandleW.argtypes)
        self.assertEqual(tray._kernel32.GetModuleHandleW.restype, wintypes.HMODULE)
        self.assertIsNotNone(tray._shell32.Shell_NotifyIconW.argtypes)
        self.assertEqual(tray._shell32.Shell_NotifyIconW.restype, wintypes.BOOL)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only tray test")
    def test_win_tray_controller_start_and_stop(self) -> None:
        from ui.win_tray import WinTrayController

        tray = WinTrayController(
            tooltip="RoninAgent Test",
            on_toggle=lambda: None,
            on_exit=lambda: None,
        )
        tray.start()
        try:
            self.assertIsNotNone(tray._hwnd)
            self.assertIsNotNone(tray._thread)
            self.assertTrue(tray._thread.is_alive())
        finally:
            tray.stop()
        self.assertFalse(tray._thread.is_alive())

    @unittest.skipUnless(sys.platform == "win32", "Windows-only tray test")
    def test_win_tray_exit_from_tray_thread_destroys_window_without_runtime_error(self) -> None:
        from ui.win_tray import IDM_EXIT, WM_COMMAND, WinTrayController

        app = desktop.DesktopWidgetApp(host="127.0.0.1", port=8765)
        fake_window = Mock()
        destroyed = threading.Event()
        exit_thread_ids: list[int] = []

        def on_destroy() -> None:
            exit_thread_ids.append(threading.get_ident())
            destroyed.set()

        fake_window.destroy.side_effect = on_destroy
        app.window = fake_window

        tray = WinTrayController(
            tooltip="RoninAgent Exit Test",
            on_toggle=app.toggle_window,
            on_exit=app.quit_app,
        )
        app.tray = tray
        tray.start()
        try:
            self.assertIsNotNone(tray._hwnd)
            self.assertIsNotNone(tray._thread)
            tray_thread_id = tray._thread.ident

            with self.assertNoLogs("pyaiagent.tray", level="ERROR"):
                tray._user32.PostMessageW(tray._hwnd, WM_COMMAND, IDM_EXIT, 0)
                self.assertTrue(destroyed.wait(timeout=3.0), "win.destroy() was not called on tray exit")
                tray._thread.join(timeout=3.0)

            self.assertEqual(exit_thread_ids, [tray_thread_id])
            fake_window.destroy.assert_called_once()
            self.assertFalse(tray._thread.is_alive())
        finally:
            # Second stop() from main thread (matching DesktopWidgetApp.run finally) must be idempotent
            tray.stop()

    def test_window_geometry_persistence_and_maximized_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "window_state.json"

            # Missing file falls back to defaults
            default_geom = desktop.load_window_geometry(state_path)
            self.assertEqual(default_geom.width, desktop.DEFAULT_WINDOW_WIDTH)
            self.assertEqual(default_geom.height, desktop.DEFAULT_WINDOW_HEIGHT)
            self.assertFalse(default_geom.maximized)

            # Corrupt file falls back cleanly without crashing
            state_path.write_text("{broken json", encoding="utf-8")
            corrupt_geom = desktop.load_window_geometry(state_path)
            self.assertEqual(corrupt_geom.width, desktop.DEFAULT_WINDOW_WIDTH)

            app = desktop.DesktopWidgetApp(host="127.0.0.1", port=8765, state_path=state_path)
            app._on_resized(1280, 820)
            app._on_moved(120, 90)
            app._on_maximized()
            # Maximized resize/move must not overwrite saved normal dimensions
            app._on_resized(1920, 1080)
            app._on_moved(0, 0)
            app._persist_geometry()

            with patch("ui.win_tray.clamp_window_bounds_to_monitor", side_effect=lambda x, y, w, h, *_: (x, y, w, h)):
                reloaded = desktop.load_window_geometry(state_path)
            self.assertEqual(reloaded.width, 1280)
            self.assertEqual(reloaded.height, 820)
            self.assertEqual(reloaded.x, 120)
            self.assertEqual(reloaded.y, 90)
            self.assertTrue(reloaded.maximized)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only DWM and icon test")
    def test_dark_chrome_isolated_dwm_and_hires_icon(self) -> None:
        from ui.win_tray import _get_dwm_api, create_app_icon_file

        dwmapi = _get_dwm_api()
        self.assertIsNot(dwmapi, ctypes.windll.dwmapi)
        self.assertIsNotNone(dwmapi.DwmSetWindowAttribute.argtypes)
        self.assertEqual(dwmapi.DwmSetWindowAttribute.restype, ctypes.c_long)

        app = desktop.DesktopWidgetApp(host="127.0.0.1", port=8765)
        fake_window = Mock()
        fake_window.native.Handle.ToInt64.return_value = 0x22334455
        app.window = fake_window

        with patch("ui.win_tray.apply_dark_window_chrome", return_value=True) as mock_chrome:
            app._on_shown()
        mock_chrome.assert_called_once_with(0x22334455)

        icon_path = create_app_icon_file(prefix="ronin_test_")
        try:
            self.assertTrue(icon_path.is_file())
            self.assertGreater(icon_path.stat().st_size, 500)
        finally:
            icon_path.unlink(missing_ok=True)

    def test_enable_webview_context_menu_direct_and_invoked(self) -> None:
        # Missing native webview returns False safely
        empty_window = Mock()
        empty_window.native = None
        self.assertFalse(desktop._enable_webview_context_menu(empty_window))

        # Direct UI thread path (InvokeRequired is False)
        direct_window = Mock()
        direct_ctrl = direct_window.native.webview
        direct_ctrl.InvokeRequired = False
        direct_ctrl.CoreWebView2.Settings.AreDefaultContextMenusEnabled = False
        self.assertTrue(desktop._enable_webview_context_menu(direct_window))
        self.assertTrue(direct_ctrl.CoreWebView2.Settings.AreDefaultContextMenusEnabled)

        # Background thread path (InvokeRequired is True -> marshals via Invoke)
        bg_window = Mock()
        bg_ctrl = bg_window.native.webview
        bg_ctrl.InvokeRequired = True
        bg_ctrl.CoreWebView2.Settings.AreDefaultContextMenusEnabled = False
        bg_ctrl.Invoke.side_effect = lambda delegate: delegate()
        self.assertTrue(desktop._enable_webview_context_menu(bg_window))
        bg_ctrl.Invoke.assert_called_once()
        self.assertTrue(bg_ctrl.CoreWebView2.Settings.AreDefaultContextMenusEnabled)

    def test_run_enables_text_select_and_binds_loaded_handler(self) -> None:
        class _FakeEvent:
            def __init__(self) -> None:
                self.handlers: list[object] = []

            def __iadd__(self, handler: object) -> "_FakeEvent":
                self.handlers.append(handler)
                return self

        class _FakeEvents:
            def __init__(self) -> None:
                for name in (
                    "before_show",
                    "closing",
                    "minimized",
                    "restored",
                    "maximized",
                    "shown",
                    "loaded",
                    "resized",
                    "moved",
                ):
                    setattr(self, name, _FakeEvent())

        with tempfile.TemporaryDirectory() as tmp:
            app = desktop.DesktopWidgetApp(
                host="127.0.0.1",
                port=8765,
                state_path=Path(tmp) / "window_state.json",
            )
            fake_window = Mock()
            fake_window.events = _FakeEvents()
            fake_icon = Path(tmp) / "fake.ico"
            fake_icon.write_bytes(b"ico")
            with (
                patch.object(desktop, "ensure_server_started", return_value=(None, None)),
                patch.object(desktop, "stop_embedded_server"),
                patch.object(desktop.webview, "create_window", return_value=fake_window) as mock_create,
                patch.object(desktop.webview, "start") as mock_start,
                patch("ui.win_tray.create_app_icon_file", return_value=fake_icon),
                patch("ui.win_tray.WinTrayController"),
            ):
                app.run()

            mock_create.assert_called_once()
            self.assertTrue(mock_create.call_args.kwargs.get("text_select"))
            self.assertIn(app._on_loaded, fake_window.events.loaded.handlers)
            mock_start.assert_called_once()
            self.assertNotIn("storage_path", mock_start.call_args.kwargs)
            self.assertNotIn("private_mode", mock_start.call_args.kwargs)
            self.assertFalse(hasattr(desktop, "WEBVIEW_STORAGE_DIR"))


if __name__ == "__main__":
    unittest.main()

