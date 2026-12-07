"""Tests for anti-aliased quota ring rendering and DPI scaling."""

from __future__ import annotations

import math
import tkinter as tk

import pytest
from PIL import ImageColor

from antigravity_usage_widget.graphics import (
    COLOR_AMBER,
    COLOR_GREEN,
    COLOR_RED,
    COLOR_TRACK,
    render_ring_pil,
    ring_color,
    ring_image,
)


def _has_near_color(img, hex_color: str, *, tol: int = 24, min_alpha: int = 180) -> bool:
    tr, tg, tb = ImageColor.getrgb(hex_color)
    pixels = img.get_flattened_data() if hasattr(img, "get_flattened_data") else img.getdata()
    for r, g, b, a in pixels:
        if a >= min_alpha and abs(r - tr) <= tol and abs(g - tg) <= tol and abs(b - tb) <= tol:
            return True
    return False


@pytest.fixture(scope="module")
def tk_root():
    try:
        root = tk.Tk()
    except tk.TclError as exc:  # pragma: no cover - headless fallback
        pytest.skip(f"Tk display unavailable: {exc}")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


@pytest.mark.parametrize(
    ("fraction", "expected"),
    [
        (-0.2, COLOR_RED),
        (0.0, COLOR_RED),
        (0.05, COLOR_RED),
        (0.10, COLOR_RED),
        (0.11, COLOR_AMBER),
        (0.25, COLOR_AMBER),
        (0.26, COLOR_GREEN),
        (0.65, COLOR_GREEN),
        (1.0, COLOR_GREEN),
        (1.4, COLOR_GREEN),
        (float("nan"), COLOR_RED),
    ],
)
def test_ring_color_thresholds(fraction: float, expected: str) -> None:
    assert ring_color(fraction) == expected


@pytest.mark.parametrize("fraction", [0.0, 0.10, 0.25, 0.65, 1.0])
def test_render_ring_pil_percentages_and_colors(fraction: float) -> None:
    img = render_ring_pil(fraction, size_px=24, scale=1.0)
    assert img.mode == "RGBA"
    assert img.size == (24, 24)

    # Center must remain transparent (hollow ring, not a filled circle).
    center_rgba = img.getpixel((12, 12))
    assert center_rgba[3] == 0

    if fraction == 0.0:
        assert _has_near_color(img, COLOR_TRACK)
        assert not _has_near_color(img, COLOR_RED)
        assert not _has_near_color(img, COLOR_GREEN)
    elif math.isclose(fraction, 0.10):
        assert _has_near_color(img, COLOR_RED)
        assert _has_near_color(img, COLOR_TRACK)
    elif math.isclose(fraction, 0.25):
        assert _has_near_color(img, COLOR_AMBER)
        assert _has_near_color(img, COLOR_TRACK)
    elif math.isclose(fraction, 0.65):
        assert _has_near_color(img, COLOR_GREEN)
        assert _has_near_color(img, COLOR_TRACK)
    elif math.isclose(fraction, 1.0):
        assert _has_near_color(img, COLOR_GREEN)
        assert not _has_near_color(img, COLOR_TRACK)


@pytest.mark.parametrize(
    ("size_px", "scale", "expected_px"),
    [
        (18, 1.0, 18),
        (18, 1.25, 22),
        (18, 1.5, 27),
        (18, 2.0, 36),
        (16, 1.5, 24),
    ],
)
def test_render_ring_dpi_scaling(size_px: int, scale: float, expected_px: int) -> None:
    img = render_ring_pil(0.65, size_px=size_px, scale=scale)
    assert img.size == (expected_px, expected_px)
    assert _has_near_color(img, COLOR_GREEN)


@pytest.mark.parametrize("fraction", [0.0, 0.10, 0.25, 0.65, 1.0])
@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5, 2.0])
def test_ring_image_photoimage_dimensions(tk_root, fraction: float, scale: float) -> None:
    size_px = 18
    photo = ring_image(fraction, size_px, scale, master=tk_root)
    expected = int(round(size_px * scale))
    assert photo.width() == expected
    assert photo.height() == expected
