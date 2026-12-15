"""Minimalist frameless Tkinter desktop widget for Antigravity Usage."""

from __future__ import annotations

import re
import sys
import threading
import tkinter as tk
from pathlib import Path
from typing import Any

from . import APP_NAME, quota as _quota
from .graphics import load_header_icon, ring_image
from .paths import assets_dir
from .quota import (
    AgyAuthError,
    AgyError,
    AgyNotFoundError,
    AgyTimeoutError,
    fetch_usage,
    load_cache,
    summary_text,
)

load_cache_entry = getattr(_quota, "load_cache_entry", None)
from .single_instance import release as release_single_instance
from .state import clamp_geometry, load_state, save_state
from .tray import TrayIcon
from .win_native import (
    apply_frameless_style,
    apply_window_icon,
    dpi_scale,
    enable_dpi_awareness,
    monitor_work_areas,
    set_app_user_model_id,
)

APP_USER_MODEL_ID = "AntigravityUsage.DesktopApp"

DEFAULT_LOGICAL_WIDTH = 278
DEFAULT_LOGICAL_HEIGHT = 228
MIN_LOGICAL_WIDTH = 225
MIN_LOGICAL_HEIGHT = 185

REFRESH_TIMEOUT_SEC = 90
AUTO_REFRESH_INTERVAL_MS = 300_000  # 5 minutes
RETRY_BACKOFF_MS: tuple[int, ...] = (10_000, 25_000)
WATCHDOG_GRACE_SEC = 8

# Dark minimalist palette matching the brand identity.
BG_WINDOW = "#1F2023"
BG_BORDER = "#2F3136"
BG_DIVIDER = "#2B2D32"
BG_BTN_HOVER = "#2E3035"
BG_CLOSE_HOVER = "#3D2629"

FG_PRIMARY = "#E8EAED"
FG_SECONDARY = "#C9CCD1"
FG_GROUP = "#A3A7B0"
FG_MUTED = "#848992"
FG_BTN = "#9AA0A6"
FG_BTN_HOVER = "#F1F3F4"
FG_CLOSE_HOVER = "#F28B82"
FG_LOADING_A = "#5EA84F"
FG_LOADING_B = "#9CD68F"
FG_STALE = "#D99B26"
FG_ERROR = "#E07070"
FG_GRIP = "#3A3D44"

_GEOM_RE = re.compile(r"^\s*(\d+)x(\d+)(?:\+?(-?\d+)\+?(-?\d+))?\s*$")

_EDGE_CURSORS = {
    "n": "size_ns",
    "s": "size_ns",
    "e": "size_we",
    "w": "size_we",
    "nw": "size_nw_se",
    "se": "size_nw_se",
    "ne": "size_ne_sw",
    "sw": "size_ne_sw",
}


def _parse_geom(geom: str | None) -> tuple[int, int, int | None, int | None] | None:
    if not geom or not isinstance(geom, str):
        return None
    m = _GEOM_RE.match(geom)
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        return None
    if m.group(3) is not None and m.group(4) is not None:
        return w, h, int(m.group(3)), int(m.group(4))
    return w, h, None, None


def _format_reset_line(reset_text: str | None) -> str:
    text = (reset_text or "").strip()
    if not text:
        return ""
    lower = text.lower()
    if lower.startswith("resets") or lower in ("resetting soon", "now", "soon"):
        return text
    return f"Resets in {text}"


def _short_error_message(exc: Exception) -> str:
    if isinstance(exc, AgyNotFoundError):
        return "agy not found"
    if isinstance(exc, AgyAuthError):
        return "Sign in required"
    if isinstance(exc, AgyTimeoutError):
        return "Timeout"
    if isinstance(exc, AgyError):
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
        if first_line:
            return first_line[:42]
    return "Failed to refresh usage"


def _load_initial_cache() -> tuple[list[dict[str, Any]], bool]:
    """Load cached groups and staleness via ``load_cache_entry`` with ``load_cache`` fallback."""
    if callable(load_cache_entry):
        try:
            entry = load_cache_entry()
        except Exception:
            entry = None
        if isinstance(entry, dict):
            groups = entry.get("groups")
            if isinstance(groups, list):
                return groups, bool(entry.get("stale", False))
    groups = load_cache()
    return (groups if isinstance(groups, list) else []), False


