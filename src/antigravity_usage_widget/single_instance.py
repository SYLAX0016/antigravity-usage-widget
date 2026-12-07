"""Single-instance guard and activation signaling via pure ctypes Win32 APIs."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

DEFAULT_MUTEX_NAME = "AntigravityUsage.SingleInstance"
TRAY_WINDOW_CLASS = "AntigravityUsageTrayWnd"
SHOW_MESSAGE_NAME = "AntigravityUsage.Show"

ERROR_ALREADY_EXISTS = 183

_mutex_handle: int | None = None


def acquire(name: str = DEFAULT_MUTEX_NAME) -> bool:
    """Acquire a named Win32 mutex for single-instance enforcement.

    Returns ``True`` if this process owns the mutex (first instance), or
    ``False`` if another instance already holds it.
    """
    global _mutex_handle
    if sys.platform != "win32":
        return True

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.CreateMutexW(None, False, name)
    err = ctypes.get_last_error()
    if not handle:
        return False

    if err == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False

    _mutex_handle = int(handle)
    return True


def release() -> None:
    """Release the acquired mutex handle if currently held by this process."""
    global _mutex_handle
    if sys.platform != "win32" or not _mutex_handle:
        _mutex_handle = None
        return

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    try:
        kernel32.CloseHandle(wintypes.HANDLE(_mutex_handle))
    finally:
        _mutex_handle = None


def signal_existing(
    window_class: str = TRAY_WINDOW_CLASS,
    message_name: str = SHOW_MESSAGE_NAME,
) -> bool:
    """Find the existing instance's hidden tray window and ask it to show itself."""
    if sys.platform != "win32":
        return False

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL

    hwnd = user32.FindWindowW(window_class, None)
    if not hwnd:
        return False

    msg_id = user32.RegisterWindowMessageW(message_name)
    if not msg_id:
        return False

    return bool(user32.PostMessageW(hwnd, msg_id, 0, 0))
