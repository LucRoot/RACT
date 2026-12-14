"""``ract ship report --out <path>`` writes the copy with and without --json.

With --json, stdout stays one JSON document; the note that the copy was
written goes to stderr.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_v7_24_ship_report import _repo  # noqa: E402

from ract.ship_cli import ship_command  # noqa: E402


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))


@pytest.mark.parametrize("json_mode", [True, False])
def test_out_writes_the_copy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], json_mode: bool
) -> None:
    root = _repo(tmp_path)
    target = root / "copies" / "report.json"  # --out stays in the project
    out = io.StringIO()
    argv = ["report", "--trust-project", "--out", str(target)]
    if json_mode:
        argv.append("--json")
    code = ship_command(argv, out=out, root=root)
    assert code == 0, out.getvalue()
    assert target.is_file()
    copied = json.loads(target.read_text(encoding="utf-8"))
    assert copied.get("report_digest")
    err = capsys.readouterr().err
    if json_mode:
        document = json.loads(out.getvalue())  # stdout is one document
        assert document.get("report_digest") == copied["report_digest"]
        # Under --json the note is one line on stderr, the path whole.
        assert f"report copied to: {target}" in err.splitlines()
    else:
        # The note is folded to the screen exactly as the screen folds a value,
        # and it comes before the closing sentence, which stays the last text.
        from ract import ship_report

        folded = io.StringIO()
        ship_report._say(folded, f"report copied to: {target}")
        shown = out.getvalue()
        assert folded.getvalue() in shown
        assert shown.index(folded.getvalue()) < shown.index("These checks")
        assert " ".join(shown.split()).endswith("not a security audit.")


@pytest.mark.parametrize(
    "name", ["approvals./x.json", "approvals /x.json", "APPROVALS./x.json", "approvals"]
)
def test_out_cannot_name_the_approvals_folder_by_a_trailing_dot_or_space(
    tmp_path: Path, name: str
) -> None:
    from ract import ship_report

    root = _repo(tmp_path)
    state = tmp_path / "state"
    folder = ship_report._state_folder(state, root)
    problem = ship_report.copy_target_problem(folder / name, root, state)
    assert "approvals" in problem


def test_out_may_still_name_a_report_in_the_ship_folder(tmp_path: Path) -> None:
    from ract import ship_report

    root = _repo(tmp_path)
    state = tmp_path / "state"
    folder = ship_report._state_folder(state, root)
    assert ship_report.copy_target_problem(folder / "report.json", root, state) == ""
