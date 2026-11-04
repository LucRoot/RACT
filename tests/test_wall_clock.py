"""V7-07: the wall-clock limit (v0.7 WP5, D-115).

``limits.wall_clock_minutes`` in ract.yaml (a positive number of minutes;
absent means no limit) and ``--max-minutes N`` on the run. The flag beats the
config for the run, and a config cannot raise a flag: the effective limit is
the smaller of the two. The limit is checked before each model request and
each tool call. At the limit the run stops with outcome ``budget`` and exit 4,
the same context as a token budget stop (ADR-0049 D10).

These tests were written before the code (schema test first, per D-115).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ract import wall_clock
from ract.config_check import find_config_problems


def test_minutes_parse_to_seconds() -> None:
    assert wall_clock.parse(2) == 120.0
    assert wall_clock.parse(0.5) == 30.0
    assert wall_clock.parse(None) is None


@pytest.mark.parametrize("bad", [0, -1, True, "5", [], 0.0])
def test_a_bad_minutes_value_is_refused(bad: object) -> None:
    with pytest.raises(wall_clock.WallClockConfigError):
        wall_clock.parse(bad)


def test_config_check_reports_a_bad_limit_and_accepts_a_good_one() -> None:
    bad = find_config_problems({"limits": {"wall_clock_minutes": -3}})
    assert any("wall_clock_minutes" in problem for problem in bad)
    good = find_config_problems({"limits": {"wall_clock_minutes": 10}})
    assert not any("wall_clock_minutes" in problem for problem in good)


def test_the_flag_beats_the_config_and_a_config_cannot_raise_it() -> None:
    assert wall_clock.effective(flag_minutes=5, config_minutes=10) == 300.0
    assert wall_clock.effective(flag_minutes=10, config_minutes=5) == 300.0
    assert wall_clock.effective(flag_minutes=None, config_minutes=2) == 120.0
    assert wall_clock.effective(flag_minutes=None, config_minutes=None) is None


def test_the_limit_is_checked_against_a_clock(monkeypatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(wall_clock, "_clock", lambda: now[0])
    with wall_clock.run_limit(60.0) as limit:
        assert limit is not None
        assert not limit.exhausted()
        now[0] += 59.0
        assert not limit.exhausted()
        now[0] += 2.0
        assert limit.exhausted()
        assert limit.stop_message().startswith(wall_clock.STOP_PREFIX)


def test_no_limit_means_never_exhausted() -> None:
    with wall_clock.run_limit(None) as limit:
        assert limit is None
    assert wall_clock.current() is None


def test_the_stop_is_an_exit_4_budget_outcome() -> None:
    from ract.session_turn import exit_code_for

    assert exit_code_for(wall_clock.STOP_PREFIX + " after 60 seconds.") == 4


def test_the_provider_refuses_a_request_past_the_limit(monkeypatch) -> None:
    now = [0.0]
    monkeypatch.setattr(wall_clock, "_clock", lambda: now[0])
    with wall_clock.run_limit(10.0):
        now[0] = 11.0
        assert wall_clock.stop_if_exhausted() == wall_clock.current().stop_message()
    assert wall_clock.stop_if_exhausted() is None


def test_the_internal_provider_refuses_past_the_limit(monkeypatch) -> None:
    """The internal adapter has the same clock check: a run on it is stopped at the limit."""
    from unittest.mock import patch

    from ract.providers.internal_provider import InternalProvider

    now = [0.0]
    monkeypatch.setattr(wall_clock, "_clock", lambda: now[0])
    provider = InternalProvider({"command": ["echo", "hi"]})
    with wall_clock.run_limit(10.0):
        now[0] = 11.0
        with patch("ract.providers.internal_provider.subprocess.run") as run:
            result = provider.complete([{"role": "user", "content": "hi"}])
    run.assert_not_called()
    assert not result.is_ok()
    assert result.error.startswith(wall_clock.STOP_PREFIX)


def test_wall_clock_limit_stops_with_budget_and_exit_4(
    tmp_path: Path, fake_model_server
) -> None:
    # The end-to-end stop: a slow model, a limit of 0.02 minutes (1.2 s), the headless path.
    # The first request starts inside the limit; the next request is refused with exit 4.
    from tests.test_session_turn import _repo  # noqa: PLC0415

    server = fake_model_server("j6_slow")
    ws = _repo(tmp_path, server.base_url)
    state = tmp_path / "state"
    state.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE"):
        env[key] = str(state)
    env["PYTHONPATH"] = str(Path(wall_clock.__file__).resolve().parents[1])
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "-p",
            "fix add",
            "--max-minutes",
            "0.02",
            "--accept-edits",
        ],
        cwd=ws,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
    )
    assert result.returncode == 4, result.stderr
    assert "Stopped: the run reached its wall-clock limit." in result.stdout
    # Timing-based: startup alone can pass a 1.2 s limit, so the count is 0 or 1, never more.
    assert len(server.requests) <= 1, "a request started past the limit"
