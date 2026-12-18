"""B-105: /undo and /redo say what they did, in different words.

/undo puts a file back to the version before the turn; /redo applies the turn's
change again. Before this card both printed "restored <file>".
"""

from __future__ import annotations

from pathlib import Path

from tests.test_repl import _session
from tests.test_undo import _turn


def test_undo_and_redo_say_different_things(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    _turn(tmp_path, {"a.txt": "two\n"})
    session, _, console = _session(config=tmp_path / "ract.yaml")

    session.handle("/undo")
    undo_text = console.text
    session.handle("/redo")
    redo_text = console.text[len(undo_text) :]

    assert "restored a.txt to the version before the turn" in undo_text
    assert "re-applied a.txt" in redo_text
    assert "restored" not in redo_text
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "two\n"


def test_a_path_with_an_escape_sequence_is_printed_escaped(tmp_path: Path) -> None:
    session, _, console = _session(config=tmp_path / "ract.yaml")

    from ract.undo_backup import UndoResult

    session._print_reversal(
        UndoResult(restored=["evil\x1b[31m.txt"], folder="t"), "redo"
    )

    assert "\x1b" not in console.text
    assert "re-applied evil" in console.text


def test_the_command_line_says_the_same_words(tmp_path: Path) -> None:
    # `ract undo` and `ract redo` printed "restored <file>" for both.
    from ract import undo_backup

    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    _turn(tmp_path, {"a.txt": "two\n"})
    undone = undo_backup.undo(tmp_path).lines("undo")
    redone = undo_backup.redo(tmp_path).lines("redo")
    assert undone == ["restored a.txt to the version before the turn"]
    assert redone == ["re-applied a.txt"]


def test_ract_s_record_file_is_named_by_its_file() -> None:
    from ract.undo_backup import UndoResult

    only_record = UndoResult(
        restored=["src/calculator/.operations.py.rootknot.json"], folder="t"
    )
    assert only_record.lines("undo") == [
        "restored RACT's record of src/calculator/operations.py to the "
        "version before the turn"
    ]
    both = UndoResult(
        restored=["src/calc.py", "src/.calc.py.rootknot.json"],
        removed=["src/.new.py.rootknot.json", "src/new.py"],
        folder="t",
    )
    assert both.lines("redo") == [
        "re-applied src/calc.py",
        "removed src/new.py (the turn created it)",
    ]
