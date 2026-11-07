"""V7-15: the screen for ``ract eval compare`` (v0.7 WP2), as an expected failure.

Nothing is built yet: ``ract eval`` has a runner and no ``compare``. The compare goldens (docs/ux/v07/golden/
compare_{80,60,40}.txt) and the replay checklist (docs/ux/guide/checklist_three_steps.txt) are the paths to use; their
content tests are written when the screens exist. The test is an ``xfail(strict=True)`` that names V7-11, the trace
writer; the mark is removed when the screen lands. The run happens in a temporary folder with the home and state
folders pointed there.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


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
    reason="V7-15 gap: ract eval compare is not built; needs the trace writer (V7-11)",
)
def test_eval_compare_is_a_listed_verb(tmp_path: Path) -> None:
    # ``eval compare --help`` exits 0 today because ``eval`` is not a dispatch word and falls through to the
    # main help, so the check reads the verbs the screen would list, not the exit code.
    result = _run(tmp_path, "eval", "--help")
    assert "compare" in result.stdout, result.stdout[-300:]
