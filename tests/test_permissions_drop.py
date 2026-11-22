"""V7-X1e: /permissions lists this session's choices, numbered, and drops one.

Tier-2 paths and tier-3 commands both appear. A drop removes that one choice
from session memory only: nothing is written to the signed grant, and no
configuration key is added. A dropped choice asks again; a new session starts
with none.
"""

from __future__ import annotations

from pathlib import Path

from tests.test_repl import _session

COMMAND = ("python", "-m", "pytest")
PATH = "notes/todo.md"


def _ready(tmp_path: Path):
    (tmp_path / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    session, _calls, console = _session([], config=tmp_path / "ract.yaml")
    # The session allowances live in memory keyed by the session id, so every
    # test runs its own session, the way two real sessions would.
    session.state.session_id = f"drop-{tmp_path.name}"
    return session, console, tmp_path


def _seed(session, tmp_path: Path) -> None:
    """One tier-3 command choice and one tier-2 path choice, as the prompts record them."""
    from ract.policy.allowlist import SessionApprovals as Tier3Choices
    from ract.tools.write import WriteFileArgs
    from ract.tier2_approvals import SessionApprovals

    session._tier3_session = Tier3Choices()
    session._tier3_session.add(COMMAND)
    approve = SessionApprovals(
        tmp_path, session.state.session_id, lambda name, args, note: "session"
    )
    assert (
        approve("write_file", WriteFileArgs(path=PATH, content="one\n", create=True))
        is True
    )


def _permissions(session, console) -> str:
    console.lines.clear()
    session.handle("/permissions")
    return console.text


def test_the_list_is_numbered_for_both_tiers(tmp_path: Path) -> None:
    session, console, project = _ready(tmp_path)
    _seed(session, project)
    text = _permissions(session, console)
    assert "1. " in text and PATH in text, text
    assert "2. " in text and "python -m pytest" in text, text
    assert "/permissions drop <n>" in text, text
    assert "session approvals do not carry over to /resume" in text, text


def test_drop_removes_exactly_that_choice(tmp_path: Path) -> None:
    from ract import tier2_approvals

    session, console, project = _ready(tmp_path)
    _seed(session, project)
    session.handle("/permissions drop 2")  # the tier-3 command
    assert "dropped 2: python -m pytest" in console.text
    assert tier2_approvals.live(session.state.session_id) == [PATH]
    assert session._tier3_session.listed() == []
    session.handle("/permissions drop 1")  # the tier-2 path
    assert f"dropped 1: {PATH}" in console.text
    assert tier2_approvals.live(session.state.session_id) == []
    assert session._tier3_session.listed() == []


def test_a_dropped_choice_asks_again(tmp_path: Path) -> None:
    from ract.tools.write import WriteFileArgs
    from ract.tier2_approvals import SessionApprovals

    session, console, project = _ready(tmp_path)
    _seed(session, project)
    session.handle("/permissions drop 1")  # the tier-2 path
    assert session._tier3_session.covers(COMMAND) is True, (
        "the drop took the wrong choice"
    )
    # The dropped path asks again through the same approval object.
    asked: list[str] = []

    def ask(name, args, note) -> str:  # noqa: ANN001, ANN202
        asked.append(name)
        return "session"

    approve = SessionApprovals(project, session.state.session_id, ask)
    assert (
        approve("write_file", WriteFileArgs(path=PATH, content="one\n", create=True))
        is True
    )
    assert asked == ["write_file"], "the dropped path did not ask again"


def test_drop_writes_nothing_to_the_signed_grant(tmp_path: Path) -> None:
    from ract import tier2_approvals
    from ract.tier2_approvals import recorded

    session, console, project = _ready(tmp_path)
    _seed(session, project)
    before = {
        p.relative_to(project): p.read_bytes()
        for p in sorted(project.rglob("*"))
        if p.is_file()
    }
    record_before = recorded(project, session.state.session_id)
    assert record_before, "the seeded choice was not kept as the flow keeps it"
    session.handle("/permissions drop 1")
    after = {
        p.relative_to(project): p.read_bytes()
        for p in sorted(project.rglob("*"))
        if p.is_file()
    }
    assert after == before, "a drop wrote into the project folder"
    assert not any("grant" in str(p).lower() for p in after)
    assert recorded(project, session.state.session_id) == record_before
    assert tier2_approvals.live(session.state.session_id) == []


def test_the_session_block_fits_narrow_screens_and_stays_plain() -> None:
    """The numbered list folds to 40 columns and carries no markup at any width."""
    from ract.ui.allow_screens import SessionApproval, session_choices_lines

    choices = [
        SessionApproval(
            ("notes/todo.md",), "this session, this exact path", kind="path"
        ),
        SessionApproval(("python", "-m", "pytest"), "this session, this exact command"),
    ]
    for width in (80, 60, 40):
        lines = session_choices_lines(choices, width)
        assert lines, width
        assert all(len(line) <= width for line in lines), (width, lines)
        assert not any("\x1b" in line or "[/" in line for line in lines), (width, lines)
        assert any("/permissions drop <n>" in line for line in lines), width
    empty = session_choices_lines([], 80)
    assert any("no choices for this session yet" in line for line in empty)


def test_a_bad_number_changes_nothing_and_says_so(tmp_path: Path) -> None:
    from ract import tier2_approvals

    session, console, project = _ready(tmp_path)
    _seed(session, project)
    console.lines.clear()
    session.handle("/permissions drop 9")
    assert "no choice 9; the list has 2" in console.text
    console.lines.clear()
    session.handle("/permissions drop x")
    assert "'x' is not a number; usage: /permissions drop <n>" in console.text
    console.lines.clear()
    session.handle("/permissions drop")
    assert "usage: /permissions drop <n>; /permissions lists the numbers" in (
        console.text
    )
    assert tier2_approvals.live(session.state.session_id) == [PATH]
    assert session._tier3_session.listed() == [COMMAND]
