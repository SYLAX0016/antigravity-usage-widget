"""Unit tests for UsageWidgetApp refresh resilience: retries, watchdog, gen guard, stale UI."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import antigravity_usage_widget.app as app_mod
from antigravity_usage_widget.app import (
    FG_BTN,
    FG_STALE,
    REFRESH_TIMEOUT_SEC,
    RETRY_BACKOFF_MS,
    WATCHDOG_GRACE_SEC,
    UsageWidgetApp,
    _load_initial_cache,
)

SAMPLE_GROUPS = [
    {
        "name": "Gemini Models",
        "buckets": [
            {
                "id": "weekly",
                "label": "Weekly limit",
                "percent": 65,
                "fraction": 0.65,
                "reset_time": None,
                "reset_text": "Resets in 5d 3h",
            },
            {
                "id": "5h",
                "label": "5h limit",
                "percent": 93,
                "fraction": 0.93,
                "reset_time": None,
                "reset_text": "Resets in 3h 34m",
            },
        ],
    }
]

FRESH_GROUPS = [
    {
        "name": "Gemini Models",
        "buckets": [
            {
                "id": "weekly",
                "label": "Weekly limit",
                "percent": 80,
                "fraction": 0.80,
                "reset_time": None,
                "reset_text": "Resets in 6d 0h",
            }
        ],
    }
]


class _FakeRoot:
    """Minimal deterministic Tk root stub tracking scheduled/cancelled `after` timers."""

    def __init__(self) -> None:
        self._next_id = 0
        self.timers: dict[str, tuple[int, Any]] = {}
        self.cancelled: list[str] = []

    def after(self, delay_ms: int, callback: Any) -> str:
        self._next_id += 1
        tid = f"after#{self._next_id}"
        self.timers[tid] = (int(delay_ms), callback)
        return tid

    def after_cancel(self, tid: str) -> None:
        self.cancelled.append(tid)
        self.timers.pop(tid, None)

    def quit(self) -> None:
        pass

    def destroy(self) -> None:
        pass


class _FakeLabel:
    def __init__(self) -> None:
        self.config: dict[str, Any] = {"fg": FG_BTN}

    def configure(self, **kw: Any) -> None:
        self.config.update(kw)


class _FakeTray:
    def __init__(self) -> None:
        self.tooltips: list[str] = []
        self.stopped = False

    def set_tooltip(self, text: str) -> None:
        self.tooltips.append(text)

    def stop(self) -> None:
        self.stopped = True


def _make_stub_app(
    *,
    groups: list[dict[str, Any]] | None = None,
    cache_stale: bool = False,
) -> tuple[UsageWidgetApp, _FakeRoot, _FakeLabel, _FakeTray]:
    """Construct a UsageWidgetApp instance bypassing Tk window creation."""
    app = UsageWidgetApp.__new__(UsageWidgetApp)
    root = _FakeRoot()
    btn = _FakeLabel()
    tray = _FakeTray()

    app.root = root  # type: ignore[assignment]
    app._btn_refresh = btn  # type: ignore[assignment]
    app._tray = tray  # type: ignore[assignment]
    app._closing = False
    app._visible_flag = False
    app._is_minimized = False
    app._topmost_flag = False
    app._last_geometry = "278x228+100+100"

    app._groups = list(groups) if groups else []
    app._error_message = None
    app._last_error = None
    app._refreshing = False
    app._initial_loading = False
    app._cache_stale = cache_stale
    app._stale_warning = False
    app._refresh_gen = 0
    app._retry_count = 0
    app._retry_after_id = None
    app._watchdog_after_id = None
    app._pulse_step = 0
    app._pulse_after_id = None
    app._auto_refresh_after_id = None

    app._render_body = MagicMock()  # type: ignore[method-assign]
    return app, root, btn, tray


def test_refresh_constants() -> None:
    assert REFRESH_TIMEOUT_SEC == 90
    assert RETRY_BACKOFF_MS == (10_000, 25_000)
    assert (REFRESH_TIMEOUT_SEC + WATCHDOG_GRACE_SEC) * 1000 == 98_000


def test_stale_warning_on_error_with_cache_and_cleared_on_success() -> None:
    app, root, btn, tray = _make_stub_app(groups=SAMPLE_GROUPS)

    app._refreshing = True
    app._refresh_gen = 1
    app._on_refresh_error("Timeout", gen=1)

    # Cached groups stay intact; stale indicator + tooltip + retry activate.
    assert app._groups == SAMPLE_GROUPS
    assert app._stale_warning is True
    assert app._refreshing is False
    assert btn.config["fg"] == FG_STALE
    assert tray.tooltips[-1] == "Gemini 65% · 5h 93% (stale · Timeout)"
    assert app._retry_after_id is not None
    assert root.timers[app._retry_after_id][0] == 10_000

    # Successful refresh clears stale state and restores idle button color.
    app._refreshing = True
    app._refresh_gen = 2
    app._on_refresh_success(FRESH_GROUPS, gen=2)

    assert app._groups == FRESH_GROUPS
    assert app._stale_warning is False
    assert app._cache_stale is False
    assert app._retry_count == 0
    assert app._retry_after_id is None
    assert btn.config["fg"] == FG_BTN
    assert tray.tooltips[-1] == "Gemini 80%"


def test_fast_retry_backoff_max_two_and_manual_reset() -> None:
    app, root, _btn, _tray = _make_stub_app(groups=SAMPLE_GROUPS)

    started_threads: list[Any] = []

    class _NoOpThread:
        def __init__(self, *, target, args=(), **_kw):
            self.target = target
            self.args = args

        def start(self) -> None:
            started_threads.append(self)

    with patch.object(app_mod.threading, "Thread", _NoOpThread):
        # Initial refresh fails -> retry #1 scheduled at 10_000 ms.
        app.refresh()
        gen1 = app._refresh_gen
        app._on_refresh_error("Timeout", gen=gen1)
        assert app._retry_count == 1
        retry1_id = app._retry_after_id
        assert retry1_id is not None
        assert root.timers[retry1_id][0] == 10_000

        # Fire retry #1 -> fails -> retry #2 scheduled at 25_000 ms.
        retry1_cb = root.timers.pop(retry1_id)[1]
        retry1_cb()
        gen2 = app._refresh_gen
        assert gen2 == gen1 + 1
        app._on_refresh_error("Timeout", gen=gen2)
        assert app._retry_count == 2
        retry2_id = app._retry_after_id
        assert retry2_id is not None
        assert root.timers[retry2_id][0] == 25_000

        # Fire retry #2 -> fails -> max 2 consecutive retries reached (no 3rd timer).
        retry2_cb = root.timers.pop(retry2_id)[1]
        retry2_cb()
        gen3 = app._refresh_gen
        app._on_refresh_error("Timeout", gen=gen3)
        assert app._retry_count == 2
        assert app._retry_after_id is None

        # Manual click on refresh resets retry counter and schedules 10_000 ms on next error.
        app.refresh()
        assert app._retry_count == 0
        gen4 = app._refresh_gen
        app._on_refresh_error("Timeout", gen=gen4)
        assert app._retry_count == 1
        assert app._retry_after_id is not None
        assert root.timers[app._retry_after_id][0] == 10_000

        # Starting a new refresh cancels any pending retry timer immediately.
        pending_retry = app._retry_after_id
        app.refresh()
        assert pending_retry in root.cancelled
        assert app._retry_after_id is None


def test_fast_retry_schedules_without_cache() -> None:
    app, root, btn, tray = _make_stub_app(groups=[])

    app._refreshing = True
    app._refresh_gen = 1
    app._on_refresh_error("Sign in required", gen=1)

    assert app._error_message == "Sign in required"
    assert app._stale_warning is False
    assert btn.config["fg"] == FG_BTN
    assert tray.tooltips[-1].endswith("Sign in required")
    assert app._retry_after_id is not None
    assert root.timers[app._retry_after_id][0] == 10_000


def test_generation_guard_discards_stale_worker_callbacks() -> None:
    app, _root, _btn, _tray = _make_stub_app(groups=SAMPLE_GROUPS)

    app._refreshing = True
    app._refresh_gen = 3

    # Late success and error from older generations must be ignored completely.
    app._on_refresh_success(FRESH_GROUPS, gen=1)
    assert app._groups == SAMPLE_GROUPS
    assert app._refreshing is True

    app._on_refresh_error("Timeout", gen=2)
    assert app._stale_warning is False
    assert app._refreshing is True
    assert app._retry_after_id is None

    # Matching generation succeeds normally.
    app._on_refresh_success(FRESH_GROUPS, gen=3)
    assert app._groups == FRESH_GROUPS
    assert app._refreshing is False


def test_watchdog_unsticks_hung_refresh_and_ignores_late_worker() -> None:
    app, root, btn, tray = _make_stub_app(groups=SAMPLE_GROUPS)

    class _HungThread:
        def __init__(self, **_kw):
            pass

        def start(self) -> None:
            pass

    with patch.object(app_mod.threading, "Thread", _HungThread):
        app.refresh()

    hung_gen = app._refresh_gen
    wd_id = app._watchdog_after_id
    assert wd_id is not None
    wd_delay, wd_cb = root.timers[wd_id]
    assert wd_delay == (REFRESH_TIMEOUT_SEC + WATCHDOG_GRACE_SEC) * 1000

    # Watchdog for an unrelated older generation must do nothing.
    app._on_refresh_watchdog(hung_gen - 1)
    assert app._refreshing is True

    # Fire real watchdog -> stops loading, marks stale, schedules retry, bumps generation.
    root.timers.pop(wd_id)
    wd_cb()

    assert app._refreshing is False
    assert app._pulse_after_id is None
    assert app._stale_warning is True
    assert btn.config["fg"] == FG_STALE
    assert "stale · Timeout" in tray.tooltips[-1]
    assert app._retry_after_id is not None
    assert root.timers[app._retry_after_id][0] == 10_000
    assert app._refresh_gen > hung_gen

    # If the hung worker finally returns later, generation guard drops it.
    app._on_refresh_success(FRESH_GROUPS, gen=hung_gen)
    assert app._groups == SAMPLE_GROUPS
    assert app._stale_warning is True


def test_exit_app_cancels_retry_and_watchdog_timers() -> None:
    app, root, _btn, tray = _make_stub_app(groups=SAMPLE_GROUPS)
    app._pulse_after_id = root.after(350, lambda: None)
    app._auto_refresh_after_id = root.after(300_000, lambda: None)
    app._retry_after_id = root.after(10_000, lambda: None)
    app._watchdog_after_id = root.after(98_000, lambda: None)
    expected_ids = [
        app._pulse_after_id,
        app._auto_refresh_after_id,
        app._retry_after_id,
        app._watchdog_after_id,
    ]

    with (
        patch.object(app_mod, "save_state"),
        patch.object(app_mod, "release_single_instance"),
    ):
        app.exit_app()

    for tid in expected_ids:
        assert tid in root.cancelled
    assert app._retry_after_id is None
    assert app._watchdog_after_id is None
    assert tray.stopped is True


def test_load_initial_cache_entry_and_fallback(monkeypatch) -> None:
    monkeypatch.setattr(
        app_mod,
        "load_cache_entry",
        lambda: {
            "groups": SAMPLE_GROUPS,
            "updated_at": "2026-01-01T00:00:00Z",
            "age_seconds": 3600.0,
            "stale": True,
        },
    )
    groups, stale = _load_initial_cache()
    assert groups == SAMPLE_GROUPS
    assert stale is True

    # Fallback when load_cache_entry is unavailable.
    monkeypatch.setattr(app_mod, "load_cache_entry", None)
    monkeypatch.setattr(app_mod, "load_cache", lambda: FRESH_GROUPS)
    groups, stale = _load_initial_cache()
    assert groups == FRESH_GROUPS
    assert stale is False

    # Fallback when load_cache_entry raises.
    def _boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(app_mod, "load_cache_entry", _boom)
    groups, stale = _load_initial_cache()
    assert groups == FRESH_GROUPS
    assert stale is False
