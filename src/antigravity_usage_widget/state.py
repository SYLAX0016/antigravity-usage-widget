"""Persistent widget window state and multi-monitor geometry clamping."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable, Sequence

from .paths import app_data_dir

STATE_FILENAME = "state.json"

DEFAULT_STATE: dict[str, Any] = {
    "geometry": None,
    "minimized": False,
    "hidden": False,
    "topmost": False,
}

_GEOM_RE = re.compile(
    r"^\s*(\d+)x(\d+)(?:\+?(-?\d+)\+?(-?\d+))?\s*$"
)

ScreenRect = tuple[int, int, int, int]


def _state_path() -> Path:
    return app_data_dir() / STATE_FILENAME


def load_state() -> dict[str, Any]:
    """Load widget state from ``%APPDATA%\\AntigravityUsage\\state.json``.

    Always returns a dict containing ``geometry``, ``minimized``, ``hidden``,
    and ``topmost``.
    """
    result = dict(DEFAULT_STATE)
    path = _state_path()
    if not path.exists():
        return result
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return result
    if not isinstance(raw, dict):
        return result

    geom = raw.get("geometry")
    if isinstance(geom, str) and geom.strip():
        result["geometry"] = geom.strip()
    elif geom is None:
        result["geometry"] = None

    for key in ("minimized", "hidden", "topmost"):
        if key in raw:
            result[key] = bool(raw[key])

    return result


def save_state(**kw: Any) -> dict[str, Any]:
    """Merge ``kw`` into persisted state and write atomically to ``state.json``."""
    state = load_state()
    for key, value in kw.items():
        if key == "geometry":
            state["geometry"] = value if (value is None or isinstance(value, str)) else str(value)
        elif key in ("minimized", "hidden", "topmost"):
            state[key] = bool(value)
        else:
            state[key] = value

    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(prefix="state_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return state


def _parse_geometry(geometry: str) -> tuple[int, int, int | None, int | None] | None:
    if not isinstance(geometry, str):
        return None
    match = _GEOM_RE.match(geometry)
    if not match:
        return None
    w = int(match.group(1))
    h = int(match.group(2))
    if w <= 0 or h <= 0:
        return None
    if match.group(3) is not None and match.group(4) is not None:
        return w, h, int(match.group(3)), int(match.group(4))
    return w, h, None, None


def _intersection_area(a: ScreenRect, b: ScreenRect) -> int:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0
    return (ix2 - ix1) * (iy2 - iy1)


def _dist_sq_point_to_rect(px: float, py: float, rect: ScreenRect) -> float:
    left, top, right, bottom = rect
    cx = min(max(px, left), right)
    cy = min(max(py, top), bottom)
    dx = px - cx
    dy = py - cy
    return dx * dx + dy * dy


def clamp_geometry(
    geometry: str,
    screen_rects: Sequence[ScreenRect] | Iterable[ScreenRect],
) -> str:
    """Clamp a Tk geometry string so the window fits fully within a visible monitor work area.

    ``screen_rects`` is a sequence of ``(left, top, right, bottom)`` rectangles,
    with the primary monitor first.
    """
    rects = [
        (int(r[0]), int(r[1]), int(r[2]), int(r[3]))
        for r in screen_rects
        if len(r) == 4 and int(r[2]) > int(r[0]) and int(r[3]) > int(r[1])
    ]
    parsed = _parse_geometry(geometry)
    if not rects:
        if parsed is None:
            return "278x228+40+40"
        w, h, x, y = parsed
        return f"{w}x{h}+{0 if x is None else x}+{0 if y is None else y}"

    if parsed is None:
        w, h, x, y = 278, 228, None, None
    else:
        w, h, x, y = parsed

    if x is None or y is None:
        target = rects[0]
        left, top, right, bottom = target
        w = min(w, max(1, right - left))
        h = min(h, max(1, bottom - top))
        margin = 20
        x = max(left, right - w - margin)
        y = max(top, bottom - h - margin)
        return f"{w}x{h}+{x}+{y}"

    win_rect: ScreenRect = (x, y, x + w, y + h)
    best_rect = rects[0]
    best_area = -1
    for rect in rects:
        area = _intersection_area(win_rect, rect)
        if area > best_area:
            best_area = area
            best_rect = rect

    if best_area <= 0:
        cx = x + w / 2.0
        cy = y + h / 2.0
        best_rect = min(rects, key=lambda r: _dist_sq_point_to_rect(cx, cy, r))

    left, top, right, bottom = best_rect
    max_w = max(1, right - left)
    max_h = max(1, bottom - top)
    w = min(w, max_w)
    h = min(h, max_h)

    x = max(left, min(x, right - w))
    y = max(top, min(y, bottom - h))

    return f"{w}x{h}+{x}+{y}"
