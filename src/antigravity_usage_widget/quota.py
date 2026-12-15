"""Quota fetching, parsing, caching, and formatting via `agy usage --json`."""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .paths import app_data_dir

CACHE_FILENAME = "cache.json"
DEFAULT_TIMEOUT = 120

_API_KEY_ENV_VARS = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTIGRAVITY_API_KEY")

_AUTH_ERROR_MARKERS = (
    "sign in",
    "signin",
    "log in",
    "login",
    "not logged in",
    "authenticate",
    "unauthenticated",
    "unauthorized",
)

_TIMEOUT_ERROR_MARKERS = (
    "context deadline exceeded",
    "deadline exceeded",
    "timed out",
    "timeout",
)


class AgyError(Exception):
    """Base error for `agy usage --json` invocation and parsing failures."""


class AgyNotFoundError(AgyError):
    """Raised when the `agy` CLI executable cannot be located."""


class AgyAuthError(AgyError):
    """Raised when `agy` requires the user to sign in with a Google session."""


class AgyTimeoutError(AgyError):
    """Raised when `agy usage --json` times out or hits an RPC deadline."""


def find_agy_executable() -> str | None:
    """Locate the `agy` executable via PATH or `%LOCALAPPDATA%\\agy\\bin\\agy.exe`."""
    found = shutil.which("agy")
    if found:
        return found
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidate = Path(local_app_data) / "agy" / "bin" / "agy.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def _parse_utc_datetime(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_reset_in(
    reset_time: str | datetime | None,
    now: datetime | str | None = None,
) -> str:
    """Format a UTC reset timestamp into a compact ``Resets in ...`` string.

    Returns ``""`` when ``reset_time`` is missing, invalid, or an unset Unix
    epoch timestamp (year <= 1970).
    """
    target = _parse_utc_datetime(reset_time)
    if target is None or target.year <= 1970:
        return ""

    now_dt = _parse_utc_datetime(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)

    total_seconds = int((target - now_dt).total_seconds())
    if total_seconds <= 0:
        return "Resets soon"
    if total_seconds < 60:
        return "Resets in <1m"

    days, rem = divmod(total_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60

    if days > 0:
        return f"Resets in {days}d {hours}h" if hours > 0 else f"Resets in {days}d"
    if hours > 0:
        return f"Resets in {hours}h {minutes}m" if minutes > 0 else f"Resets in {hours}h"
    return f"Resets in {minutes}m"


def _bucket_label(bucket: dict[str, Any]) -> str:
    window = str(bucket.get("window") or "").strip().lower()
    bid = str(bucket.get("id") or "").strip().lower()
    raw_name = str(bucket.get("name") or "").strip()
    lower_name = raw_name.lower()

    if window == "weekly" or "weekly" in bid or "weekly" in lower_name:
        return "Weekly limit"
    if window == "5h" or "5h" in bid or "five hour" in lower_name or "5-hour" in lower_name:
        return "5h limit"
    if raw_name:
        cleaned = re.sub(r"\s+remaining$", "", raw_name, flags=re.IGNORECASE).strip()
        if cleaned:
            return cleaned
    if window:
        return f"{window.capitalize()} limit"
    return bid or "Limit"


def _extract_raw_groups(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise AgyError("Unexpected agy usage payload: expected JSON object")

    command = payload.get("command")
    if isinstance(command, dict):
        data = command.get("data")
        if isinstance(data, dict) and isinstance(data.get("groups"), list):
            return data["groups"]

    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("groups"), list):
        return data["groups"]

    if isinstance(payload.get("groups"), list):
        return payload["groups"]

    status = str(payload.get("status") or "").upper()
    err_msg = str(payload.get("error") or payload.get("message") or "").strip()
    if status and status != "SUCCESS":
        lower_err = err_msg.lower()
        if any(marker in lower_err for marker in _AUTH_ERROR_MARKERS):
            raise AgyAuthError(err_msg or "Sign in required")
        raise AgyError(err_msg or f"agy usage returned status {status}")

    raise AgyError("Unexpected agy usage payload: missing quota groups")


def parse_usage_payload(
    payload: dict[str, Any],
    now: datetime | str | None = None,
) -> list[dict[str, Any]]:
    """Parse raw JSON output from `agy usage --json` into normalized quota groups.

    Each returned group has shape::

        {
            "name": str,
            "buckets": [
                {
                    "id": str,
                    "label": str,
                    "percent": int,
                    "fraction": float,
                    "reset_time": str | None,
                    "reset_text": str,
                },
                ...
            ],
        }
    """
    raw_groups = _extract_raw_groups(payload)
    parsed_groups: list[dict[str, Any]] = []

    for raw_group in raw_groups:
        if not isinstance(raw_group, dict):
            continue
        group_name = str(raw_group.get("name") or "").strip() or "Models"
        raw_buckets = raw_group.get("buckets")
        if not isinstance(raw_buckets, list):
            continue

        buckets: list[dict[str, Any]] = []
        for raw_bucket in raw_buckets:
            if not isinstance(raw_bucket, dict):
                continue
            if raw_bucket.get("disabled") is True:
                continue

            raw_frac = raw_bucket.get("remaining_fraction")
            if raw_frac is None:
                raw_frac = raw_bucket.get("remainingFraction", 0.0)
            try:
                frac = float(raw_frac)
            except (TypeError, ValueError):
                frac = 0.0
            frac = max(0.0, min(1.0, frac))
            percent = int(frac * 100 + 0.5)

            raw_reset = raw_bucket.get("reset_time")
            if raw_reset is None:
                raw_reset = raw_bucket.get("resetTime")
            reset_time: str | None = (
                str(raw_reset).strip() if isinstance(raw_reset, str) and raw_reset.strip() else None
            )
            reset_text = format_reset_in(reset_time, now=now)
            if not reset_text:
                # Normalize unset / epoch-1970 timestamps cleanly.
                parsed_dt = _parse_utc_datetime(reset_time)
                if parsed_dt is not None and parsed_dt.year <= 1970:
                    reset_time = None

            buckets.append(
                {
                    "id": str(raw_bucket.get("id") or "").strip(),
                    "label": _bucket_label(raw_bucket),
                    "percent": percent,
                    "fraction": frac,
                    "reset_time": reset_time,
                    "reset_text": reset_text,
                }
            )

        if buckets:
            parsed_groups.append({"name": group_name, "buckets": buckets})

    return parsed_groups


def _cache_path() -> Path:
    return app_data_dir() / CACHE_FILENAME


def save_cache(groups: list[dict[str, Any]]) -> None:
    """Persist normalized quota groups atomically to ``cache.json``."""
    path = _cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "groups": groups,
    }
    payload = json.dumps(record, indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(prefix="cache_", suffix=".tmp", dir=str(path.parent))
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


DEFAULT_CACHE_MAX_AGE_SECONDS = 1800.0


def load_cache_entry(
    now: datetime | str | None = None,
    max_age_seconds: float = DEFAULT_CACHE_MAX_AGE_SECONDS,
) -> dict[str, Any]:
    """Load cached quota groups along with freshness metadata from ``cache.json``.

    Returns ``{"groups": list, "updated_at": str | None, "age_seconds": float | None, "stale": bool}``.
    ``stale`` is ``True`` if ``updated_at`` is missing/invalid, ``age_seconds > max_age_seconds``,
    or any cached bucket has a valid ``reset_time <= now``.
    """
    now_dt = _parse_utc_datetime(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)

    empty: dict[str, Any] = {
        "groups": [],
        "updated_at": None,
        "age_seconds": None,
        "stale": True,
    }

    path = _cache_path()
    if not path.exists():
        return empty
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return empty

    updated_at: str | None = None
    if isinstance(raw, dict):
        raw_groups = raw.get("groups")
        raw_updated = raw.get("updated_at")
        if isinstance(raw_updated, str) and raw_updated.strip():
            updated_at = raw_updated.strip()
    elif isinstance(raw, list):
        raw_groups = raw
    else:
        return empty

    if not isinstance(raw_groups, list):
        return empty

    groups: list[dict[str, Any]] = []
    any_reset_expired = False
    for grp in raw_groups:
        if not isinstance(grp, dict) or not isinstance(grp.get("buckets"), list):
            continue
        buckets: list[dict[str, Any]] = []
        for b in grp["buckets"]:
            if not isinstance(b, dict):
                continue
            try:
                frac = max(0.0, min(1.0, float(b.get("fraction", 0.0))))
            except (TypeError, ValueError):
                frac = 0.0
            percent = int(frac * 100 + 0.5)
            reset_time = b.get("reset_time")
            reset_time_str = reset_time if isinstance(reset_time, str) else None
            if reset_time_str:
                reset_dt = _parse_utc_datetime(reset_time_str)
                if reset_dt is not None and reset_dt.year > 1970 and reset_dt <= now_dt:
                    any_reset_expired = True
                reset_text = format_reset_in(reset_time_str, now=now_dt)
            else:
                reset_text = str(b.get("reset_text") or "")
            buckets.append(
                {
                    "id": str(b.get("id") or ""),
                    "label": str(b.get("label") or "Limit"),
                    "percent": percent,
                    "fraction": frac,
                    "reset_time": reset_time_str,
                    "reset_text": reset_text,
                }
            )
        if buckets:
            groups.append({"name": str(grp.get("name") or "Models"), "buckets": buckets})

    updated_dt = _parse_utc_datetime(updated_at)
    age_seconds: float | None = None
    if updated_dt is not None:
        age_seconds = max(0.0, (now_dt - updated_dt).total_seconds())

    stale = (
        updated_at is None
        or age_seconds is None
        or age_seconds > float(max_age_seconds)
        or any_reset_expired
    )

    return {
        "groups": groups,
        "updated_at": updated_at,
        "age_seconds": age_seconds,
        "stale": stale,
    }


def load_cache(now: datetime | str | None = None) -> list[dict[str, Any]]:
    """Load cached quota groups from ``cache.json``, refreshing ``reset_text``."""
    return load_cache_entry(now=now)["groups"]


def _decode_json_output(stdout: str) -> dict[str, Any]:
    text = (stdout or "").strip()
    if not text:
        raise AgyError("Empty response from agy usage --json")
    try:
        parsed = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise AgyError("Invalid JSON response from agy usage --json") from None
        try:
            parsed = json.loads(text[start : end + 1])
        except ValueError as exc:
            raise AgyError("Invalid JSON response from agy usage --json") from exc
    if not isinstance(parsed, dict):
        raise AgyError("Unexpected non-object JSON from agy usage --json")
    return parsed


_DESKTOP_ALL_ACCESS = 0x000F01FF
_CREATE_NO_WINDOW = 0x08000000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_CREATE_SUSPENDED = 0x00000004
_STARTF_USESHOWWINDOW = 0x00000001
_STARTF_USESTDHANDLES = 0x00000100
_SW_HIDE = 0
_HANDLE_FLAG_INHERIT = 0x00000001
_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_ERROR_FILE_NOT_FOUND = 2
_ERROR_PATH_NOT_FOUND = 3


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def _run_via_subprocess(
    cmd: list[str],
    env: dict[str, str],
    timeout: float,
    cwd: str | Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``cmd`` via ``subprocess.run`` with hidden console flags on Windows."""
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "env": env,
    }
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = si
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", _CREATE_NO_WINDOW)
    return subprocess.run(cmd, **kwargs)


def _run_on_hidden_desktop(
    cmd: list[str],
    env: dict[str, str],
    timeout: float,
    cwd: str | Path | None = None,
) -> subprocess.CompletedProcess[str] | None:
    """Run ``cmd`` on a private hidden Win32 desktop so detached/new-console children stay invisible.

    Returns ``None`` if a hidden desktop cannot be created so the caller can
    fall back to :func:`_run_via_subprocess`.
    """
    if sys.platform != "win32":
        return None

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.CreateDesktopW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
    ]
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.restype = wintypes.BOOL

    kernel32.CreatePipe.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.POINTER(_SECURITY_ATTRIBUTES),
        wintypes.DWORD,
    ]
    kernel32.CreatePipe.restype = wintypes.BOOL
    kernel32.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
    kernel32.SetHandleInformation.restype = wintypes.BOOL
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_SECURITY_ATTRIBUTES),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.restype = wintypes.DWORD
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    kernel32.CancelIoEx.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    desk_name = f"AntigravityUsageHidden_{os.getpid()}_{threading.get_ident()}"
    hdesk = user32.CreateDesktopW(desk_name, None, None, 0, _DESKTOP_ALL_ACCESS, None)
    if not hdesk:
        return None

    sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), None, True)
    out_r, out_w = wintypes.HANDLE(), wintypes.HANDLE()
    err_r, err_w = wintypes.HANDLE(), wintypes.HANDLE()
    nul_h = wintypes.HANDLE()
    hjob = wintypes.HANDLE()
    pi = _PROCESS_INFORMATION()

    def _safe_close(handle: Any) -> None:
        val = handle.value if isinstance(handle, wintypes.HANDLE) else handle
        if val and val != _INVALID_HANDLE_VALUE:
            kernel32.CloseHandle(wintypes.HANDLE(val))

    try:
        if not kernel32.CreatePipe(ctypes.byref(out_r), ctypes.byref(out_w), ctypes.byref(sa), 0):
            return None
        if not kernel32.CreatePipe(ctypes.byref(err_r), ctypes.byref(err_w), ctypes.byref(sa), 0):
            return None
        kernel32.SetHandleInformation(out_r, _HANDLE_FLAG_INHERIT, 0)
        kernel32.SetHandleInformation(err_r, _HANDLE_FLAG_INHERIT, 0)

        nul_h = kernel32.CreateFileW(
            "NUL",
            _GENERIC_READ,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE,
            ctypes.byref(sa),
            _OPEN_EXISTING,
            0,
            None,
        )
        if not nul_h or nul_h == _INVALID_HANDLE_VALUE:
            nul_h = wintypes.HANDLE()
            return None

        si = _STARTUPINFOW()
        si.cb = ctypes.sizeof(_STARTUPINFOW)
        si.lpDesktop = desk_name
        si.dwFlags = _STARTF_USESHOWWINDOW | _STARTF_USESTDHANDLES
        si.wShowWindow = _SW_HIDE
        si.hStdInput = nul_h
        si.hStdOutput = out_w
        si.hStdError = err_w

        cmdline = subprocess.list2cmdline(cmd)
        env_block = (
            "\0".join(
                f"{k}={v}" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())
            )
            + "\0\0"
        )
        env_buf = ctypes.create_unicode_buffer(env_block)

        creation_flags = _CREATE_NO_WINDOW | _CREATE_UNICODE_ENVIRONMENT | _CREATE_SUSPENDED
        cwd_str = str(cwd) if cwd is not None else None
        ok = kernel32.CreateProcessW(
            None,
            ctypes.create_unicode_buffer(cmdline),
            None,
            None,
            True,
            creation_flags,
            env_buf,
            cwd_str,
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        last_err = ctypes.get_last_error()

        # Close child-side handles in parent immediately so EOF is observed on exit.
        _safe_close(out_w)
        out_w = wintypes.HANDLE()
        _safe_close(err_w)
        err_w = wintypes.HANDLE()
        _safe_close(nul_h)
        nul_h = wintypes.HANDLE()

        if not ok:
            if last_err in (_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND):
                raise FileNotFoundError(last_err, "Executable not found", cmd[0])
            raise ctypes.WinError(last_err)

        # Assign to a Job Object (without KILL_ON_JOB_CLOSE) so we can cleanly
        # terminate the full process tree on timeout without interrupting normal exit.
        hjob = kernel32.CreateJobObjectW(None, None)
        if hjob:
            if not kernel32.AssignProcessToJobObject(hjob, pi.hProcess):
                _safe_close(hjob)
                hjob = wintypes.HANDLE()

        kernel32.ResumeThread(pi.hThread)

        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []

        def _drain(handle_val: int, sink: list[bytes]) -> None:
            buf = ctypes.create_string_buffer(4096)
            read_n = wintypes.DWORD(0)
            while (
                kernel32.ReadFile(wintypes.HANDLE(handle_val), buf, 4096, ctypes.byref(read_n), None)
                and read_n.value > 0
            ):
                sink.append(buf.raw[: read_n.value])

        t_out = threading.Thread(target=_drain, args=(out_r.value, out_chunks), daemon=True)
        t_err = threading.Thread(target=_drain, args=(err_r.value, err_chunks), daemon=True)
        t_out.start()
        t_err.start()

        timeout_ms = int(max(1.0, float(timeout)) * 1000)
        wait_res = kernel32.WaitForSingleObject(pi.hProcess, timeout_ms)
        if wait_res == _WAIT_TIMEOUT:
            if hjob:
                kernel32.TerminateJobObject(hjob, 1)
            else:
                kernel32.TerminateProcess(pi.hProcess, 1)
            kernel32.CancelIoEx(out_r, None)
            kernel32.CancelIoEx(err_r, None)
            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)
            raise subprocess.TimeoutExpired(
                cmd=cmd,
                timeout=timeout,
                output=b"".join(out_chunks).decode("utf-8", errors="replace"),
                stderr=b"".join(err_chunks).decode("utf-8", errors="replace"),
            )

        t_out.join(timeout=1.0)
        if t_out.is_alive():
            kernel32.CancelIoEx(out_r, None)
            t_out.join(timeout=0.5)
        t_err.join(timeout=1.0)
        if t_err.is_alive():
            kernel32.CancelIoEx(err_r, None)
            t_err.join(timeout=0.5)

        exit_code = wintypes.DWORD(0)
        kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(exit_code))
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=int(exit_code.value),
            stdout=b"".join(out_chunks).decode("utf-8", errors="replace"),
            stderr=b"".join(err_chunks).decode("utf-8", errors="replace"),
        )
    finally:
        _safe_close(out_w)
        _safe_close(err_w)
        _safe_close(nul_h)
        _safe_close(out_r)
        _safe_close(err_r)
        _safe_close(hjob)
        _safe_close(pi.hThread)
        _safe_close(pi.hProcess)
        user32.CloseDesktop(hdesk)


def _agy_workspace_dir() -> Path:
    """Return a clean empty workspace directory under AppData for ``agy`` subprocesses."""
    workspace = app_data_dir() / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


def _run_agy_command(
    cmd: list[str],
    env: dict[str, str],
    timeout: float,
    cwd: str | Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute ``cmd`` silently, isolating detached Windows children on a hidden desktop."""
    if sys.platform == "win32":
        result = _run_on_hidden_desktop(cmd, env, timeout, cwd=cwd)
        if result is not None:
            return result
    return _run_via_subprocess(cmd, env, timeout, cwd=cwd)


def _try_parse_valid_groups(stdout: str) -> list[dict[str, Any]] | None:
    """Attempt to extract non-empty quota groups from ``stdout`` even after non-zero exit."""
    try:
        payload = _decode_json_output(stdout)
    except AgyError:
        return None
    raw_status = payload.get("status")
    if raw_status is not None and str(raw_status).strip():
        if str(raw_status).strip().upper() != "SUCCESS":
            return None
    try:
        groups = parse_usage_payload(payload)
    except AgyError:
        return None
    return groups or None


def fetch_usage(timeout: float = DEFAULT_TIMEOUT) -> list[dict[str, Any]]:
    """Run ``agy usage --json`` without any visible console window, cache, and return groups."""
    agy_exe = find_agy_executable()
    if not agy_exe:
        raise AgyNotFoundError("agy CLI not found")

    env = dict(os.environ)
    for var in _API_KEY_ENV_VARS:
        env.pop(var, None)

    workspace_dir = _agy_workspace_dir()

    try:
        proc = _run_agy_command(
            [agy_exe, "usage", "--json"],
            env=env,
            timeout=timeout,
            cwd=str(workspace_dir),
        )
    except FileNotFoundError as exc:
        raise AgyNotFoundError("agy CLI not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise AgyTimeoutError(f"agy usage timed out after {timeout}s") from exc
    except OSError as exc:
        raise AgyError(f"Failed to execute agy: {exc}") from exc

    if proc.returncode != 0:
        recovered_groups = _try_parse_valid_groups(proc.stdout)
        if recovered_groups:
            save_cache(recovered_groups)
            return recovered_groups

        detail = (proc.stderr or proc.stdout or "").strip()
        lower = detail.lower()
        if any(marker in lower for marker in _AUTH_ERROR_MARKERS):
            raise AgyAuthError(detail or "Sign in required")
        if any(marker in lower for marker in _TIMEOUT_ERROR_MARKERS):
            raise AgyTimeoutError(detail or "Quota request timed out")
        raise AgyError(detail or f"agy usage failed with exit code {proc.returncode}")

    payload = _decode_json_output(proc.stdout)
    groups = parse_usage_payload(payload)
    save_cache(groups)
    return groups


def _short_group_name(name: str) -> str:
    clean = name.strip()
    lower = clean.lower()
    if "claude" in lower and "gpt" in lower:
        return "Claude/GPT"
    if lower.startswith("gemini"):
        return "Gemini"
    stripped = re.sub(r"\s+models$", "", clean, flags=re.IGNORECASE).strip()
    return stripped or clean or "Models"


def _short_bucket_prefix(bucket: dict[str, Any]) -> str:
    label = str(bucket.get("label") or "").strip()
    bid = str(bucket.get("id") or "").strip().lower()
    lower = label.lower()
    if "weekly" in lower or "weekly" in bid:
        return ""
    if "5h" in lower or "5h" in bid or "five hour" in lower:
        return "5h"
    short = re.sub(r"\s+limit$", "", label, flags=re.IGNORECASE).strip()
    return short


def summary_text(groups: list[dict[str, Any]]) -> str:
    """Format a compact tray tooltip summary, e.g. ``Gemini 65% · 5h 93% | Claude/GPT 50%``."""
    if not groups:
        return "Antigravity Usage"

    parts: list[str] = []
    for group in groups:
        buckets = group.get("buckets") or []
        if not buckets:
            continue
        short_name = _short_group_name(str(group.get("name") or ""))
        bucket_parts: list[str] = []
        for idx, bucket in enumerate(buckets):
            pct = int(bucket.get("percent", 0))
            prefix = _short_bucket_prefix(bucket)
            if idx == 0 and not prefix:
                bucket_parts.append(f"{pct}%")
            elif prefix:
                bucket_parts.append(f"{prefix} {pct}%")
            else:
                bucket_parts.append(f"{pct}%")
        if bucket_parts:
            parts.append(f"{short_name} " + " · ".join(bucket_parts))

    if not parts:
        return "Antigravity Usage"

    result = " | ".join(parts)
    if len(result) > 127:
        result = result[:126].rstrip() + "…"
    return result
