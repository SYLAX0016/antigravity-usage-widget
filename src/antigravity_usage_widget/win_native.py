"""Windows native helpers (AppUserModelID, DPI, icons, frameless styling, monitors).

Implemented with pure ``ctypes`` (no ``pywin32`` dependency).
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any

GA_ROOT = 2

GWL_EXSTYLE = -20
WS_EX_APPWINDOW = 0x00040000
WS_EX_TOOLWINDOW = 0x00000080

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_CXICON = 11
SM_CYICON = 12
SM_CXSMICON = 49
SM_CYSMICON = 50

LOGPIXELSX = 88

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2

MONITORINFOF_PRIMARY = 0x00000001
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

_IS_64BIT = ctypes.sizeof(ctypes.c_void_p) == 8
LONG_PTR = ctypes.c_ssize_t


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _get_hwnd(root: Any) -> int:
    """Return the top-level Win32 HWND for a Tk root or Toplevel window."""
    if root is None:
        return 0
    try:
        root.update_idletasks()
        wid = int(root.winfo_id())
    except Exception:
        return 0
    if sys.platform != "win32" or not wid:
        return wid
    try:
        user32 = ctypes.windll.user32
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        ancestor = user32.GetAncestor(wintypes.HWND(wid), GA_ROOT)
        return int(ancestor) if ancestor else wid
    except Exception:
        return wid


def set_app_user_model_id(app_id: str) -> None:
    """Set the explicit Windows AppUserModelID for proper taskbar grouping and icon.

    Must be called BEFORE creating ``tk.Tk()``.
    """
    if sys.platform != "win32" or not app_id:
        return
    try:
        shell32 = ctypes.windll.shell32
        shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
        shell32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id))
    except Exception:
        pass


def enable_dpi_awareness() -> None:
    """Enable Per-Monitor V2 DPI awareness on Windows (with graceful fallbacks)."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def dpi_scale(root: Any = None) -> float:
    """Return the DPI scale factor for ``root`` (e.g. 1.0, 1.25, 1.5, 2.0)."""
    if sys.platform != "win32":
        return 1.0

    user32 = ctypes.windll.user32
    dpi = 0

    hwnd = _get_hwnd(root)
    if hwnd:
        try:
            user32.GetDpiForWindow.argtypes = [wintypes.HWND]
            user32.GetDpiForWindow.restype = wintypes.UINT
            dpi = int(user32.GetDpiForWindow(wintypes.HWND(hwnd)))
        except Exception:
            dpi = 0

    if dpi <= 0:
        try:
            user32.GetDpiForSystem.argtypes = []
            user32.GetDpiForSystem.restype = wintypes.UINT
            dpi = int(user32.GetDpiForSystem())
        except Exception:
            dpi = 0

    if dpi <= 0:
        try:
            gdi32 = ctypes.windll.gdi32
            hdc = user32.GetDC(0)
            if hdc:
                try:
                    dpi = int(gdi32.GetDeviceCaps(hdc, LOGPIXELSX))
                finally:
                    user32.ReleaseDC(0, hdc)
        except Exception:
            dpi = 96

    if dpi <= 0:
        return 1.0
    scale = dpi / 96.0
    return max(0.5, min(4.0, scale))


def apply_window_icon(root: Any, ico_path: str | Path) -> None:
    """Apply ``ico_path`` to ``root`` via Tk ``iconbitmap`` and Win32 ``WM_SETICON``.

    Keeps the loaded ``HICON`` handles alive on ``root._win_icon_handles`` so
    the taskbar and Alt+Tab never lose the icon.
    """
    path = Path(ico_path)
    if not path.exists():
        return

    path_str = str(path.resolve())
    try:
        root.iconbitmap(default=path_str)
    except Exception:
        try:
            root.iconbitmap(path_str)
        except Exception:
            pass

    if sys.platform != "win32":
        return

    user32 = ctypes.windll.user32
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.SendMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.SendMessageW.restype = LONG_PTR
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    sm_cx = user32.GetSystemMetrics(SM_CXSMICON) or 16
    sm_cy = user32.GetSystemMetrics(SM_CYSMICON) or 16
    big_cx = user32.GetSystemMetrics(SM_CXICON) or 32
    big_cy = user32.GetSystemMetrics(SM_CYICON) or 32

    hicon_small = user32.LoadImageW(None, path_str, IMAGE_ICON, sm_cx, sm_cy, LR_LOADFROMFILE)
    hicon_big = user32.LoadImageW(None, path_str, IMAGE_ICON, big_cx, big_cy, LR_LOADFROMFILE)

    targets: list[int] = []
    hwnd = _get_hwnd(root)
    if hwnd:
        targets.append(hwnd)
    try:
        wid = int(root.winfo_id())
        if wid and wid not in targets:
            targets.append(wid)
    except Exception:
        pass

    for target in targets:
        if hicon_small:
            user32.SendMessageW(wintypes.HWND(target), WM_SETICON, ICON_SMALL, int(hicon_small))
        if hicon_big:
            user32.SendMessageW(wintypes.HWND(target), WM_SETICON, ICON_BIG, int(hicon_big))

    # Release any previously stored icon handles only after the new ones are active.
    old_handles = getattr(root, "_win_icon_handles", None)
    new_handles = [h for h in (hicon_small, hicon_big) if h]
    try:
        root._win_icon_handles = new_handles
    except Exception:
        pass
    if old_handles:
        for old_h in old_handles:
            try:
                user32.DestroyIcon(wintypes.HICON(old_h))
            except Exception:
                pass


