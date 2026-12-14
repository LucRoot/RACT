"""Names that end in a dot or a space reach the same file on Windows.

``AGENTS.md.`` and ``AGENTS.md `` are the file ``AGENTS.md`` there, so the
output check strips them from every part of the path before it looks at the
protected names and folders, on every system, for a person and for none.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ract import terminal_gate

_NAMES = [
    "AGENTS.md.",
    "CLAUDE.md ",
    "conftest.py.",
    ".envrc.",
    "pyproject.toml.",
    "AGENTS.md ",
    "AGENTS.md.. ",
    ".githooks./x",
    "AGENTS.md::$DATA",
]


@pytest.fixture
def no_person(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def person(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.mark.parametrize("name", _NAMES)
def test_a_trailing_dot_or_space_is_refused_without_a_person(
    no_person: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    from ract.output_path import refuse_output

    assert refuse_output(no_person / name) == 2
    assert "[ract]" in capsys.readouterr().err


@pytest.mark.parametrize("name", _NAMES)
def test_a_trailing_dot_or_space_is_refused_for_a_person(
    person: Path, name: str
) -> None:
    from ract.output_path import refuse_output

    assert refuse_output(person / name) == 2
    assert refuse_output(person.parent / "elsewhere" / name) == 2


@pytest.mark.parametrize("name", ["AGENTS.md.", "conftest.py ", ".githooks./x"])
def test_an_existing_file_or_folder_is_refused_the_same_way(
    no_person: Path, name: str
) -> None:
    from ract.output_path import refuse_output

    plain = name.rstrip(". ").split("./")[0]
    (no_person / plain).parent.mkdir(parents=True, exist_ok=True)
    if "/" in name:
        (no_person / plain).mkdir(exist_ok=True)
    else:
        (no_person / plain).write_text("x", encoding="utf-8")
    assert refuse_output(no_person / name) == 2


def test_a_plain_name_with_a_trailing_dot_is_judged_as_the_plain_name(
    no_person: Path,
) -> None:
    from ract.output_path import output_problem

    assert output_problem(no_person / "report.json.", [no_person], "--output") == ""
    assert output_problem(no_person / "report.json ", [no_person], "--output") == ""


def test_a_name_of_only_dots_and_spaces_is_not_a_file(no_person: Path) -> None:
    from ract.output_path import output_problem

    assert output_problem(no_person / "... ", [no_person], "--output")


def test_the_parent_folder_part_still_means_the_parent(no_person: Path) -> None:
    from ract.output_path import refuse_output

    assert refuse_output(no_person / "sub" / ".." / "report.json") is None
    assert refuse_output(no_person / "sub" / ".." / ".." / "report.json") == 2
