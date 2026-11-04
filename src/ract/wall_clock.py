"""The wall-clock limit of a run (v0.7 WP5, D-115).

``limits.wall_clock_minutes`` in ract.yaml and ``--max-minutes N`` on the run.
The limit is a number of seconds from the start of the run. It is checked
before each model request and each tool call; it does not interrupt a running
subprocess, which has its own timeout. The flag beats the config, and the
effective limit is the smaller of the two, so a config cannot raise a flag.
At the limit the run stops with the message ``STOP_PREFIX``, which the session
maps to outcome ``budget`` and exit 4 (ADR-0049 D10).
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

FIELD = "wall_clock_minutes"
STOP_PREFIX = "stopped: this run reached its wall-clock limit"

_clock = time.monotonic


class WallClockConfigError(ValueError):
    """``limits.wall_clock_minutes`` is not a positive number of minutes."""


def parse(value: object) -> float | None:
    """The limit in seconds for a config value, or None when no limit is set."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise WallClockConfigError(
            f"limits.{FIELD} must be a positive number of minutes, or left out "
            f"for no limit; got {value!r}"
        )
    return float(value) * 60.0


def effective(*, flag_minutes: float | None, config_minutes: object) -> float | None:
    """The limit in seconds: the smaller of the flag and the config, None when neither."""
    limits = [
        seconds
        for seconds in (
            None if flag_minutes is None else parse(flag_minutes),
            parse(config_minutes),
        )
        if seconds is not None
    ]
    return min(limits) if limits else None


@dataclass
class Limit:
    seconds: float
    started: float

    def exhausted(self) -> bool:
        return _clock() - self.started >= self.seconds

    def stop_message(self) -> str:
        return (
            f"{STOP_PREFIX} of {self.seconds / 60:g} minutes. "
            "Raise limits.wall_clock_minutes in ract.yaml or --max-minutes, "
            "or split the task."
        )


_active: Limit | None = None


def current() -> Limit | None:
    """The limit of the run in progress, or None."""
    return _active


@contextmanager
def run_limit(seconds: float | None) -> Iterator[Limit | None]:
    """Start the clock for the run inside the block; None means no limit."""
    global _active
    previous = _active
    _active = Limit(seconds, _clock()) if seconds is not None else None
    try:
        yield _active
    finally:
        _active = previous


def stop_if_exhausted() -> str | None:
    """The stop message when the run is at its limit, else None (checked before a request or call)."""
    limit: Any = current()
    if limit is None or not limit.exhausted():
        return None
    return limit.stop_message()
