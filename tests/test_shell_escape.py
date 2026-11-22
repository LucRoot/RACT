"""The ``!`` shell escape (CLI_EXPECTATIONS.md row 2, operator ruling 2026-11-03).

A line that starts with ``!`` runs as a command the OPERATOR typed, with the
operator's authority: the model never reaches this path, nothing is planned,
no grant is involved (the keystrokes are the consent). Output and the exit
code are shown plainly; where the machine cannot confine commands the line
says so, as everywhere else in RACT.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_repl import _session  # noqa: E402


def _ready(tmp_path):
    (tmp_path / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    return _session(config=tmp_path / "ract.yaml")


def test_a_bang_line_runs_as_a_command_and_never_reaches_the_model(tmp_path, capsys):
    session, calls, console = _ready(tmp_path)

    assert session.handle("!echo hello-ract") is True

    assert "hello-ract" in capsys.readouterr().out
    assert "exit 0" in console.text
    # The intent path (and therefore the model) never saw the line.
    assert calls == []


def test_a_failing_command_says_so(tmp_path, capsys):
    session, _, console = _ready(tmp_path)

    assert session.handle("!exit 3") is True

    assert "exit 3" in console.text


def test_a_bang_with_nothing_after_it_prints_usage(tmp_path, capsys):
    session, calls, console = _ready(tmp_path)

    assert session.handle("!") is True

    assert "!" in console.text and "command" in console.text
    assert calls == []


def test_the_command_runs_in_the_project_folder(tmp_path, capsys):
    session, _, _ = _ready(tmp_path)

    assert session.handle("!cd") if sys.platform == "win32" else session.handle("!pwd")

    shown = capsys.readouterr().out.lower().replace("/", "\\")
    assert str(tmp_path).lower().replace("/", "\\") in shown


def _escapes(project: Path) -> list[dict]:
    import json

    from ract.tools.command import commands_file

    path = commands_file(project)
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and json.loads(line).get("kind") == "shell_escape"
    ]


def test_each_escape_leaves_one_record_without_output(tmp_path, capsys):
    """command, folder, exit code and time; never the output."""
    session, _, _ = _ready(tmp_path)

    session.handle("!echo secret-output-text")
    session.handle("!exit 3")

    first, second = _escapes(tmp_path)
    assert set(first) == {
        "kind",
        "schema",
        "command",
        "folder",
        "exit_code",
        "started",
        "duration_ms",
    }
    assert first["schema"] == "ract.shell_escape/1"
    assert first["command"] == "echo secret-output-text"
    assert first["folder"] == "."
    assert (first["exit_code"], second["exit_code"]) == (0, 3)
    assert first["started"].endswith("Z") and isinstance(first["duration_ms"], int)


def test_the_record_redacts_a_key_in_the_line(tmp_path, capsys):
    from ract import redaction

    session, _, _ = _ready(tmp_path)
    redaction.register_known("sk-escape-test-0123456789abcdef")
    try:
        session.handle("!echo sk-escape-test-0123456789abcdef")
    finally:
        redaction.clear_known()
    [record] = _escapes(tmp_path)
    assert "sk-escape-test-0123456789abcdef" not in record["command"]


def test_a_command_that_cannot_start_is_recorded_with_no_exit_code(
    tmp_path, capsys, monkeypatch
):

    session, _, _ = _ready(tmp_path)

    def refuse(*args, **kwargs):
        raise OSError("cannot start")

    from ract.executor import process_group

    monkeypatch.setattr(process_group, "spawn", refuse)
    session.handle("!anything")
    [record] = _escapes(tmp_path)
    assert record["exit_code"] is None


def test_an_escape_cut_by_ctrl_c_is_still_recorded(tmp_path, capsys, monkeypatch):
    """a KeyboardInterrupt during the command skipped the record."""

    session, _, _ = _ready(tmp_path)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    from ract.executor import process_group

    monkeypatch.setattr(process_group, "spawn", interrupted)
    # Ctrl-C ends the command, never the session.
    assert session.handle("!sleep 100") is True
    [record] = _escapes(tmp_path)
    assert record["exit_code"] is None and record["command"] == "sleep 100"


def test_a_quoted_command_runs_with_shell_semantics(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    """A quoted `!` command runs the way a shell started by this interpreter
    would: inner quotes survive on Windows (no argv-escaping mangling), so
    the echoed command shows the quotes and the output shows none."""
    session, _, _ = _ready(tmp_path)
    monkeypatch.setattr(session, "_read_line", lambda prompt="": "y")
    session.handle('!echo "hello world"')
    out = capsys.readouterr().out
    assert "hello world" in out
    assert '\\"hello' not in out
    [record] = _escapes(tmp_path)
    assert record["exit_code"] == 0
