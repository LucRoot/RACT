"""V7-12: the screen spec for ``ract trace inspect`` (v0.7 WP2), as expected failures.

The screen is not built yet: ``ract trace`` has replay, fork, diff, to-test, repair and verify, and no
``inspect``. Each test below states one acceptance line from the V7-12S spec card. Each
is an ``xfail(strict=True)`` that names V7-11, the trace writer; the mark is removed when the screen lands.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "ract"
GOLDEN = REPO / "docs" / "evidence" / "v07" / "V7-12"
WIDTHS = (80, 60, 40)
RESULT_NAMES = ("MODEL_VIEW_OK", "MODEL_VIEW_MISMATCH", "MODEL_VIEW_UNAVAILABLE")


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    env["PYTHONPATH"] = str(REPO / "src")
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-12 gap: ract trace inspect is not built; needs the trace writer (V7-11)",
)
def test_trace_inspect_help_exits_zero() -> None:
    result = _run("trace", "inspect", "--help")
    assert result.returncode == 0, result.stderr[-300:]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-12 gap: no golden captures for the model view exist yet (needs V7-11)",
)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("colour", ("plain", "no_color"))
def test_model_view_golden_capture_exists(width: int, colour: str) -> None:
    capture = GOLDEN / f"model_view_{width}_{colour}.txt"
    assert capture.is_file(), f"missing golden capture {capture.name}"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-12 gap: the three model-view result names are not defined anywhere in src (needs V7-11)",
)
def test_model_view_result_names_are_defined() -> None:
    text = "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(SRC.rglob("*.py"))
    )
    missing = [name for name in RESULT_NAMES if name not in text]
    assert not missing, missing
