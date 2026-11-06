"""V7-12: the screen spec for ``ract trace inspect`` (v0.7 WP2), as expected failures.

The screen is not built yet: ``ract trace`` has replay, fork, diff, to-test, repair and verify, and no
``inspect``. The spec is docs/ux/v07/SCREEN_SPEC_TRACE_INSPECT.md and its goldens are in docs/ux/v07/golden/
(on the spec commit 529ffd9c; not on this base). Each test is an ``xfail(strict=True)`` that names V7-11, the
trace writer; the mark is removed when the screen lands. Every run happens in a temporary folder with the home
and state folders pointed there, so nothing reads or writes the real ones.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "ract"
GOLDEN = REPO / "docs" / "ux" / "v07" / "golden"
TRACE_CAPTURES = (
    "trace_inspect_80.txt",
    "trace_inspect_60.txt",
    "trace_inspect_40.txt",
)
MODEL_VIEW_CAPTURES = tuple(
    f"model_view_{state}_{width}.txt"
    for state in ("ok", "mismatch", "unavailable")
    for width in (80, 40)
)
RESULT_NAMES = ("MODEL_VIEW_OK", "MODEL_VIEW_MISMATCH", "MODEL_VIEW_UNAVAILABLE")


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    for key in (
        "LOCALAPPDATA",
        "APPDATA",
        "HOME",
        "USERPROFILE",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
    ):
        env[key] = str(state)
    env["PYTHONPATH"] = str(REPO / "src")
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=tmp_path,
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
def test_trace_inspect_help_exits_zero(tmp_path: Path) -> None:
    result = _run(tmp_path, "trace", "inspect", "--help")
    assert result.returncode == 0, result.stderr[-300:]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-12 gap: the goldens are on the spec commit 529ffd9c, not on this base; needs V7-11",
)
@pytest.mark.parametrize("name", TRACE_CAPTURES + MODEL_VIEW_CAPTURES)
def test_golden_capture_is_on_the_branch(name: str) -> None:
    assert (GOLDEN / name).is_file(), f"missing golden capture {name}"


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
