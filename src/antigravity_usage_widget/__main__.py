"""CLI and GUI entry point for Antigravity Usage."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from . import APP_NAME, __version__
from .single_instance import acquire, release, signal_existing


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="antigravity-usage",
        description=f"{APP_NAME} desktop widget",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Reset saved window size and position to defaults",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="Run without a Windows system tray icon",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Print version information and exit",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)

    if args.version:
        if sys.stdout is not None:
            print(f"{APP_NAME} {__version__}")
        return 0

    if not acquire():
        signal_existing()
        return 0

    try:
        from .app import UsageWidgetApp

        app = UsageWidgetApp(reset=args.reset, no_tray=args.no_tray)
        return app.run()
    finally:
        release()


if __name__ == "__main__":
    raise SystemExit(main())
