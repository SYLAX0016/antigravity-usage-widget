"""Quota fetching, parsing, caching, and formatting via `agy usage --json`."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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


def load_cache(now: datetime | str | None = None) -> list[dict[str, Any]]:
    """Load cached quota groups from ``cache.json``, refreshing ``reset_text``."""
    path = _cache_path()
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []

    if isinstance(raw, dict):
        raw_groups = raw.get("groups")
    elif isinstance(raw, list):
        raw_groups = raw
    else:
        return []

    if not isinstance(raw_groups, list):
        return []

    groups: list[dict[str, Any]] = []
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
            reset_text = (
                format_reset_in(reset_time, now=now)
                if reset_time
                else str(b.get("reset_text") or "")
            )
            buckets.append(
                {
                    "id": str(b.get("id") or ""),
                    "label": str(b.get("label") or "Limit"),
                    "percent": percent,
                    "fraction": frac,
                    "reset_time": reset_time if isinstance(reset_time, str) else None,
                    "reset_text": reset_text,
                }
            )
        if buckets:
            groups.append({"name": str(grp.get("name") or "Models"), "buckets": buckets})
    return groups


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


def fetch_usage(timeout: float = DEFAULT_TIMEOUT) -> list[dict[str, Any]]:
    """Run ``agy usage --json`` without a console window, cache, and return groups."""
    agy_exe = find_agy_executable()
    if not agy_exe:
        raise AgyNotFoundError("agy CLI not found")

    env = dict(os.environ)
    for var in _API_KEY_ENV_VARS:
        env.pop(var, None)

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

    try:
        proc = subprocess.run(
            [agy_exe, "usage", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            creationflags=creationflags,
        )
    except FileNotFoundError as exc:
        raise AgyNotFoundError("agy CLI not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise AgyTimeoutError(f"agy usage timed out after {timeout}s") from exc
    except OSError as exc:
        raise AgyError(f"Failed to execute agy: {exc}") from exc

    if proc.returncode != 0:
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
