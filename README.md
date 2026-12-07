# Antigravity Usage

A small always-available Windows desktop widget that shows your Antigravity quota usage (Weekly / 5h limits, time to reset) at a glance.

![Antigravity Usage preview](assets/preview.png)

> **Disclaimer:** this is an unofficial community project. It is not affiliated with, endorsed by, or sponsored by Google.

## Requirements

- Windows 10/11
- Python 3.10+ (only when installing from source)
- Antigravity CLI (`agy >= 1.5.22`) installed and on `PATH`, with an active Google sign-in. A raw Gemini API key is **not** supported.

## Installation

### From source

```powershell
pip install .
python -m antigravity_usage_widget
```

### Portable release

Download `AntigravityUsage-<version>-win64.zip` from the Releases page, extract it, and run `Antigravity Usage.exe`. Verify the download against the published SHA-256 if desired:

```powershell
Get-FileHash .\AntigravityUsage-<version>-win64.zip -Algorithm SHA256
```

## Controls

| Control | Action |
| --- | --- |
| `↻` | Refresh usage now |
| `—` | Minimize |
| `✕` | Hide to the system tray (the app keeps running) |
| Tray icon click | Show / hide the widget |
| Tray menu | Show/Hide, Refresh, Always on top, Reset size and position, Exit |

Drag the window from the header or body; resize from any edge or the bottom-right corner.

### Command-line flags

| Flag | Effect |
| --- | --- |
| `--reset` | Reset saved size and position |
| `--no-tray` | Run without a tray icon |
| `--version` | Print the version and exit |

Only one instance runs at a time; launching again brings the existing one forward.

## Privacy and latency

- Everything runs locally. The widget only calls `agy usage --json`; it does not store credentials or tokens and sends nothing anywhere itself.
- A cold `agy usage --json` call can take roughly 30–45 s. The last result is cached locally in `%APPDATA%\AntigravityUsage\` so the widget shows data immediately on start and refreshes in the background.

## Building the portable release

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install . pyinstaller
.\scripts\build.ps1
```

Produces `dist\AntigravityUsage-<version>-win64.zip` and prints its SHA-256.

## License

[MIT](LICENSE)
