"""Stop only RoninAssistant processes whose executable lives inside the target install root."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
import time

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0x00000000
MAX_PATH_BUFFER = 32768


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _get_process_table() -> dict[int, tuple[int, str]]:
    """Return mapping pid -> (parent_pid, exe_name) via Win32 Toolhelp snapshot."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        return {}

    table: dict[int, tuple[int, str]] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                table[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile)
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snapshot)
    return table


def _get_ancestor_pids(table: dict[int, tuple[int, str]], start_pid: int) -> set[int]:
    ancestors: set[int] = set()
    current = start_pid
    for _ in range(64):
        if current in ancestors or current <= 0:
            break
        ancestors.add(current)
        parent = table.get(current, (0, ""))[0]
        if parent <= 0 or parent == current:
            break
        current = parent
    return ancestors


def _query_process_image_path(kernel32: ctypes.WinDLL, pid: int) -> Path | None:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(MAX_PATH_BUFFER)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return Path(buf.value)
    except OSError:
        return None
    finally:
        kernel32.CloseHandle(handle)


def stop_processes_in_root(install_root: Path, timeout_s: float = 5.0) -> list[int]:
    """Terminate all processes executing from inside install_root except self and ancestors."""
    if sys.platform != "win32":
        return []

    resolved_root = os.path.normcase(str(install_root.resolve())).rstrip("\\/") + "\\"
    table = _get_process_table()
    protected_pids = _get_ancestor_pids(table, os.getpid())

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    targets: list[int] = []
    for pid in table:
        if pid in protected_pids or pid <= 4:
            continue
        image_path = _query_process_image_path(kernel32, pid)
        if image_path is None:
            continue
        normalized = os.path.normcase(str(image_path))
        if normalized.startswith(resolved_root):
            targets.append(pid)

    stopped: list[int] = []
    deadline = time.monotonic() + max(0.5, timeout_s)
    for pid in targets:
        handle = kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
        if not handle:
            continue
        try:
            if kernel32.TerminateProcess(handle, 0):
                remaining_ms = max(100, int((deadline - time.monotonic()) * 1000))
                kernel32.WaitForSingleObject(handle, remaining_ms)
                stopped.append(pid)
        finally:
            kernel32.CloseHandle(handle)

    if stopped:
        time.sleep(0.35)
    return stopped


def main() -> int:
    parser = argparse.ArgumentParser(description="Stop running RoninAssistant processes in an install root.")
    parser.add_argument("--root", required=True, help="Installation root directory")
    parser.add_argument("--timeout", type=float, default=5.0, help="Seconds to wait for termination")
    args = parser.parse_args()

    stopped = stop_processes_in_root(Path(args.root), timeout_s=args.timeout)
    if stopped:
        print(f"Stopped PIDs: {', '.join(str(p) for p in stopped)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
