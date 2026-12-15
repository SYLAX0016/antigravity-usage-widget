"""Tests for quota parsing, reset formatting, caching, summary text, and agy error paths."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from antigravity_usage_widget import paths, quota

REAL_LIVE_PAYLOAD = {
    "conversation_id": "",
    "status": "SUCCESS",
    "response": (
        "Gemini Models\tWeekly Limit Remaining\t61%\t2026-12-12T23:27:40Z\n"
        "Gemini Models\tFive Hour Limit Remaining\t74%\t2026-12-07T23:24:18Z\n"
        "Claude and GPT models\tWeekly Limit Remaining\t0%\t2026-12-14T05:13:45Z\n"
        "Claude and GPT models\tFive Hour Limit Remaining\tdisabled\t\n"
    ),
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {
                            "id": "gemini-weekly",
                            "name": "Weekly Limit Remaining",
                            "window": "weekly",
                            "remaining_fraction": 0.6051332950592041,
                            "reset_time": "2026-12-12T23:27:40Z",
                        },
                        {
                            "id": "gemini-5h",
                            "name": "Five Hour Limit Remaining",
                            "window": "5h",
                            "remaining_fraction": 0.7390340566635132,
                            "reset_time": "2026-12-07T23:24:18Z",
                        },
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "buckets": [
                        {
                            "id": "3p-weekly",
                            "name": "Weekly Limit Remaining",
                            "window": "weekly",
                            "remaining_fraction": 0,
                            "reset_time": "2026-12-14T05:13:45Z",
                        },
                        {
                            "id": "3p-5h",
                            "name": "Five Hour Limit Remaining",
                            "window": "5h",
                            "disabled": True,
                            "remaining_fraction": 0,
                        },
                    ],
                },
            ]
        },
    },
}


@pytest.fixture
def isolated_appdata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    return tmp_path / paths.APP_DATA_FOLDER_NAME


def test_parse_real_payload_and_disabled_bucket() -> None:
    now = datetime(2026, 12, 7, 19, 50, 0, tzinfo=timezone.utc)
    groups = quota.parse_usage_payload(REAL_LIVE_PAYLOAD, now=now)

    assert len(groups) == 2

    gemini = groups[0]
    assert gemini["name"] == "Gemini Models"
    assert len(gemini["buckets"]) == 2
    assert gemini["buckets"][0] == {
        "id": "gemini-weekly",
        "label": "Weekly limit",
        "percent": 61,
        "fraction": pytest.approx(0.6051332950592041),
        "reset_time": "2026-12-12T23:27:40Z",
        "reset_text": "Resets in 5d 3h",
    }
    assert gemini["buckets"][1] == {
        "id": "gemini-5h",
        "label": "5h limit",
        "percent": 74,
        "fraction": pytest.approx(0.7390340566635132),
        "reset_time": "2026-12-07T23:24:18Z",
        "reset_text": "Resets in 3h 34m",
    }

    claude = groups[1]
    assert claude["name"] == "Claude and GPT models"
    # Disabled 5h bucket is omitted
    assert len(claude["buckets"]) == 1
    assert claude["buckets"][0]["id"] == "3p-weekly"
    assert claude["buckets"][0]["percent"] == 0
    assert claude["buckets"][0]["fraction"] == 0.0
    assert claude["buckets"][0]["reset_text"] == "Resets in 6d 9h"


def test_percent_half_up_formula_not_bankers_round() -> None:
    # 0.005 -> int(0.5 + 0.5) == 1 (banker's round(0.5) would be 0!)
    # 0.025 -> int(2.5 + 0.5) == 3 (banker's round(2.5) would be 2!)
    payload = {
        "groups": [
            {
                "name": "Rounding Check",
                "buckets": [
                    {"id": "b1", "window": "weekly", "remaining_fraction": 0.005},
                    {"id": "b2", "window": "5h", "remaining_fraction": 0.025},
                    {"id": "b3", "name": "Zero Limit", "remaining_fraction": 0.0},
                    {"id": "b4", "name": "Full Limit", "remaining_fraction": 1.0},
                ],
            }
        ]
    }
    groups = quota.parse_usage_payload(payload)
    percents = [b["percent"] for b in groups[0]["buckets"]]
    assert percents == [1, 3, 0, 100]


def test_parse_more_than_two_groups() -> None:
    payload = {
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"id": "g-w", "window": "weekly", "remaining_fraction": 0.65},
                            {"id": "g-5h", "window": "5h", "remaining_fraction": 0.93},
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {"id": "c-w", "window": "weekly", "remaining_fraction": 0.50},
                        ],
                    },
                    {
                        "name": "Image Generation Models",
                        "buckets": [
                            {"id": "img-w", "window": "weekly", "remaining_fraction": 0.80},
                        ],
                    },
                ]
            },
        }
    }
    groups = quota.parse_usage_payload(payload)
    assert [g["name"] for g in groups] == [
        "Gemini Models",
        "Claude and GPT models",
        "Image Generation Models",
    ]
    assert quota.summary_text(groups[:2]) == "Gemini 65% · 5h 93% | Claude/GPT 50%"
    assert (
        quota.summary_text(groups)
        == "Gemini 65% · 5h 93% | Claude/GPT 50% | Image Generation 80%"
    )


def test_format_reset_in_epoch_1970_and_edge_cases() -> None:
    now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
    assert quota.format_reset_in("1970-01-01T00:00:00Z", now=now) == ""
    assert quota.format_reset_in("1969-12-31T23:59:59Z", now=now) == ""
    assert quota.format_reset_in(None, now=now) == ""
    assert quota.format_reset_in("", now=now) == ""
    assert quota.format_reset_in("not-a-timestamp", now=now) == ""
    assert quota.format_reset_in("2026-12-07T11:59:00Z", now=now) == "Resets soon"
    assert quota.format_reset_in("2026-12-07T12:00:30Z", now=now) == "Resets in <1m"
    assert quota.format_reset_in("2026-12-07T12:45:00Z", now=now) == "Resets in 45m"
    assert quota.format_reset_in("2026-12-07T15:00:00Z", now=now) == "Resets in 3h"
    assert quota.format_reset_in("2026-12-07T15:12:00Z", now=now) == "Resets in 3h 12m"
    assert quota.format_reset_in("2026-12-09T12:00:00Z", now=now) == "Resets in 2d"
    assert quota.format_reset_in("2026-12-09T16:30:00Z", now=now) == "Resets in 2d 4h"


def test_parse_payload_clears_epoch_1970_reset_time() -> None:
    payload = {
        "groups": [
            {
                "name": "Gemini Models",
                "buckets": [
                    {
                        "id": "g-w",
                        "window": "weekly",
                        "remaining_fraction": 0.0,
                        "reset_time": "1970-01-01T00:00:00Z",
                    }
                ],
            }
        ]
    }
    groups = quota.parse_usage_payload(payload)
    bucket = groups[0]["buckets"][0]
    assert bucket["percent"] == 0
    assert bucket["reset_time"] is None
    assert bucket["reset_text"] == ""


def test_cache_roundtrip_and_dynamic_reset_refresh(isolated_appdata: Path) -> None:
    t0 = datetime(2026, 12, 7, 19, 50, 0, tzinfo=timezone.utc)
    groups = quota.parse_usage_payload(REAL_LIVE_PAYLOAD, now=t0)
    quota.save_cache(groups)

    cache_file = isolated_appdata / "cache.json"
    assert cache_file.exists()

    # Load one day later: reset_text should dynamically update
    t1 = datetime(2026, 12, 8, 19, 50, 0, tzinfo=timezone.utc)
    loaded = quota.load_cache(now=t1)
    assert len(loaded) == 2
    assert loaded[0]["buckets"][0]["percent"] == 61
    assert loaded[0]["buckets"][0]["reset_text"] == "Resets in 4d 3h"


def test_fetch_usage_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "find_agy_executable", lambda: None)
    with pytest.raises(quota.AgyNotFoundError):
        quota.fetch_usage()


def test_fetch_usage_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "find_agy_executable", lambda: "agy.exe")
    fake_proc = MagicMock(
        returncode=1,
        stdout="",
        stderr="Error: Please sign in to view account usage.",
    )
    monkeypatch.setattr(quota, "_run_agy_command", lambda *a, **kw: fake_proc)
    with pytest.raises(quota.AgyAuthError):
        quota.fetch_usage()


def test_fetch_usage_timeout_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "find_agy_executable", lambda: "agy.exe")

    def _raise_timeout(*a, **kw):
        raise subprocess.TimeoutExpired(cmd=["agy", "usage", "--json"], timeout=5)

    monkeypatch.setattr(quota, "_run_agy_command", _raise_timeout)
    with pytest.raises(quota.AgyTimeoutError):
        quota.fetch_usage(timeout=5)


def test_fetch_usage_context_deadline_exceeded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "find_agy_executable", lambda: "agy.exe")
    fake_proc = MagicMock(
        returncode=1,
        stdout="",
        stderr="Error: retrieving quota summary: context deadline exceeded",
    )
    monkeypatch.setattr(quota, "_run_agy_command", lambda *a, **kw: fake_proc)
    with pytest.raises(quota.AgyTimeoutError):
        quota.fetch_usage()


def test_fetch_usage_success_strips_api_keys_and_caches(
    isolated_appdata: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-should-be-stripped")
    monkeypatch.setattr(quota, "find_agy_executable", lambda: "agy.exe")

    captured_kwargs: dict = {}

    def _fake_run(cmd, **kw):
        captured_kwargs.update(kw)
        return MagicMock(
            returncode=0,
            stdout=json.dumps(REAL_LIVE_PAYLOAD),
            stderr="",
        )

    monkeypatch.setattr(quota, "_run_agy_command", _fake_run)
    groups = quota.fetch_usage(timeout=60)

    assert len(groups) == 2
    assert "GEMINI_API_KEY" not in captured_kwargs["env"]
    assert captured_kwargs["timeout"] == 60
    assert (isolated_appdata / "cache.json").exists()


def test_run_via_subprocess_uses_hidden_window_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict = {}

    def _fake_subproc_run(cmd, **kw):
        captured["cmd"] = cmd
        captured.update(kw)
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_subproc_run)
    monkeypatch.setattr(quota, "_run_on_hidden_desktop", lambda *a, **kw: None)

    res = quota._run_agy_command(["agy.exe", "usage", "--json"], env={"A": "1"}, timeout=30)
    assert res.returncode == 0
    assert captured["stdin"] is subprocess.DEVNULL
    if quota.sys.platform == "win32":
        assert captured["creationflags"] == subprocess.CREATE_NO_WINDOW
        si = captured["startupinfo"]
        assert si.dwFlags & subprocess.STARTF_USESHOWWINDOW
        assert si.wShowWindow == subprocess.SW_HIDE


@pytest.mark.skipif(quota.sys.platform != "win32", reason="Windows-only hidden desktop isolation")
def test_run_on_hidden_desktop_isolates_detached_and_new_console_children(
    tmp_path: Path,
) -> None:
    import ctypes
    import os
    import sys
    from ctypes import wintypes

    def _current_desktop_name() -> str:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
        user32.GetThreadDesktop.restype = wintypes.HANDLE
        user32.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL

        hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        assert hdesk
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        ok = user32.GetUserObjectInformationW(
            hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)
        )
        assert ok
        return buf.value

    caller_desktop = _current_desktop_name()
    assert caller_desktop

    probe_script = tmp_path / "probe_desktop.py"
    probe_script.write_text(
        """import ctypes, sys
