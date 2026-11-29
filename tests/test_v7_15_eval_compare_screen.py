"""V7-15: ``ract eval compare`` is a listed verb of ``ract eval`` (v0.7 WP2).

The screen's content tests, against the compare goldens (docs/ux/v07/golden/compare_{80,60,40}.txt), are in
tests/test_v7_15_eval_compare.py. The run happens in a temporary folder with the home and state folders pointed
there.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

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


def test_eval_compare_is_a_listed_verb(tmp_path: Path) -> None:
    # The check reads the verbs ``ract eval --help`` lists, not only the exit code.
    result = _run(tmp_path, "eval", "--help")
    assert result.returncode == 0, result.stderr[-300:]
    assert "compare" in result.stdout, result.stdout[-300:]
