"""Anti-aliased Pillow ring gauges and DPI-aware icon loading for Antigravity Usage."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageColor, ImageDraw, ImageTk

COLOR_GREEN = "#5EA84F"
COLOR_AMBER = "#D99B26"
COLOR_RED = "#E05252"
COLOR_TRACK = "#4A4D52"

SUPERSAMPLE = 4

try:
    _LANCZOS = Image.Resampling.LANCZOS
except AttributeError:  # pragma: no cover - Pillow < 9.1 fallback
    _LANCZOS = Image.LANCZOS  # type: ignore[attr-defined]


def _clamp_fraction(fraction: float) -> float:
    try:
        value = float(fraction)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(value) or math.isinf(value):
        return 0.0
    return max(0.0, min(1.0, value))


def ring_color(fraction: float) -> str:
    """Return the semantic hex color for a remaining quota fraction in [0, 1].

    - ``<= 10%``: red (``#E05252``)
    - ``<= 25%``: amber (``#D99B26``)
    - ``> 25%``: green (``#5EA84F``)
    """
    frac = _clamp_fraction(fraction)
    if frac <= 0.10 + 1e-9:
        return COLOR_RED
    if frac <= 0.25 + 1e-9:
        return COLOR_AMBER
    return COLOR_GREEN


def _to_rgba(color: str | tuple[int, int, int] | tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    if isinstance(color, str):
        rgb = ImageColor.getrgb(color)
        if len(rgb) == 4:
            return rgb  # type: ignore[return-value]
        return (rgb[0], rgb[1], rgb[2], 255)
    if len(color) == 4:
        return (int(color[0]), int(color[1]), int(color[2]), int(color[3]))
    return (int(color[0]), int(color[1]), int(color[2]), 255)


def render_ring_pil(
    fraction: float,
    size_px: int = 18,
    scale: float = 1.0,
    *,
    bg: str | tuple[int, int, int] | None = None,
) -> Image.Image:
    """Render an anti-aliased quota ring as a Pillow RGBA image using 4x supersampling."""
    frac = _clamp_fraction(fraction)
    safe_scale = max(0.5, float(scale))
    out_px = max(8, int(round(max(1, int(size_px)) * safe_scale)))

    hi_px = out_px * SUPERSAMPLE
    bg_rgba = _to_rgba(bg) if bg is not None else (0, 0, 0, 0)
    img = Image.new("RGBA", (hi_px, hi_px), bg_rgba)
    draw = ImageDraw.Draw(img)

    # Leave a small AA margin so outer edges never clip against the bitmap bounds.
    margin = max(2, int(round(SUPERSAMPLE * 0.75)))
    stroke = max(SUPERSAMPLE * 2, int(round(out_px * 0.175 * SUPERSAMPLE)))
    # Ensure ring has a clean inner opening even at tiny sizes.
    max_stroke = max(SUPERSAMPLE, (hi_px - 2 * margin) // 3)
    stroke = min(stroke, max_stroke)

    bbox = [margin, margin, hi_px - 1 - margin, hi_px - 1 - margin]
    track_rgba = _to_rgba(COLOR_TRACK)
    fg_rgba = _to_rgba(ring_color(frac))

    # Full background track ring.
    draw.ellipse(bbox, outline=track_rgba, width=stroke)

    # Progress arc starting at 12 o'clock (-90 deg), sweeping clockwise.
    if frac >= 0.9999:
        draw.ellipse(bbox, outline=fg_rgba, width=stroke)
    elif frac > 0.0:
        sweep = frac * 360.0
        start_deg = -90.0
        end_deg = start_deg + sweep
        draw.arc(bbox, start=start_deg, end=end_deg, fill=fg_rgba, width=stroke)

        # Rounded endcaps for crisp, smooth arc terminations.
        cx = (bbox[0] + bbox[2]) / 2.0
        cy = (bbox[1] + bbox[3]) / 2.0
        mid_r = ((bbox[2] - bbox[0]) - stroke) / 2.0
        cap_r = max(1.0, (stroke - 1) / 2.0)
        for deg in (start_deg, end_deg):
            rad = math.radians(deg)
            px = cx + mid_r * math.cos(rad)
            py = cy + mid_r * math.sin(rad)
            draw.ellipse(
                [px - cap_r, py - cap_r, px + cap_r, py + cap_r],
                fill=fg_rgba,
            )

    return img.resize((out_px, out_px), _LANCZOS)


def ring_image(
    fraction: float,
    size_px: int = 18,
    scale: float = 1.0,
    *,
    bg: str | tuple[int, int, int] | None = None,
    master: Any = None,
) -> ImageTk.PhotoImage:
    """Return a Tk-compatible ``PhotoImage`` of a 4x supersampled anti-aliased quota ring."""
    pil_img = render_ring_pil(fraction, size_px=size_px, scale=scale, bg=bg)
    if master is not None:
        return ImageTk.PhotoImage(pil_img, master=master)
    return ImageTk.PhotoImage(pil_img)


def load_header_icon(
    assets_dir: Path,
    scale: float = 1.0,
    *,
    logical_px: int = 14,
    master: Any = None,
) -> ImageTk.PhotoImage | None:
    """Load the crispest header icon PNG for the given DPI ``scale``.

    Uses ``header_icon_14.png`` at 100% scale and ``header_icon_28.png`` at
    higher DPI (downsampled with ``LANCZOS`` for fractional scales like 125%/150%).
    """
    safe_scale = max(0.5, float(scale))
    target_px = max(10, int(round(logical_px * safe_scale)))

    icon_28 = Path(assets_dir) / "header_icon_28.png"
    icon_14 = Path(assets_dir) / "header_icon_14.png"

    if target_px <= 14 and icon_14.exists():
        chosen = icon_14
    elif icon_28.exists():
        chosen = icon_28
    elif icon_14.exists():
        chosen = icon_14
    else:
        return None

    try:
        with Image.open(chosen) as raw:
            img = raw.convert("RGBA")
        if img.size != (target_px, target_px):
            img = img.resize((target_px, target_px), _LANCZOS)
        if master is not None:
            return ImageTk.PhotoImage(img, master=master)
        return ImageTk.PhotoImage(img)
    except Exception:
        return None
