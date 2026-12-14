"""A colon in a file or folder name is refused, for a person and for none.

On Windows ``c:x`` names the file ``c`` with a stream ``x``. pathlib reads
``c:x`` as a new drive, so a check that rebuilt the path with joining judged
the wrong place. The shared output check now refuses any part that holds a
colon before it rebuilds anything.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ract import terminal_gate
from ract.output_path import output_problem
from ract.trace import run_trace, sink
from ract.trace.cli_trace import _trace_command

RUN = "0123456789abcdef0123456789abcdef"

_COLON_NAMES = [
    ".githooks/c:x",
    ".github/workflows/c:x",
    ".git/hooks/c:x",
    "../out/c:x",
    "d:x",
    "1:x",
    "c:AGENTS.md",
    "AGENTS.md/c:x",
    "sub/c:x",
    "a.txt:stream",
]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: False)
    folder = tmp_path / "repo"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


@pytest.mark.parametrize("confine", [True, False])
@pytest.mark.parametrize("name", _COLON_NAMES)
def test_a_colon_name_is_refused(repo: Path, name: str, confine: bool) -> None:
    problem = output_problem(Path(name), [repo], "--output", confine=confine)
    assert "colon is not allowed in a file or folder name" in problem


def test_the_refusal_says_it_holds_for_a_person(repo: Path) -> None:
    problem = output_problem(Path("report:x"), [repo], "--output", confine=False)
    assert "stream" in problem
    assert "person" in problem


def test_an_ordinary_name_with_a_colon_is_refused_for_a_person(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.output_path import refuse_output

    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: True)
    assert refuse_output(repo / "notes:today.txt") == 2
    assert not (repo / "notes").exists()


def test_a_drive_absolute_path_is_still_judged_as_a_path(tmp_path: Path) -> None:
    here = tmp_path / "somewhere"
    here.mkdir()
    absolute = here / "x.txt"
    assert output_problem(absolute, [here], "--output") == ""
    assert output_problem(absolute, [here], "--output", confine=False) == ""
    outside = output_problem(tmp_path / "x.txt", [here], "--output")
    assert "outside" in outside


def _make_trace(folder: Path) -> None:
    sink.clear_writer()
    with run_trace.run_trace(folder, RUN):
        sink.emit("prompt.sent", {"n": 1})
    sink.clear_writer()


@pytest.mark.parametrize("name", _COLON_NAMES)
def test_trace_anchor_refuses_a_colon_name(
    repo: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv("RACT_RUN_ID", RUN)
    _make_trace(repo)
    before = sorted(p.name for p in repo.parent.rglob("*"))
    assert _trace_command(["anchor", RUN, name]) == 2
    assert sorted(p.name for p in repo.parent.rglob("*")) == before
    assert not (repo / "c").exists()


@pytest.mark.parametrize("name", _COLON_NAMES)
def test_repro_manifest_refuses_a_colon_name(
    repo: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from ract.experimental.cli_repro_manifest import _repro_manifest_command

    monkeypatch.setenv("RACT_RUN_ID", RUN)
    plan = repo / "plan.json"
    plan.write_text(json.dumps({"steps": []}), encoding="utf-8")
    config = repo / "config.json"
    config.write_text("{}", encoding="utf-8")
    before = sorted(p.name for p in repo.parent.rglob("*"))
    code = _repro_manifest_command(
        [
            "--intent",
            "x",
            "--plan",
            str(plan),
            "--config",
            str(config),
            "--output",
            name,
        ]
    )
    assert code == 2
    assert sorted(p.name for p in repo.parent.rglob("*")) == before
    assert not (repo / "c").exists()
