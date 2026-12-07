"""Tests for persistent state and multi-monitor geometry clamping."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from antigravity_usage_widget import paths, state


@pytest.fixture
def isolated_appdata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    return tmp_path / paths.APP_DATA_FOLDER_NAME


def test_load_state_defaults_when_missing(isolated_appdata: Path) -> None:
    loaded = state.load_state()
    assert loaded == {
        "geometry": None,
        "minimized": False,
        "hidden": False,
        "topmost": False,
    }


def test_save_and_load_state_roundtrip(isolated_appdata: Path) -> None:
    state.save_state(geometry="300x240+120+80", topmost=True)
    loaded = state.load_state()
    assert loaded == {
        "geometry": "300x240+120+80",
        "minimized": False,
        "hidden": False,
        "topmost": True,
    }

    # Partial update preserves existing keys
    state.save_state(hidden=True, minimized=True)
    loaded2 = state.load_state()
    assert loaded2 == {
        "geometry": "300x240+120+80",
        "minimized": True,
        "hidden": True,
        "topmost": True,
    }


def test_load_state_handles_corrupt_json(isolated_appdata: Path) -> None:
    isolated_appdata.mkdir(parents=True, exist_ok=True)
    (isolated_appdata / "state.json").write_text("{not valid json", encoding="utf-8")
    assert state.load_state() == state.DEFAULT_STATE


def test_load_state_handles_non_dict_json(isolated_appdata: Path) -> None:
    isolated_appdata.mkdir(parents=True, exist_ok=True)
    (isolated_appdata / "state.json").write_text(json.dumps(["a", "b"]), encoding="utf-8")
    assert state.load_state() == state.DEFAULT_STATE


def test_clamp_geometry_inside_single_monitor() -> None:
    rects = [(0, 0, 1920, 1040)]
    assert state.clamp_geometry("278x228+100+200", rects) == "278x228+100+200"


def test_clamp_geometry_offscreen_right_and_bottom() -> None:
    rects = [(0, 0, 1920, 1040)]
    assert state.clamp_geometry("278x228+5000+3000", rects) == "278x228+1642+812"


def test_clamp_geometry_offscreen_negative_single_monitor() -> None:
    rects = [(0, 0, 1920, 1040)]
    assert state.clamp_geometry("278x228+-500+-300", rects) == "278x228+0+0"


def test_clamp_geometry_multi_monitor_left_negative_coords() -> None:
    # Primary at 0..1920, secondary to the left at -1920..0
    rects = [(0, 0, 1920, 1040), (-1920, 0, 0, 1040)]
    assert state.clamp_geometry("278x228+-800+150", rects) == "278x228+-800+150"
    # Slightly past left edge of secondary monitor clamps to -1920
    assert state.clamp_geometry("278x228+-2100+150", rects) == "278x228+-1920+150"


def test_clamp_geometry_disconnected_monitor_returns_to_nearest_visible() -> None:
    # Previously on a monitor at x=2500, now only primary exists
    rects = [(0, 0, 1920, 1040)]
    assert state.clamp_geometry("278x228+2500+120", rects) == "278x228+1642+120"


def test_clamp_geometry_oversized_window_shrinks_to_work_area() -> None:
    rects = [(0, 0, 800, 600)]
    assert state.clamp_geometry("1200x900+50+50", rects) == "800x600+0+0"


def test_clamp_geometry_size_only_places_in_primary_work_area() -> None:
    rects = [(0, 0, 1920, 1040)]
    assert state.clamp_geometry("278x228", rects) == "278x228+1622+792"


def test_clamp_geometry_invalid_string_falls_back_cleanly() -> None:
    rects = [(0, 0, 1920, 1040)]
    assert state.clamp_geometry("garbage", rects) == "278x228+1622+792"


def test_assets_dir_source_and_meipass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Source mode
    assert paths.assets_dir().name == "assets"

    # Simulated PyInstaller _MEIPASS
    fake_assets = tmp_path / "assets"
    fake_assets.mkdir()
    monkeypatch.setattr(paths.sys, "_MEIPASS", str(tmp_path), raising=False)
    assert paths.assets_dir() == fake_assets
