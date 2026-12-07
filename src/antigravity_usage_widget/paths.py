"""Filesystem paths for Antigravity Usage (source and PyInstaller frozen builds)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DATA_FOLDER_NAME = "AntigravityUsage"


def app_data_dir() -> Path:
    """Return the per-user application data directory, creating it if needed.

    Uses ``%APPDATA%\\AntigravityUsage`` on Windows (falling back to
    ``~/.antigravity_usage`` if ``APPDATA`` is unset).
    """
    appdata = os.environ.get("APPDATA")
    if appdata:
        path = Path(appdata) / APP_DATA_FOLDER_NAME
    else:
        path = Path.home() / ".antigravity_usage"
    path.mkdir(parents=True, exist_ok=True)
    return path


def assets_dir() -> Path:
    """Return the directory containing bundled icons and visual assets.

    Works both when running from source (repo root ``assets/`` or package
    ``assets/``) and inside a PyInstaller frozen bundle via ``sys._MEIPASS``.
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        base = Path(meipass)
        for candidate in (
            base / "assets",
            base / "antigravity_usage_widget" / "assets",
        ):
            if candidate.exists():
                return candidate
        return base / "assets"

    pkg_dir = Path(__file__).resolve().parent
    for candidate in (
        pkg_dir / "assets",
        pkg_dir.parent.parent / "assets",
    ):
        if candidate.exists():
            return candidate
    return pkg_dir.parent.parent / "assets"