from ctypes import wintypes
from pathlib import Path

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
user32.GetThreadDesktop.restype = wintypes.HANDLE
user32.GetUserObjectInformationW.argtypes = [
    wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
]
user32.GetUserObjectInformationW.restype = wintypes.BOOL

hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
buf = ctypes.create_unicode_buffer(256)
needed = wintypes.DWORD(0)
assert user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed))
Path(sys.argv[1]).write_text(buf.value, encoding="utf-8")
""",
        encoding="utf-8",
    )

    det_file = tmp_path / "detached.txt"
    cnc_file = tmp_path / "new_console.txt"

    runner_script = tmp_path / "run_children.py"
    runner_script.write_text(
        f"""import ctypes, subprocess, sys
from ctypes import wintypes

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
user32.GetThreadDesktop.restype = wintypes.HANDLE
user32.GetUserObjectInformationW.argtypes = [
    wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
]
user32.GetUserObjectInformationW.restype = wintypes.BOOL

hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
buf = ctypes.create_unicode_buffer(256)
needed = wintypes.DWORD(0)
assert user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed))
print("CHILD_DESKTOP=" + buf.value)

probe = {str(probe_script)!r}
subprocess.run(
    [sys.executable, probe, {str(det_file)!r}],
    check=True,
    creationflags=subprocess.DETACHED_PROCESS,
)
subprocess.run(
    [sys.executable, probe, {str(cnc_file)!r}],
    check=True,
    creationflags=subprocess.CREATE_NEW_CONSOLE,
)
""",
        encoding="utf-8",
    )

    res = quota._run_on_hidden_desktop(
        [sys.executable, str(runner_script)],
        env=dict(os.environ),
        timeout=30,
    )

    assert res is not None
    assert res.returncode == 0
    child_lines = [
        line.split("=", 1)[1].strip()
        for line in res.stdout.splitlines()
        if line.startswith("CHILD_DESKTOP=")
    ]
    assert len(child_lines) == 1
    child_desktop = child_lines[0]
    det_desktop = det_file.read_text(encoding="utf-8").strip()
    cnc_desktop = cnc_file.read_text(encoding="utf-8").strip()

    assert child_desktop.startswith("AntigravityUsageHidden_")
    assert child_desktop != caller_desktop
    assert det_desktop == child_desktop
    assert cnc_desktop == child_desktop


@pytest.mark.skipif(quota.sys.platform != "win32", reason="Windows-only hidden desktop isolation")
def test_run_on_hidden_desktop_missing_exe_and_timeout() -> None:
    import os
    import sys

    with pytest.raises(FileNotFoundError):
        quota._run_on_hidden_desktop(
            ["C:\\nonexistent_dir_12345\\missing_agy.exe"],
            env=dict(os.environ),
            timeout=5,
        )

    with pytest.raises(subprocess.TimeoutExpired):
        quota._run_on_hidden_desktop(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            env=dict(os.environ),
            timeout=1,
        )


def test_fetch_usage_recovers_valid_json_on_nonzero_exit(
    isolated_appdata: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quota, "find_agy_executable", lambda: "agy.exe")

    # Teardown timed out after printing valid SUCCESS JSON -> should recover & cache
    monkeypatch.setattr(
        quota,
        "_run_agy_command",
        lambda *a, **kw: MagicMock(
            returncode=1,
            stdout=json.dumps(REAL_LIVE_PAYLOAD),
            stderr="Language server subsystem teardown timed out",
        ),
    )
    groups = quota.fetch_usage(timeout=60)
    assert len(groups) == 2
    assert groups[0]["buckets"][0]["percent"] == 61
    assert (isolated_appdata / "cache.json").exists()

    # Non-zero exit with JSON lacking status field but containing valid groups -> also recovers
    no_status_payload = {"groups": REAL_LIVE_PAYLOAD["command"]["data"]["groups"]}
    monkeypatch.setattr(
        quota,
        "_run_agy_command",
        lambda *a, **kw: MagicMock(
            returncode=1,
            stdout=json.dumps(no_status_payload),
            stderr="teardown warning",
        ),
    )
    recovered = quota.fetch_usage(timeout=60)
    assert len(recovered) == 2

    # Non-zero exit with status=ERROR JSON -> must NOT recover; raises error
    err_payload = {
        "status": "ERROR",
        "command": REAL_LIVE_PAYLOAD["command"],
    }
    monkeypatch.setattr(
        quota,
        "_run_agy_command",
        lambda *a, **kw: MagicMock(
            returncode=1,
            stdout=json.dumps(err_payload),
            stderr="Error: retrieving quota summary: context deadline exceeded",
        ),
    )
    with pytest.raises(quota.AgyTimeoutError):
        quota.fetch_usage(timeout=60)

    # Non-zero exit with empty groups -> must NOT recover; raises error
    monkeypatch.setattr(
        quota,
        "_run_agy_command",
        lambda *a, **kw: MagicMock(
            returncode=1,
            stdout=json.dumps({"status": "SUCCESS", "groups": []}),
            stderr="Error: Please sign in to view account usage.",
        ),
    )
    with pytest.raises(quota.AgyAuthError):
        quota.fetch_usage(timeout=60)


def test_load_cache_entry_fresh_and_stale_cases(isolated_appdata: Path) -> None:
    # Missing cache file -> empty & stale
    t_now = datetime(2026, 12, 7, 20, 0, 0, tzinfo=timezone.utc)
    missing = quota.load_cache_entry(now=t_now)
    assert missing == {
        "groups": [],
        "updated_at": None,
        "age_seconds": None,
        "stale": True,
    }

    groups = quota.parse_usage_payload(REAL_LIVE_PAYLOAD, now=t_now)
    isolated_appdata.mkdir(parents=True, exist_ok=True)
    cache_file = isolated_appdata / "cache.json"

    # Fresh cache: updated 10 minutes ago, earliest reset_time is 2026-12-07T23:24:18Z
    cache_file.write_text(
        json.dumps({"updated_at": "2026-12-07T19:50:00Z", "groups": groups}),
        encoding="utf-8",
    )
    fresh = quota.load_cache_entry(now=t_now, max_age_seconds=1800.0)
    assert len(fresh["groups"]) == 2
    assert fresh["updated_at"] == "2026-12-07T19:50:00Z"
    assert fresh["age_seconds"] == pytest.approx(600.0)
    assert fresh["stale"] is False

    # Stale by age (> max_age_seconds)
    old_now = datetime(2026, 12, 7, 20, 30, 0, tzinfo=timezone.utc)
    stale_age = quota.load_cache_entry(now=old_now, max_age_seconds=1800.0)
    assert stale_age["age_seconds"] == pytest.approx(2400.0)
    assert stale_age["stale"] is True

    # Stale by expired reset_time (even if updated_at is only 60s old!)
    after_5h_reset = datetime(2026, 12, 7, 23, 25, 0, tzinfo=timezone.utc)
    cache_file.write_text(
        json.dumps({"updated_at": "2026-12-07T23:24:00Z", "groups": groups}),
        encoding="utf-8",
    )
    stale_reset = quota.load_cache_entry(now=after_5h_reset, max_age_seconds=1800.0)
    assert stale_reset["age_seconds"] == pytest.approx(60.0)
    assert stale_reset["stale"] is True

    # Stale when updated_at is missing
    cache_file.write_text(json.dumps({"groups": groups}), encoding="utf-8")
    stale_no_ts = quota.load_cache_entry(now=t_now, max_age_seconds=1800.0)
    assert stale_no_ts["updated_at"] is None
    assert stale_no_ts["age_seconds"] is None
    assert stale_no_ts["stale"] is True
    assert len(stale_no_ts["groups"]) == 2


def test_fetch_usage_and_runners_pass_clean_workspace_cwd(
    isolated_appdata: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quota, "find_agy_executable", lambda: "agy.exe")

    captured_agy_kw: dict = {}

    def _fake_run_agy(cmd, **kw):
        captured_agy_kw.update(kw)
        return MagicMock(returncode=0, stdout=json.dumps(REAL_LIVE_PAYLOAD), stderr="")

    monkeypatch.setattr(quota, "_run_agy_command", _fake_run_agy)
    quota.fetch_usage(timeout=60)

    expected_ws = isolated_appdata / "workspace"
    assert expected_ws.is_dir()
    assert captured_agy_kw["cwd"] == str(expected_ws)

    # Fallback _run_via_subprocess forwards cwd to subprocess.run
    captured_sub_kw: dict = {}

    def _fake_subproc_run(cmd, **kw):
        captured_sub_kw.update(kw)
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_subproc_run)
    quota._run_via_subprocess(["agy.exe", "usage", "--json"], env={}, timeout=10, cwd=expected_ws)
    assert captured_sub_kw["cwd"] == str(expected_ws)

    # On Windows, _run_on_hidden_desktop runs child with lpCurrentDirectory == cwd
    if quota.sys.platform == "win32":
        import os
        import sys

        target_cwd = tmp_path / "clean_agy_ws"
        target_cwd.mkdir()
        res = quota._run_on_hidden_desktop(
            [sys.executable, "-c", "import os; print(os.getcwd())"],
            env=dict(os.environ),
            timeout=15,
            cwd=target_cwd,
        )
        assert res is not None
        assert res.returncode == 0
        assert Path(res.stdout.strip()).resolve() == target_cwd.resolve()