def apply_frameless_style(root: Any) -> None:
    """Apply ``WS_EX_APPWINDOW`` and Windows 11 rounded corners to a frameless window."""
    if sys.platform != "win32":
        return

    hwnd = _get_hwnd(root)
    if not hwnd:
        return

    user32 = ctypes.windll.user32
    if _IS_64BIT:
        get_wlong = user32.GetWindowLongPtrW
        set_wlong = user32.SetWindowLongPtrW
    else:
        get_wlong = user32.GetWindowLongW
        set_wlong = user32.SetWindowLongW

    get_wlong.argtypes = [wintypes.HWND, ctypes.c_int]
    get_wlong.restype = LONG_PTR
    set_wlong.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
    set_wlong.restype = LONG_PTR

    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL

    try:
        ex_style = int(get_wlong(wintypes.HWND(hwnd), GWL_EXSTYLE))
        new_ex_style = (ex_style | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW
        if new_ex_style != ex_style:
            was_visible = bool(user32.IsWindowVisible(wintypes.HWND(hwnd)))
            set_wlong(wintypes.HWND(hwnd), GWL_EXSTYLE, new_ex_style)
            user32.SetWindowPos(
                wintypes.HWND(hwnd),
                None,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
            if was_visible:
                # Re-register the taskbar entry for overrideredirect windows.
                user32.ShowWindow(wintypes.HWND(hwnd), SW_HIDE)
                user32.ShowWindow(wintypes.HWND(hwnd), SW_SHOWNOACTIVATE)
    except Exception:
        pass

    # Windows 11 rounded corners + dark DWM border preference (no-op on Win10).
    try:
        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        corner_pref = ctypes.c_int(DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(corner_pref),
            ctypes.sizeof(corner_pref),
        )
        dark_mode = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark_mode),
            ctypes.sizeof(dark_mode),
        )
    except Exception:
        pass


def monitor_work_areas() -> list[tuple[int, int, int, int]]:
    """Return work areas ``(left, top, right, bottom)`` for all active monitors.

    The primary monitor is always placed first in the returned list.
    """
    if sys.platform != "win32":
        return [(0, 0, 1920, 1080)]

    user32 = ctypes.windll.user32
    primary: list[tuple[int, int, int, int]] = []
    others: list[tuple[int, int, int, int]] = []

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(_RECT),
        wintypes.LPARAM,
    )

    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.EnumDisplayMonitors.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_RECT),
        MONITORENUMPROC,
        wintypes.LPARAM,
    ]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL

    def _callback(hmon: int, _hdc: int, _lprect: Any, _lparam: int) -> bool:
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcWork
            rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
            if rect[2] > rect[0] and rect[3] > rect[1]:
                if info.dwFlags & MONITORINFOF_PRIMARY:
                    primary.append(rect)
                else:
                    others.append(rect)
        return True

    cb = MONITORENUMPROC(_callback)
    try:
        user32.EnumDisplayMonitors(None, None, cb, 0)
    except Exception:
        pass

    result = primary + others
    if result:
        return result

    try:
        w = int(user32.GetSystemMetrics(SM_CXSCREEN)) or 1920
        h = int(user32.GetSystemMetrics(SM_CYSCREEN)) or 1080
        return [(0, 0, w, h)]
    except Exception:
        return [(0, 0, 1920, 1080)]
