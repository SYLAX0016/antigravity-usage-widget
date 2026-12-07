"""PyInstaller entry point (absolute imports so the frozen app works)."""
from antigravity_usage_widget.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
