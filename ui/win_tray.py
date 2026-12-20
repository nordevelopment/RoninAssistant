"""Lightweight Windows system tray icon and global hotkey host using Win32 API."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
from pathlib import Path
import tempfile
import threading
from typing import Callable

from PIL import Image, ImageDraw

log = logging.getLogger("pyaiagent.tray")

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_HOTKEY = 0x0312
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20

WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

SW_RESTORE = 9

NIM_ADD = 0x00000000
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20

IDM_TOGGLE = 1001
IDM_EXIT = 1002
HOTKEY_ID = 1

DWMWA_USE_IMMERSIVE_DARK_MODE_PRE20H1 = 19
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36

MONITOR_DEFAULTTONEAREST = 2

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


def create_app_icon_file(prefix: str = "ronin_icon_") -> Path:
    """Create a crisp multi-resolution RoninAgent icon in a temporary .ico file."""
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rich crimson-to-coral rounded badge with subtle top highlight.
    draw.rounded_rectangle((16, 16, 240, 240), radius=56, fill=(229, 83, 75, 255))
    draw.rounded_rectangle((22, 22, 234, 130), radius=48, fill=(242, 108, 86, 95))

    # Crisp geometric 'R' monogram.
    white = (255, 255, 255, 255)
    draw.rounded_rectangle((74, 62, 104, 194), radius=10, fill=white)
    draw.pieslice((62, 62, 184, 146), start=270, end=90, fill=white)
    draw.pieslice((96, 86, 152, 122), start=270, end=90, fill=(235, 92, 80, 255))
    draw.polygon([(112, 126), (144, 126), (186, 194), (150, 194)], fill=white)

    tmp = tempfile.NamedTemporaryFile(prefix=prefix, suffix=".ico", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    img.save(
        tmp_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128)],
    )
    return tmp_path


def _build_icon_file() -> Path:
    """Backward-compatible wrapper for tray icon generation."""
    return create_app_icon_file(prefix="ronin_tray_")


def _create_win32_apis() -> tuple[ctypes.WinDLL, ctypes.WinDLL, ctypes.WinDLL]:
    """Create isolated Win32 DLL handles with explicit 64-bit-safe argtypes/restype.

    Using dedicated WinDLL instances avoids mutating the global ctypes.windll.* singletons
    shared with pywebview.
    """
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HICON
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        ctypes.POINTER(wintypes.RECT),
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    user32.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
    user32.MonitorFromRect.restype = wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    return user32, shell32, kernel32


_WIN_APIS_LOCK = threading.Lock()
_WIN_APIS: tuple[ctypes.WinDLL, ctypes.WinDLL, ctypes.WinDLL] | None = None
_DWM_API: ctypes.WinDLL | None = None


def _get_win_apis() -> tuple[ctypes.WinDLL, ctypes.WinDLL, ctypes.WinDLL]:
    global _WIN_APIS
    if _WIN_APIS is None:
        with _WIN_APIS_LOCK:
            if _WIN_APIS is None:
                _WIN_APIS = _create_win32_apis()
    return _WIN_APIS


def _get_dwm_api() -> ctypes.WinDLL:
    global _DWM_API
    if _DWM_API is None:
        with _WIN_APIS_LOCK:
            if _DWM_API is None:
                dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
                dwmapi.DwmSetWindowAttribute.argtypes = [
                    wintypes.HWND,
                    wintypes.DWORD,
                    ctypes.c_void_p,
                    wintypes.DWORD,
                ]
                dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
                _DWM_API = dwmapi
    return _DWM_API


def _rgb_to_colorref(rgb: tuple[int, int, int]) -> int:
    r, g, b = rgb
    return (r & 0xFF) | ((g & 0xFF) << 8) | ((b & 0xFF) << 16)


def apply_dark_window_chrome(
    hwnd: int,
    *,
    caption_rgb: tuple[int, int, int] = (0x13, 0x18, 0x22),
    text_rgb: tuple[int, int, int] = (0xEE, 0xF2, 0xF7),
    border_rgb: tuple[int, int, int] = (0x25, 0x2E, 0x3F),
) -> bool:
    """Apply dark title bar and matching Win11 caption/border colors via isolated DWM API."""
    if not hwnd:
        return False
    try:
        dwmapi = _get_dwm_api()
    except OSError:
        return False

    dark_val = wintypes.DWORD(1)
    hr = dwmapi.DwmSetWindowAttribute(
        hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark_val), ctypes.sizeof(dark_val)
    )
    if hr != 0:
        hr = dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_PRE20H1, ctypes.byref(dark_val), ctypes.sizeof(dark_val)
        )

    # Windows 11+ attributes; harmlessly ignored on Windows 10.
    for attr, rgb in (
        (DWMWA_CAPTION_COLOR, caption_rgb),
        (DWMWA_TEXT_COLOR, text_rgb),
        (DWMWA_BORDER_COLOR, border_rgb),
    ):
        color_val = wintypes.DWORD(_rgb_to_colorref(rgb))
        dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(color_val), ctypes.sizeof(color_val))

    return hr == 0


def clamp_window_bounds_to_monitor(
    x: int,
    y: int,
    width: int,
    height: int,
    min_width: int = 640,
    min_height: int = 480,
) -> tuple[int, int, int, int]:
    """Clamp window rectangle to the nearest active monitor work area."""
    user32, _, _ = _get_win_apis()
    w = max(int(width), min_width)
    h = max(int(height), min_height)
    rect = wintypes.RECT(int(x), int(y), int(x) + w, int(y) + h)
    hmon = user32.MonitorFromRect(ctypes.byref(rect), MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return int(x), int(y), w, h

    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return int(x), int(y), w, h

    work = info.rcWork
    work_w = max(work.right - work.left, min_width)
    work_h = max(work.bottom - work.top, min_height)
    clamped_w = min(w, work_w)
    clamped_h = min(h, work_h)
    clamped_x = max(work.left, min(int(x), work.right - clamped_w))
    clamped_y = max(work.top, min(int(y), work.bottom - clamped_h))
    return clamped_x, clamped_y, clamped_w, clamped_h


def find_window_by_title(title: str) -> int | None:
    """Return the HWND of a top-level window matching title, or None."""
    user32, _, _ = _get_win_apis()
    hwnd = user32.FindWindowW(None, title)
    return int(hwnd) if hwnd else None


def is_window_visible_on_screen(hwnd: int) -> bool:
    """Return True if the window is visible and not minimized (iconic)."""
    user32, _, _ = _get_win_apis()
    return bool(user32.IsWindowVisible(hwnd)) and not bool(user32.IsIconic(hwnd))


def bring_window_to_foreground(hwnd: int) -> bool:
    """Restore if iconic and bring hwnd to the foreground via Win32."""
    user32, _, kernel32 = _get_win_apis()
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)

    user32.BringWindowToTop(hwnd)
    if user32.SetForegroundWindow(hwnd):
        return True

    # Fallback when Windows foreground lock blocks direct activation from another thread.
    fg_hwnd = user32.GetForegroundWindow()
    if not fg_hwnd:
        return False
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None)
    cur_tid = kernel32.GetCurrentThreadId()
    if not fg_tid or fg_tid == cur_tid:
        return False

    attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
    try:
        user32.BringWindowToTop(hwnd)
        return bool(user32.SetForegroundWindow(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)


class WinTrayController:
    """Runs a Windows system tray icon and global hotkey on a background message thread."""

    def __init__(
        self,
        tooltip: str,
        on_toggle: Callable[[], None],
        on_exit: Callable[[], None],
    ) -> None:
        self.tooltip = tooltip[:127]
        self.on_toggle = on_toggle
        self.on_exit = on_exit
        self.hotkey_label = ""

        self._user32, self._shell32, self._kernel32 = _create_win32_apis()

        self._state_lock = threading.Lock()
        self._stopping = False
        self._cleaned_up = False
        self._hotkey_registered = False
        self._taskbar_created = 0

        self._hwnd: int | None = None
        self._hicon: int | None = None
        self._icon_path: Path | None = None
        self._wndproc_ref: WNDPROC | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._nid: NOTIFYICONDATAW | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run_message_loop, name="WinTrayLoop", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def stop(self) -> None:
        with self._state_lock:
            hwnd = self._hwnd
            already_stopping = self._stopping
            self._stopping = True
        if hwnd and not already_stopping:
            self._user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        thread = self._thread
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=2.0)

    def _run_message_loop(self) -> None:
        hinst = self._kernel32.GetModuleHandleW(None)
        class_name = f"RoninAgentTray_{id(self)}"
        self._taskbar_created = int(self._user32.RegisterWindowMessageW("TaskbarCreated"))

        def wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            try:
                if msg == WM_HOTKEY and wparam == HOTKEY_ID:
                    self._safe_call(self.on_toggle)
                    return 0
                if msg == WM_TRAYICON:
                    event = lparam & 0xFFFF
                    if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                        self._safe_call(self.on_toggle)
                    elif event == WM_RBUTTONUP:
                        self._show_context_menu(hwnd)
                    return 0
                if msg == WM_COMMAND:
                    cmd_id = wparam & 0xFFFF
                    if cmd_id == IDM_TOGGLE:
                        self._safe_call(self.on_toggle)
                    elif cmd_id == IDM_EXIT:
                        self._safe_call(self.on_exit)
                    return 0
                if self._taskbar_created and msg == self._taskbar_created and self._nid is not None:
                    self._shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._nid))
                    return 0
                if msg == WM_CLOSE:
                    self._cleanup(hwnd)
                    self._user32.DestroyWindow(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    self._user32.PostQuitMessage(0)
                    return 0
            except Exception:
                log.exception("Unhandled error in tray window procedure")
            return int(self._user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = WNDPROC(wnd_proc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = class_name

        atom = self._user32.RegisterClassW(ctypes.byref(wc))
        if not atom:
            log.error("RegisterClassW failed (winerr=%d)", ctypes.get_last_error())
            self._ready.set()
            return

        hwnd = self._user32.CreateWindowExW(
            0, class_name, class_name, 0, 0, 0, 0, 0, None, None, hinst, None
        )
        if not hwnd:
            log.error("CreateWindowExW failed (winerr=%d)", ctypes.get_last_error())
            self._user32.UnregisterClassW(class_name, hinst)
            self._ready.set()
            return

        with self._state_lock:
            self._hwnd = int(hwnd)
            stop_requested = self._stopping

        try:
            self._icon_path = _build_icon_file()
            hicon = self._user32.LoadImageW(
                None, str(self._icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
            )
            self._hicon = int(hicon) if hicon else None
        except Exception:
            log.exception("Failed to build tray icon")

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._hicon or 0
        nid.szTip = self.tooltip
        self._nid = nid
        self._shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

        if self._user32.RegisterHotKey(hwnd, HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE):
            self.hotkey_label = "Ctrl+Alt+Space"
            self._hotkey_registered = True
        elif self._user32.RegisterHotKey(hwnd, HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("R")):
            self.hotkey_label = "Ctrl+Alt+R"
            self._hotkey_registered = True
        else:
            log.warning("Could not register global hotkey (Ctrl+Alt+Space / Ctrl+Alt+R)")

        if stop_requested:
            self._user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

        self._ready.set()

        try:
            msg = wintypes.MSG()
            while self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                self._user32.TranslateMessage(ctypes.byref(msg))
                self._user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._cleanup(hwnd)
            self._user32.UnregisterClassW(class_name, hinst)

    def _show_context_menu(self, hwnd: int) -> None:
        hmenu = self._user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            toggle_label = f"Show / Hide ({self.hotkey_label})" if self.hotkey_label else "Show / Hide"
            self._user32.AppendMenuW(hmenu, MF_STRING, IDM_TOGGLE, toggle_label)
            self._user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            self._user32.AppendMenuW(hmenu, MF_STRING, IDM_EXIT, "Exit")

            pt = wintypes.POINT()
            self._user32.GetCursorPos(ctypes.byref(pt))
            self._user32.SetForegroundWindow(hwnd)
            self._user32.TrackPopupMenu(hmenu, TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
            self._user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            self._user32.DestroyMenu(hmenu)

    def _cleanup(self, hwnd: int) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True

        if self._hotkey_registered:
            self._user32.UnregisterHotKey(hwnd, HOTKEY_ID)
            self._hotkey_registered = False
        if self._nid is not None:
            self._shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            self._nid = None
        if self._hicon:
            self._user32.DestroyIcon(self._hicon)
            self._hicon = None
        if self._icon_path and self._icon_path.exists():
            try:
                self._icon_path.unlink()
            except OSError:
                pass
            self._icon_path = None
        with self._state_lock:
            self._hwnd = None

    @staticmethod
    def _safe_call(func: Callable[[], None]) -> None:
        try:
            func()
        except Exception:
            log.exception("Tray callback failed")

