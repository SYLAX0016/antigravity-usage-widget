"""System tray icon implemented with pure ctypes Win32 APIs (no pywin32)."""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from .single_instance import SHOW_MESSAGE_NAME, TRAY_WINDOW_CLASS

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_CONTEXTMENU = 0x007B
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_APP = 0x8000

WM_TRAYICON = WM_APP + 1
WM_UPDATE_TIP = WM_APP + 2
WM_QUIT_TRAY = WM_APP + 3

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
SM_CXSMICON = 49
SM_CYSMICON = 50
IDI_APPLICATION = 32512

MF_STRING = 0x00000000
MF_UNCHECKED = 0x00000000
MF_CHECKED = 0x00000008
MF_SEPARATOR = 0x00000800

TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

ERROR_CLASS_ALREADY_EXISTS = 1410

ID_TOGGLE = 1001
ID_REFRESH = 1002
ID_TOPMOST = 1003
ID_RESET = 1004
ID_EXIT = 1005

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(
    LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _NOTIFYICONDATAW(ctypes.Structure):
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
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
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
        ("hIconSm", wintypes.HICON),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", _POINT),
    ]


class TrayIcon:
    """Windows system tray icon with hidden message window ``AntigravityUsageTrayWnd``."""

    def __init__(
        self,
        ico_path: str | Path,
        tooltip: str,
        on_toggle: Callable[[], None],
        on_refresh: Callable[[], None],
        on_toggle_topmost: Callable[[], None],
        on_reset_position: Callable[[], None],
        on_exit: Callable[[], None],
        is_visible: Callable[[], bool],
        is_topmost: Callable[[], bool],
        on_show: Callable[[], None] | None = None,
    ) -> None:
        self._ico_path = Path(ico_path)
        self._tooltip = (tooltip or "Antigravity Usage")[:127]
        self._on_toggle = on_toggle
        self._on_refresh = on_refresh
        self._on_toggle_topmost = on_toggle_topmost
        self._on_reset_position = on_reset_position
        self._on_exit = on_exit
        self._is_visible = is_visible
        self._is_topmost = is_topmost
        self._on_show = on_show

        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._hicon: int = 0
        self._owns_icon: bool = False
        self._icon_added: bool = False
        self._wm_show_existing: int = 0
        self._wm_taskbar_created: int = 0
        self._wndproc_ref: WNDPROC | None = None
        self._stopped: bool = False

    def start(self) -> None:
        """Start the tray message pump in a background daemon thread."""
        if sys.platform != "win32":
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopped = False
            self._ready.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="AntigravityUsageTray",
                daemon=True,
            )
            self._thread.start()
        self._ready.wait(timeout=3.0)

    def stop(self) -> None:
        """Remove the tray icon and cleanly shut down the message pump thread."""
        if sys.platform != "win32":
            return
        with self._lock:
            self._stopped = True
            hwnd = self._hwnd
            thread = self._thread

        if hwnd:
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.PostMessageW.argtypes = [
                    wintypes.HWND,
                    wintypes.UINT,
                    wintypes.WPARAM,
                    wintypes.LPARAM,
                ]
                user32.PostMessageW.restype = wintypes.BOOL
                user32.PostMessageW(wintypes.HWND(hwnd), WM_QUIT_TRAY, 0, 0)
            except Exception:
                pass

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)

        with self._lock:
            self._thread = None

    def set_tooltip(self, text: str) -> None:
        """Thread-safely update the tray hover tooltip (truncated to 127 chars)."""
        cleaned = (text or "Antigravity Usage").replace("\r", " ").replace("\n", " ")[:127]
        with self._lock:
            self._tooltip = cleaned
            hwnd = self._hwnd
        if sys.platform != "win32" or not hwnd:
            return
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostMessageW.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            user32.PostMessageW.restype = wintypes.BOOL
            user32.PostMessageW(wintypes.HWND(hwnd), WM_UPDATE_TIP, 0, 0)
        except Exception:
            pass

    @staticmethod
    def _safe_call(cb: Callable[[], None] | None) -> None:
        if cb is None:
            return
        try:
            cb()
        except Exception:
            pass

    @staticmethod
    def _safe_bool(cb: Callable[[], bool] | None, default: bool = False) -> bool:
        if cb is None:
            return default
        try:
            return bool(cb())
        except Exception:
            return default

    def _configure_win32(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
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

        user32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.DefWindowProcW.restype = LRESULT

        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT

        user32.GetMessageW.argtypes = [
            ctypes.POINTER(_MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(_MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.PostMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.PostMessageW.restype = wintypes.BOOL

        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        user32.LoadIconW.restype = wintypes.HICON
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int

        user32.CreatePopupMenu.argtypes = []
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            ctypes.c_size_t,
            wintypes.LPCWSTR,
        ]
        user32.AppendMenuW.restype = wintypes.BOOL
        user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
        user32.SetMenuDefaultItem.restype = wintypes.BOOL
        user32.TrackPopupMenu.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.LPVOID,
        ]
        user32.TrackPopupMenu.restype = wintypes.BOOL
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.DestroyMenu.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL

        shell32.Shell_NotifyIconW.argtypes = [
            wintypes.DWORD,
            ctypes.POINTER(_NOTIFYICONDATAW),
        ]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL

        return user32, kernel32, shell32

    def _load_tray_icon(self, user32) -> tuple[int, bool]:
        if self._ico_path.exists():
            cx = user32.GetSystemMetrics(SM_CXSMICON) or 16
            cy = user32.GetSystemMetrics(SM_CYSMICON) or 16
            hicon = user32.LoadImageW(
                None,
                str(self._ico_path.resolve()),
                IMAGE_ICON,
                cx,
                cy,
                LR_LOADFROMFILE,
            )
            if hicon:
                return int(hicon), True
            hicon = user32.LoadImageW(
                None,
                str(self._ico_path.resolve()),
                IMAGE_ICON,
                0,
                0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE,
            )
            if hicon:
                return int(hicon), True
        fallback = user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))
        return int(fallback or 0), False

    def _build_nid(self, hwnd: int, flags: int) -> _NOTIFYICONDATAW:
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = wintypes.HWND(hwnd)
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = wintypes.HICON(self._hicon)
        with self._lock:
            nid.szTip = self._tooltip[:127]
        return nid

    def _add_icon(self, shell32, hwnd: int) -> None:
        nid = self._build_nid(hwnd, NIF_MESSAGE | NIF_ICON | NIF_TIP)
        if shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            self._icon_added = True

    def _update_tooltip_native(self, shell32, hwnd: int) -> None:
        if not self._icon_added:
            return
        nid = self._build_nid(hwnd, NIF_TIP)
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _remove_icon(self, shell32, hwnd: int) -> None:
        if not self._icon_added:
            return
        nid = self._build_nid(hwnd, 0)
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        self._icon_added = False

    def _show_context_menu(self, user32, hwnd: int) -> None:
        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            visible = self._safe_bool(self._is_visible, default=True)
            topmost = self._safe_bool(self._is_topmost, default=False)

            toggle_label = "Ocultar" if visible else "Mostrar"
            user32.AppendMenuW(hmenu, MF_STRING, ID_TOGGLE, toggle_label)
            user32.AppendMenuW(hmenu, MF_STRING, ID_REFRESH, "Refresh")
            topmost_flags = MF_STRING | (MF_CHECKED if topmost else MF_UNCHECKED)
            user32.AppendMenuW(hmenu, topmost_flags, ID_TOPMOST, "Siempre visible")
            user32.AppendMenuW(
                hmenu, MF_STRING, ID_RESET, "Restablecer tamaño y posición"
            )
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, ID_EXIT, "Salir")
            user32.SetMenuDefaultItem(hmenu, ID_TOGGLE, 0)

            pt = _POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(wintypes.HWND(hwnd))
            cmd = int(
                user32.TrackPopupMenu(
                    hmenu,
                    TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD,
                    pt.x,
                    pt.y,
                    0,
                    wintypes.HWND(hwnd),
                    None,
                )
            )
            user32.PostMessageW(wintypes.HWND(hwnd), WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(hmenu)

        if cmd == ID_TOGGLE:
            self._safe_call(self._on_toggle)
        elif cmd == ID_REFRESH:
            self._safe_call(self._on_refresh)
        elif cmd == ID_TOPMOST:
            self._safe_call(self._on_toggle_topmost)
        elif cmd == ID_RESET:
            self._safe_call(self._on_reset_position)
        elif cmd == ID_EXIT:
            self._safe_call(self._on_exit)

    def _run(self) -> None:
        user32, kernel32, shell32 = self._configure_win32()
        hinstance = kernel32.GetModuleHandleW(None)
        self._wm_show_existing = int(user32.RegisterWindowMessageW(SHOW_MESSAGE_NAME))
        self._wm_taskbar_created = int(user32.RegisterWindowMessageW("TaskbarCreated"))

        def _wndproc(hwnd, msg, wparam, lparam):
            try:
                if msg == WM_TRAYICON:
                    event = int(lparam) & 0xFFFF
                    if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                        self._safe_call(self._on_toggle)
                        return 0
                    if event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                        self._show_context_menu(user32, int(hwnd))
                        return 0
                elif msg == WM_UPDATE_TIP:
                    self._update_tooltip_native(shell32, int(hwnd))
                    return 0
                elif msg == WM_QUIT_TRAY or msg == WM_CLOSE:
                    self._remove_icon(shell32, int(hwnd))
                    user32.DestroyWindow(wintypes.HWND(hwnd))
                    return 0
                elif msg == WM_DESTROY:
                    self._remove_icon(shell32, int(hwnd))
                    user32.PostQuitMessage(0)
                    return 0
                elif self._wm_show_existing and msg == self._wm_show_existing:
                    if self._on_show is not None:
                        self._safe_call(self._on_show)
                    elif not self._safe_bool(self._is_visible, default=True):
                        self._safe_call(self._on_toggle)
                    return 0
                elif self._wm_taskbar_created and msg == self._wm_taskbar_created:
                    self._icon_added = False
                    self._add_icon(shell32, int(hwnd))
                    return 0
            except Exception:
                pass
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = WNDPROC(_wndproc)

        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinstance
        wc.lpszClassName = TRAY_WINDOW_CLASS

        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            if err != ERROR_CLASS_ALREADY_EXISTS:
                self._ready.set()
                return

        hwnd = user32.CreateWindowExW(
            0,
            TRAY_WINDOW_CLASS,
            "Antigravity Usage Tray",
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            hinstance,
            None,
        )
        if not hwnd:
            self._ready.set()
            return

        with self._lock:
            self._hwnd = int(hwnd)

        self._hicon, self._owns_icon = self._load_tray_icon(user32)
        self._add_icon(shell32, int(hwnd))
        self._ready.set()

        if self._stopped:
            user32.PostMessageW(wintypes.HWND(hwnd), WM_QUIT_TRAY, 0, 0)

        msg_struct = _MSG()
        while True:
            ret = user32.GetMessageW(ctypes.byref(msg_struct), None, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg_struct))
            user32.DispatchMessageW(ctypes.byref(msg_struct))

        with self._lock:
            self._hwnd = 0

        if self._owns_icon and self._hicon:
            try:
                user32.DestroyIcon(wintypes.HICON(self._hicon))
            except Exception:
                pass
        self._hicon = 0
        self._owns_icon = False

        try:
            user32.UnregisterClassW(TRAY_WINDOW_CLASS, hinstance)
        except Exception:
            pass