class UsageWidgetApp:
    """Main controller and Tkinter view for the Antigravity Usage desktop widget."""

    def __init__(self, *, reset: bool = False, no_tray: bool = False) -> None:
        self._no_tray = no_tray
        self._assets = assets_dir()
        self._ico_path = self._assets / "app.ico"

        # 1. Windows process identity and DPI awareness MUST precede tk.Tk().
        set_app_user_model_id(APP_USER_MODEL_ID)
        enable_dpi_awareness()

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_NAME)
        self.root.configure(bg=BG_BORDER)
        self.root.overrideredirect(True)

        self._scale: float = dpi_scale(self.root)
        self._def_w = max(160, int(round(DEFAULT_LOGICAL_WIDTH * self._scale)))
        self._def_h = max(130, int(round(DEFAULT_LOGICAL_HEIGHT * self._scale)))
        self._min_w = max(140, int(round(MIN_LOGICAL_WIDTH * self._scale)))
        self._min_h = max(110, int(round(MIN_LOGICAL_HEIGHT * self._scale)))

        state = load_state()
        if reset:
            state = save_state(geometry=None, minimized=False, hidden=False)

        self._topmost_flag: bool = bool(state.get("topmost", False))
        self._visible_flag: bool = True
        self._is_minimized: bool = False
        self._minimizing_guard: bool = False
        self._closing: bool = False

        # Compute initial clamped geometry.
        initial_geom = self._resolve_geometry(None if reset else state.get("geometry"))
        self._last_geometry: str = initial_geom
        self.root.geometry(initial_geom)
        self._content_scale: float = self._compute_content_scale(initial_geom)

        # Data & rendering state.
        self._groups: list[dict[str, Any]] = []
        self._error_message: str | None = None
        self._last_error: str | None = None
        self._refreshing: bool = False
        self._initial_loading: bool = True
        self._cache_stale: bool = False
        self._stale_warning: bool = False
        self._refresh_gen: int = 0
        self._retry_count: int = 0
        self._retry_after_id: str | None = None
        self._watchdog_after_id: str | None = None
        self._pulse_step: int = 0
        self._pulse_after_id: str | None = None
        self._auto_refresh_after_id: str | None = None
        self._photo_refs: list[Any] = []
        self._header_icon_ref: Any = None

        # Pointer interaction state (drag / resize).
        self._button_widgets: set[tk.Widget] = set()
        self._pressed_button: tk.Widget | None = None
        self._interaction_mode: str | None = None  # "drag" or edge key ("se", "e", ...)
        self._drag_origin: tuple[int, int, int, int, int, int] = (0, 0, 0, 0, 0, 0)

        # Build minimalist UI.
        self._build_ui()
        self._bind_events()

        # Apply native Windows styling & icons while withdrawn to avoid flicker.
        self.root.update_idletasks()
        apply_frameless_style(self.root)
        apply_window_icon(self.root, self._ico_path)
        self.root.attributes("-topmost", self._topmost_flag)

        # System tray icon.
        self._tray: TrayIcon | None = None
        if not self._no_tray:
            self._tray = TrayIcon(
                ico_path=self._ico_path,
                tooltip=APP_NAME,
                on_toggle=lambda: self._dispatch(self.toggle_visibility),
                on_refresh=lambda: self._dispatch(self.refresh),
                on_toggle_topmost=lambda: self._dispatch(self.toggle_topmost),
                on_reset_position=lambda: self._dispatch(self.reset_position),
                on_exit=lambda: self._dispatch(self.exit_app),
                is_visible=lambda: self._visible_flag and not self._is_minimized,
                is_topmost=lambda: self._topmost_flag,
                on_show=lambda: self._dispatch(self.show_window),
            )
            self._tray.start()

        # Load cached quota immediately if available.
        cached_groups, cache_stale = _load_initial_cache()
        self._cache_stale = bool(cache_stale) if cached_groups else False
        if cached_groups:
            self._groups = cached_groups
            self._render_body()
            self._apply_refresh_idle_style()
            self._update_tray_tooltip()
        else:
            self._render_body()

        # Persist resolved geometry and show window cleanly.
        save_state(geometry=self._last_geometry, hidden=False, minimized=False)
        self.root.deiconify()
        self.root.update_idletasks()
        apply_frameless_style(self.root)
        apply_window_icon(self.root, self._ico_path)
        self.root.lift()

        # Kick off initial background refresh + periodic timer.
        self.root.after(50, self.refresh)
        self._schedule_auto_refresh()

    # ------------------------------------------------------------------
    # Scaling & geometry helpers
    # ------------------------------------------------------------------

    def _px(self, logical_px: float) -> int:
        return max(1, int(round(logical_px * self._scale * self._content_scale)))

    def _font(self, logical_px: float, *, bold: bool = False) -> tuple[str, int] | tuple[str, int, str]:
        px = max(7, int(round(logical_px * self._scale * self._content_scale)))
        family = "Segoe UI Semibold" if (bold and sys.platform == "win32") else "Segoe UI"
        if sys.platform != "win32":
            family = "TkDefaultFont"
            return (family, -px, "bold") if bold else (family, -px)
        return (family, -px)

    def _compute_content_scale(self, geom: str) -> float:
        parsed = _parse_geom(geom)
        if not parsed:
            return 1.0
        w, h, _, _ = parsed
        ratio = min(w / float(self._def_w), h / float(self._def_h))
        return max(0.78, min(2.25, ratio))

    def _resolve_geometry(self, saved_geom: str | None) -> str:
        rects = monitor_work_areas()
        parsed = _parse_geom(saved_geom)
        if parsed is None:
            raw = f"{self._def_w}x{self._def_h}"
        else:
            w, h, x, y = parsed
            w = max(self._min_w, w)
            h = max(self._min_h, h)
            raw = f"{w}x{h}" if (x is None or y is None) else f"{w}x{h}+{x}+{y}"
        return clamp_geometry(raw, rects)

    def _dispatch(self, fn) -> None:
        if self._closing:
            return
        try:
            self.root.after(0, fn)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # UI construction & rendering
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self._container = tk.Frame(self.root, bg=BG_WINDOW, highlightthickness=0, bd=0)
        self._container.pack(fill="both", expand=True, padx=1, pady=1)

        # Header bar: icon + "Usage" on left, ↻ — ✕ on right.
        self._header = tk.Frame(self._container, bg=BG_WINDOW, highlightthickness=0, bd=0)
        self._header.pack(fill="x", side="top")

        self._header_left = tk.Frame(self._header, bg=BG_WINDOW, highlightthickness=0, bd=0)
        self._header_left.pack(side="left", anchor="w")

        self._icon_label = tk.Label(
            self._header_left,
            bg=BG_WINDOW,
            bd=0,
            highlightthickness=0,
        )
        self._icon_label.pack(side="left", anchor="center")

        self._title_label = tk.Label(
            self._header_left,
            text="Usage",
            bg=BG_WINDOW,
            fg=FG_PRIMARY,
            bd=0,
            highlightthickness=0,
        )
        self._title_label.pack(side="left", anchor="center")

        self._header_right = tk.Frame(self._header, bg=BG_WINDOW, highlightthickness=0, bd=0)
        self._header_right.pack(side="right", anchor="e")

        self._btn_refresh = self._make_header_button("↻", self.refresh, is_close=False)
        self._btn_minimize = self._make_header_button("—", self.minimize_window, is_close=False)
        self._btn_close = self._make_header_button("✕", self.close_button_clicked, is_close=True)

        # Body area for quota groups or single-line status/error.
        self._body = tk.Frame(self._container, bg=BG_WINDOW, highlightthickness=0, bd=0)
        self._body.pack(fill="both", expand=True, side="top")

        # Subtle bottom-right resize cue.
        self._grip_canvas = tk.Canvas(
            self._container,
            bg=BG_WINDOW,
            highlightthickness=0,
            bd=0,
            cursor="size_nw_se",
        )
        self._grip_canvas.place(relx=1.0, rely=1.0, anchor="se")

        self._apply_chrome_metrics()

    def _make_header_button(self, text: str, command, *, is_close: bool) -> tk.Label:
        lbl = tk.Label(
            self._header_right,
            text=text,
            bg=BG_WINDOW,
            fg=FG_BTN,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            anchor="center",
        )
        lbl.pack(side="left")
        self._button_widgets.add(lbl)

        hover_bg = BG_CLOSE_HOVER if is_close else BG_BTN_HOVER
        hover_fg = FG_CLOSE_HOVER if is_close else FG_BTN_HOVER

        def _on_enter(_e):
            if lbl is self._btn_refresh and self._refreshing:
                lbl.configure(bg=hover_bg)
            else:
                lbl.configure(bg=hover_bg, fg=hover_fg)

        def _on_leave(_e):
            if lbl is self._btn_refresh:
                if self._refreshing:
                    lbl.configure(bg=BG_WINDOW)
                else:
                    lbl.configure(bg=BG_WINDOW, fg=self._refresh_idle_fg())
            else:
                lbl.configure(bg=BG_WINDOW, fg=FG_BTN)

        def _on_press(_e):
            self._pressed_button = lbl
            self._interaction_mode = None
            return "break"

        def _on_click(e):
            was_pressed = self._pressed_button is lbl
            self._pressed_button = None
            if not was_pressed or self._interaction_mode is not None:
                return None
            # Only trigger if pointer is still inside the button bounds.
            if 0 <= e.x <= lbl.winfo_width() and 0 <= e.y <= lbl.winfo_height():
                command()
            return "break"

        lbl.bind("<Enter>", _on_enter)
        lbl.bind("<Leave>", _on_leave)
        lbl.bind("<ButtonPress-1>", _on_press)
        lbl.bind("<ButtonRelease-1>", _on_click)
        return lbl

    def _apply_chrome_metrics(self) -> None:
        pad_x = self._px(14)
        pad_top = self._px(9)
        pad_bottom = self._px(5)
        self._header.pack_configure(padx=pad_x, pady=(pad_top, pad_bottom))

        icon_photo = load_header_icon(
            self._assets,
            scale=self._scale * self._content_scale,
            logical_px=14,
            master=self.root,
        )
        self._header_icon_ref = icon_photo
        if icon_photo is not None:
            self._icon_label.configure(image=icon_photo)
            self._icon_label.pack_configure(padx=(0, self._px(6)))
        else:
            self._icon_label.configure(image="")
            self._icon_label.pack_configure(padx=(0, 0))

        self._title_label.configure(font=self._font(12, bold=True))

        btn_font = self._font(11)
        btn_px = self._px(5)
        btn_py = self._px(1)
        for btn in (self._btn_refresh, self._btn_minimize, self._btn_close):
            btn.configure(font=btn_font, padx=btn_px, pady=btn_py)
            btn.pack_configure(padx=(self._px(1), 0))

        self._body.pack_configure(padx=pad_x, pady=(0, self._px(6)))

        # Redraw subtle corner grip.
        g = max(8, self._px(10))
        self._grip_canvas.configure(width=g, height=g)
        self._grip_canvas.delete("all")
        self._grip_canvas.create_line(g - 3, g - 1, g - 1, g - 3, fill=FG_GRIP)
        self._grip_canvas.create_line(g - 7, g - 1, g - 1, g - 7, fill=FG_GRIP)

    def _render_body(self) -> None:
        for child in self._body.winfo_children():
            child.destroy()
        self._photo_refs.clear()

        if not self._groups:
            msg = self._error_message or (
                "Loading..." if (self._refreshing or self._initial_loading) else "No usage data"
            )
            fg = FG_ERROR if self._error_message else FG_MUTED
            holder = tk.Frame(self._body, bg=BG_WINDOW, highlightthickness=0, bd=0)
            holder.pack(fill="both", expand=True)
            lbl = tk.Label(
                holder,
                text=msg,
                bg=BG_WINDOW,
                fg=fg,
                font=self._font(11),
                anchor="center",
                justify="center",
            )
            lbl.pack(expand=True)
            tk.Misc.lift(self._grip_canvas)
            return

        total_rows = sum(len(g.get("buckets") or []) for g in self._groups)
        compact = total_rows > 4 or len(self._groups) > 2

        group_title_font = self._font(10.5 if compact else 11, bold=True)
        label_font = self._font(10.5 if compact else 11)
        sub_font = self._font(9 if compact else 9.5)
        pct_font = self._font(10.5 if compact else 11, bold=True)

        ring_logical = 16 if compact else 18
        ring_scale = self._scale * self._content_scale
        row_pady = self._px(1 if compact else 3)
        group_gap = self._px(3 if compact else 7)

        for idx, group in enumerate(self._groups):
            if idx > 0:
                divider = tk.Frame(self._body, bg=BG_DIVIDER, height=1, highlightthickness=0, bd=0)
                divider.pack(fill="x", pady=(group_gap, group_gap))

            group_name = str(group.get("name") or "").strip()
            if group_name:
                g_lbl = tk.Label(
                    self._body,
                    text=group_name,
                    bg=BG_WINDOW,
                    fg=FG_GROUP,
                    font=group_title_font,
                    anchor="w",
                    bd=0,
                    pady=0,
                    highlightthickness=0,
                )
                g_lbl.pack(fill="x", pady=(0, self._px(1 if compact else 2)))

            for bucket in group.get("buckets") or []:
                row = tk.Frame(self._body, bg=BG_WINDOW, highlightthickness=0, bd=0)
                row.pack(fill="x", pady=row_pady)

                left = tk.Frame(row, bg=BG_WINDOW, highlightthickness=0, bd=0)
                left.pack(side="left", fill="x", expand=True)

                b_label = str(bucket.get("label") or bucket.get("id") or "").strip()
                lbl_top = tk.Label(
                    left,
                    text=b_label,
                    bg=BG_WINDOW,
                    fg=FG_SECONDARY,
                    font=label_font,
                    anchor="w",
                    bd=0,
                    pady=0,
                    highlightthickness=0,
                )
                lbl_top.pack(fill="x", anchor="w")

                reset_line = _format_reset_line(bucket.get("reset_text"))
                if reset_line:
                    lbl_sub = tk.Label(
                        left,
                        text=reset_line,
                        bg=BG_WINDOW,
                        fg=FG_MUTED,
                        font=sub_font,
                        anchor="w",
                        bd=0,
                        pady=0,
                        highlightthickness=0,
                    )
                    lbl_sub.pack(fill="x", anchor="w")

                right = tk.Frame(row, bg=BG_WINDOW, highlightthickness=0, bd=0)
                right.pack(side="right", anchor="center", padx=(self._px(6), 0))

                frac = float(bucket.get("fraction", 0.0))
                if "percent" in bucket and bucket["percent"] is not None:
                    pct = int(bucket["percent"])
                else:
                    pct = int(max(0.0, min(1.0, frac)) * 100 + 0.5)

                lbl_pct = tk.Label(
                    right,
                    text=f"{pct}% left",
                    bg=BG_WINDOW,
                    fg=FG_PRIMARY,
                    font=pct_font,
                    anchor="e",
                    bd=0,
                    highlightthickness=0,
                )
                lbl_pct.pack(side="left", anchor="center", padx=(0, self._px(7)))

                photo = ring_image(frac, ring_logical, ring_scale, master=self.root)
                self._photo_refs.append(photo)
                lbl_ring = tk.Label(
                    right,
                    image=photo,
                    bg=BG_WINDOW,
                    bd=0,
                    highlightthickness=0,
                )
                lbl_ring.pack(side="right", anchor="center")

        tk.Misc.lift(self._grip_canvas)

    # ------------------------------------------------------------------
    # Drag & resize handling (reflow on ButtonRelease, zero flicker)
    # ------------------------------------------------------------------

    def _bind_events(self) -> None:
        self.root.bind_all("<Motion>", self._on_motion, add="+")
        self.root.bind_all("<ButtonPress-1>", self._on_button_press, add="+")
        self.root.bind_all("<B1-Motion>", self._on_b1_motion, add="+")
        self.root.bind_all("<ButtonRelease-1>", self._on_button_release, add="+")
        self.root.bind("<Map>", self._on_root_map)
        self.root.protocol("WM_DELETE_WINDOW", self.close_button_clicked)

    def _hit_test_edge(self, event: tk.Event) -> str | None:
        if event.widget in self._button_widgets:
            return None
        if event.widget is self._grip_canvas:
            return "se"
        try:
            rx = event.x_root - self.root.winfo_rootx()
            ry = event.y_root - self.root.winfo_rooty()
            w = self.root.winfo_width()
            h = self.root.winfo_height()
        except Exception:
            return None

        grip = max(6, int(round(6 * self._scale)))
        corner = max(14, int(round(14 * self._scale)))

        if rx >= w - corner and ry >= h - corner:
            return "se"
        if rx <= corner and ry >= h - corner:
            return "sw"
        if rx >= w - corner and ry <= corner:
            return "ne"
        if rx <= corner and ry <= corner:
            return "nw"
        if rx >= w - grip:
            return "e"
        if rx <= grip:
            return "w"
        if ry >= h - grip:
            return "s"
        if ry <= grip:
            return "n"
        return None

    def _on_motion(self, event: tk.Event) -> None:
        if self._interaction_mode is not None:
            return
        if event.widget in self._button_widgets:
            return
        edge = self._hit_test_edge(event)
        cursor = _EDGE_CURSORS.get(edge, "") if edge else ""
        try:
            if str(self.root.cget("cursor")) != cursor:
                self.root.configure(cursor=cursor)
        except Exception:
            pass

    def _on_button_press(self, event: tk.Event) -> None:
        if event.widget in self._button_widgets:
            self._interaction_mode = None
            return
        edge = self._hit_test_edge(event)
        self._interaction_mode = edge if edge else "drag"
        self._drag_origin = (
            event.x_root,
            event.y_root,
            self.root.winfo_x(),
            self.root.winfo_y(),
            self.root.winfo_width(),
            self.root.winfo_height(),
        )

    def _on_b1_motion(self, event: tk.Event) -> None:
        mode = self._interaction_mode
        if not mode:
            return
        sx, sy, wx, wy, ww, wh = self._drag_origin
        dx = event.x_root - sx
        dy = event.y_root - sy

        if mode == "drag":
            self.root.geometry(f"{ww}x{wh}+{wx + dx}+{wy + dy}")
            return

        nw, nh, nx, ny = ww, wh, wx, wy
        if "e" in mode:
            nw = max(self._min_w, ww + dx)
        if "s" in mode:
            nh = max(self._min_h, wh + dy)
        if "w" in mode:
            candidate_w = ww - dx
            if candidate_w < self._min_w:
                nx = wx + (ww - self._min_w)
                nw = self._min_w
            else:
                nx = wx + dx
                nw = candidate_w
        if "n" in mode:
            candidate_h = wh - dy
            if candidate_h < self._min_h:
                ny = wy + (wh - self._min_h)
                nh = self._min_h
            else:
                ny = wy + dy
                nh = candidate_h

        self.root.geometry(f"{nw}x{nh}+{nx}+{ny}")

    def _on_button_release(self, _event: tk.Event) -> None:
        mode = self._interaction_mode
        if not mode:
            return
        self._interaction_mode = None
        try:
            self.root.configure(cursor="")
        except Exception:
            pass

        self.root.update_idletasks()
        cur_geom = self.root.geometry()
        clamped = clamp_geometry(cur_geom, monitor_work_areas())
        if clamped != cur_geom:
            self.root.geometry(clamped)
            self.root.update_idletasks()
        self._last_geometry = clamped
        save_state(geometry=clamped)

        if mode != "drag":
            new_scale = self._compute_content_scale(clamped)
            if abs(new_scale - self._content_scale) > 0.01:
                self._content_scale = new_scale
                self._apply_chrome_metrics()
                self._render_body()

    # ------------------------------------------------------------------
    # Window lifecycle: minimize, restore, hide-to-tray, topmost, reset
    # ------------------------------------------------------------------

    def minimize_window(self) -> None:
        """Minimize frameless window to taskbar without titlebar flicker or icon loss."""
        if self._is_minimized or not self._visible_flag:
            return
        self._last_geometry = self.root.geometry()
        self._is_minimized = True
        self._minimizing_guard = True
        self._visible_flag = False
        save_state(geometry=self._last_geometry, minimized=True, hidden=False)

        try:
            self.root.attributes("-alpha", 0.0)
        except Exception:
            pass
        self.root.withdraw()
        self.root.overrideredirect(False)
        self.root.update_idletasks()
        apply_window_icon(self.root, self._ico_path)
        self.root.iconify()
        self.root.update_idletasks()
        apply_window_icon(self.root, self._ico_path)
        self.root.after(200, self._clear_minimizing_guard)

    def _clear_minimizing_guard(self) -> None:
        self._minimizing_guard = False

    def _on_root_map(self, event: tk.Event) -> None:
        if event.widget is not self.root:
            return
        if not self._is_minimized or self._minimizing_guard:
            return
        try:
            if self.root.state() != "normal":
                return
        except Exception:
            return
        self._restore_from_minimized()

    def _restore_from_minimized(self) -> None:
        self._is_minimized = False
        self._minimizing_guard = False

        self.root.withdraw()
        set_app_user_model_id(APP_USER_MODEL_ID)
        self.root.overrideredirect(True)
        clamped = self._resolve_geometry(self._last_geometry)
        self._last_geometry = clamped
        self.root.geometry(clamped)
        self.root.update_idletasks()
        apply_frameless_style(self.root)
        apply_window_icon(self.root, self._ico_path)
        self.root.attributes("-topmost", self._topmost_flag)
        self.root.deiconify()
        try:
            self.root.attributes("-alpha", 1.0)
        except Exception:
            pass
        self.root.update_idletasks()
        apply_frameless_style(self.root)
        apply_window_icon(self.root, self._ico_path)
        self.root.lift()
        self._bring_to_front()

        self._visible_flag = True
        save_state(geometry=clamped, minimized=False, hidden=False)

    def _bring_to_front(self) -> None:
        try:
            self.root.lift()
            if not self._topmost_flag:
                self.root.attributes("-topmost", True)
                self.root.after(50, lambda: self.root.attributes("-topmost", self._topmost_flag))
            self.root.focus_force()
        except Exception:
            pass

    def hide_to_tray(self) -> None:
        if self._visible_flag and not self._is_minimized:
            self._last_geometry = self.root.geometry()
        self._visible_flag = False
        self._is_minimized = False
        self.root.withdraw()
        save_state(geometry=self._last_geometry, hidden=True, minimized=False)

    def close_button_clicked(self) -> None:
        if self._no_tray:
            self.exit_app()
        else:
            self.hide_to_tray()

    def show_window(self) -> None:
        if self._is_minimized:
            self._restore_from_minimized()
            return
        if not self._visible_flag:
            clamped = self._resolve_geometry(self._last_geometry)
            self._last_geometry = clamped
            set_app_user_model_id(APP_USER_MODEL_ID)
            self.root.overrideredirect(True)
            self.root.geometry(clamped)
            self.root.update_idletasks()
            apply_frameless_style(self.root)
            apply_window_icon(self.root, self._ico_path)
            self.root.attributes("-topmost", self._topmost_flag)
            self.root.deiconify()
            try:
                self.root.attributes("-alpha", 1.0)
            except Exception:
                pass
            self.root.update_idletasks()
            apply_frameless_style(self.root)
            apply_window_icon(self.root, self._ico_path)
            self._visible_flag = True
            save_state(geometry=clamped, hidden=False, minimized=False)
        self._bring_to_front()

    def toggle_visibility(self) -> None:
        if self._visible_flag and not self._is_minimized:
            self.hide_to_tray()
        else:
            self.show_window()

    def toggle_topmost(self) -> None:
        self._topmost_flag = not self._topmost_flag
        try:
            self.root.attributes("-topmost", self._topmost_flag)
        except Exception:
            pass
        save_state(topmost=self._topmost_flag)

    def reset_position(self) -> None:
        target = self._resolve_geometry(None)
        self._last_geometry = target
        self._content_scale = 1.0
        if self._is_minimized or not self._visible_flag:
            self.show_window()
        self.root.geometry(target)
        self.root.update_idletasks()
        self._apply_chrome_metrics()
        self._render_body()
        self.root.geometry(target)
        self.root.update_idletasks()
        self._bring_to_front()
        save_state(geometry=target, hidden=False, minimized=False)

    def exit_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._pulse_after_id:
            try:
                self.root.after_cancel(self._pulse_after_id)
            except Exception:
                pass
            self._pulse_after_id = None
        if self._auto_refresh_after_id:
            try:
                self.root.after_cancel(self._auto_refresh_after_id)
            except Exception:
                pass
            self._auto_refresh_after_id = None
        self._cancel_retry()
        self._cancel_watchdog()

        if self._visible_flag and not self._is_minimized:
            try:
                self.root.update_idletasks()
                self._last_geometry = self.root.geometry()
            except Exception:
                pass
        try:
            save_state(geometry=self._last_geometry, topmost=self._topmost_flag)
        except Exception:
            pass

        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
            self._tray = None

        try:
            release_single_instance()
        except Exception:
            pass

        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Background quota refresh & subtle loading indicator
    # ------------------------------------------------------------------

    def _schedule_auto_refresh(self) -> None:
        if self._closing:
            return
        self._auto_refresh_after_id = self.root.after(
            AUTO_REFRESH_INTERVAL_MS, self._on_auto_refresh
        )

    def _on_auto_refresh(self) -> None:
        self._auto_refresh_after_id = None
        if self._closing:
            return
        self.refresh()
        self._schedule_auto_refresh()

    def _refresh_idle_fg(self) -> str:
        if self._stale_warning or self._cache_stale:
            return FG_STALE
        return FG_BTN

    def _apply_refresh_idle_style(self) -> None:
        if self._refreshing:
            return
        try:
            self._btn_refresh.configure(fg=self._refresh_idle_fg())
        except Exception:
            pass

    def _cancel_retry(self) -> None:
        if self._retry_after_id:
            try:
                self.root.after_cancel(self._retry_after_id)
            except Exception:
                pass
            self._retry_after_id = None

    def _schedule_retry(self) -> None:
        if self._closing:
            return
        self._cancel_retry()
        if self._retry_count >= len(RETRY_BACKOFF_MS):
            return
        delay_ms = RETRY_BACKOFF_MS[self._retry_count]
        self._retry_count += 1
        self._retry_after_id = self.root.after(delay_ms, self._on_retry_timer)

    def _on_retry_timer(self) -> None:
        self._retry_after_id = None
        if self._closing:
            return
        self.refresh(_from_retry=True)

    def _cancel_watchdog(self) -> None:
        if self._watchdog_after_id:
            try:
                self.root.after_cancel(self._watchdog_after_id)
            except Exception:
                pass
            self._watchdog_after_id = None

    def _start_refresh_watchdog(self, gen: int) -> None:
        self._cancel_watchdog()
        watchdog_ms = int((REFRESH_TIMEOUT_SEC + WATCHDOG_GRACE_SEC) * 1000)
        self._watchdog_after_id = self.root.after(
            watchdog_ms, lambda g=gen: self._on_refresh_watchdog(g)
        )

    def _on_refresh_watchdog(self, gen: int) -> None:
        self._watchdog_after_id = None
        if self._closing or not self._refreshing or gen != self._refresh_gen:
            return
        # Advance generation so any late reply from the stuck worker is discarded.
        self._refresh_gen += 1
        self._on_refresh_error("Timeout", gen=self._refresh_gen)

    def _start_loading_indicator(self) -> None:
        self._pulse_step = 0
        self._tick_loading_indicator()

    def _tick_loading_indicator(self) -> None:
        if self._closing or not self._refreshing:
            self._pulse_after_id = None
            try:
                self._btn_refresh.configure(fg=self._refresh_idle_fg())
            except Exception:
                pass
            return
        color = FG_LOADING_A if (self._pulse_step % 2 == 0) else FG_LOADING_B
        self._pulse_step += 1
        try:
            self._btn_refresh.configure(fg=color)
        except Exception:
            pass
        self._pulse_after_id = self.root.after(350, self._tick_loading_indicator)

    def _stop_loading_indicator(self) -> None:
        if self._pulse_after_id:
            try:
                self.root.after_cancel(self._pulse_after_id)
            except Exception:
                pass
            self._pulse_after_id = None
        try:
            self._btn_refresh.configure(fg=self._refresh_idle_fg())
        except Exception:
            pass

    def _update_tray_tooltip(self) -> None:
        if self._tray is None:
            return
        if self._groups:
            tip = summary_text(self._groups) or APP_NAME
            if self._stale_warning:
                detail = self._last_error or "refresh failed"
                tip = f"{tip} (stale · {detail})"
            elif self._cache_stale:
                tip = f"{tip} (stale)"
        elif self._error_message:
            tip = f"{APP_NAME} — {self._error_message}"
        else:
            tip = APP_NAME
        self._tray.set_tooltip(tip)

    def refresh(self, *, _from_retry: bool = False) -> None:
        """Fetch fresh quota in a background worker thread without blocking Tk."""
        if self._refreshing or self._closing:
            return
        self._cancel_retry()
        if not _from_retry:
            self._retry_count = 0
        self._refreshing = True
        self._refresh_gen += 1
        gen = self._refresh_gen
        self._start_loading_indicator()
        self._start_refresh_watchdog(gen)
        if not self._groups:
            self._error_message = None
            self._render_body()

        worker = threading.Thread(
            target=self._refresh_worker,
            args=(gen,),
            name="AntigravityUsageRefresh",
            daemon=True,
        )
        worker.start()

    def _refresh_worker(self, gen: int) -> None:
        try:
            groups = fetch_usage(timeout=REFRESH_TIMEOUT_SEC)
            self._dispatch(lambda g=groups, rgen=gen: self._on_refresh_success(g, gen=rgen))
        except Exception as exc:
            msg = _short_error_message(exc)
            self._dispatch(lambda m=msg, rgen=gen: self._on_refresh_error(m, gen=rgen))

    def _on_refresh_success(
        self, groups: list[dict[str, Any]], *, gen: int | None = None
    ) -> None:
        if self._closing:
            return
        if gen is not None and gen != self._refresh_gen:
            return
        self._cancel_watchdog()
        self._cancel_retry()
        self._retry_count = 0
        self._initial_loading = False
        self._refreshing = False
        if groups:
            self._groups = groups
            self._error_message = None
            self._last_error = None
            self._cache_stale = False
            self._stale_warning = False
        elif not self._groups:
            self._error_message = "No usage data"
        self._stop_loading_indicator()
        self._render_body()
        self._update_tray_tooltip()

    def _on_refresh_error(self, message: str, *, gen: int | None = None) -> None:
        if self._closing:
            return
        if gen is not None and gen != self._refresh_gen:
            return
        self._cancel_watchdog()
        self._initial_loading = False
        self._refreshing = False
        self._last_error = message
        if self._groups:
            # Keep cached data visible, but surface stale warning + fast retry.
            self._stale_warning = True
            self._stop_loading_indicator()
            self._update_tray_tooltip()
            self._schedule_retry()
            return
        self._stale_warning = False
        self._error_message = message
        self._stop_loading_indicator()
        self._render_body()
        self._update_tray_tooltip()
        self._schedule_retry()

    def run(self) -> int:
        try:
            self.root.mainloop()
        finally:
            if not self._closing:
                self.exit_app()
        return 0
