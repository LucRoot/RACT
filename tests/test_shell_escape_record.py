"""The `!` shell escape (option B): one record, redacted output, one confirmation for a pasted line.

Only a line the operator typed reaches this path. The record keeps the command, the folder, the
exit code and the time, never the output. The printed output goes through the known-key redactor.
A line that looks pasted (a bracketed paste, or more than one command) asks one confirmation.
The output never reaches the model, and no tier-3 grant is involved.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_repl import _session  # noqa: E402

KEY = "sk-escape-record-0123456789abcdef"


def _ready(tmp_path: Path, answers=()):  # noqa: ANN001, ANN202
    (tmp_path / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    return _session(list(answers), config=tmp_path / "ract.yaml")


def _records(project: Path) -> list[dict]:
    from ract.tools.command import commands_file

    path = commands_file(project)
    if not path.is_file():
        return []
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return [row for row in rows if row.get("kind") == "shell_escape"]


def test_one_record_per_escape_with_command_folder_exit_code_time(
    tmp_path: Path, capsys
) -> None:  # noqa: ANN001
    session, _, _ = _ready(tmp_path)
    session.handle("!echo one")
    session.handle("!exit 4")
    first, second = _records(tmp_path)
    assert (first["command"], first["folder"], first["exit_code"]) == (
        "echo one",
        ".",
        0,
    )
    assert second["exit_code"] == 4
    assert first["started"].endswith("Z") and isinstance(first["duration_ms"], int)


def test_the_record_has_no_output(tmp_path: Path, capsys) -> None:  # noqa: ANN001
    session, _, _ = _ready(tmp_path)
    session.handle("!echo visible-output-text")
    [record] = _records(tmp_path)
    assert set(record) == {
        "kind",
        "schema",
        "command",
        "folder",
        "exit_code",
        "started",
        "duration_ms",
    }
    assert "visible-output-text" in capsys.readouterr().out


def test_known_key_is_redacted_from_the_printed_output(tmp_path: Path, capsys) -> None:  # noqa: ANN001
    from ract import redaction

    session, _, _ = _ready(tmp_path)
    redaction.register_known(KEY)
    try:
        session.handle(f"!echo token={KEY}")
    finally:
        redaction.clear_known()
    shown = capsys.readouterr()
    assert KEY not in shown.out and KEY not in shown.err
    assert "token=" in shown.out


@pytest.mark.parametrize(
    "line",
    [
        "\x1b[200~!echo pasted\x1b[201~",
        "!echo a; echo b",
        "!echo a && echo b",
        "!echo a | sort",
    ],
    ids=["bracketed-paste", "semicolon", "and", "pipe"],
)
def test_a_pasted_line_asks_one_confirmation(tmp_path: Path, capsys, line: str) -> None:  # noqa: ANN001
    asked: list[str] = []
    session, _, _ = _ready(tmp_path, answers=["n"])
    real = session._read_line

    def read_line(prompt: str) -> str:
        asked.append(prompt)
        return real(prompt)

    session._read_line = read_line
    assert session.handle(line) is True
    assert len(asked) == 1 and "pasted" in asked[0]
    assert _records(tmp_path) == []  # declined: nothing ran
    session2, _, _ = _ready(tmp_path, answers=["y"])
    session2.handle(line)
    assert len(_records(tmp_path)) == 1


def test_the_output_never_reaches_the_model(tmp_path: Path, capsys) -> None:  # noqa: ANN001
    session, calls, _ = _ready(tmp_path)
    session.handle("!echo secret-for-the-screen-only")
    assert calls == []
    assert not any(
        "secret-for-the-screen-only" in str(m)
        for m in getattr(session.state, "history", []) or []
    )


def test_no_tier3_grant_is_asked(tmp_path: Path, capsys, monkeypatch) -> None:  # noqa: ANN001
    from ract import approval_callback

    def never(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise AssertionError("a tier-3 question was asked")

    monkeypatch.setattr(approval_callback, "console_tier_3_prompt", never)
    session, _, _ = _ready(tmp_path)  # no answers: any question would end in EOF
    assert session.handle("!echo plain") is True
    assert len(_records(tmp_path)) == 1


@pytest.mark.parametrize(
    "line",
    [
        "!echo a & echo b",
        "!echo a > out.txt",
        "!sort < in.txt",
        "!echo a^&b",
        "!echo %PATH%",
        "!echo `id`",
        "!echo $(id)",
        "!echo a\recho b",
        '!echo "quoted"',
    ],
    ids=[
        "amp",
        "redirect-out",
        "redirect-in",
        "caret",
        "percent",
        "backtick",
        "subshell",
        "cr",
        "quote",
    ],
)
def test_a_line_that_is_not_a_plain_command_asks_first(
    tmp_path: Path, capsys, line: str
) -> None:  # noqa: ANN001
    """Anything but a plain command of words asks once: the shell would read more into it."""
    session, _, _ = _ready(tmp_path, answers=["n"])
    assert session.handle(line) is True
    assert _records(tmp_path) == []  # asked, answered no, nothing ran


@pytest.mark.parametrize(
    "line", ["!echo hello", "!git status -s", "!python -m pytest tests/a.py"]
)
def test_a_plain_command_runs_without_a_question(
    tmp_path: Path, capsys, line: str
) -> None:  # noqa: ANN001
    session, _, _ = _ready(
        tmp_path
    )  # no answers: a question would end in EOF and run nothing
    session.handle(line)
    assert len(_records(tmp_path)) == 1


def test_input_already_waiting_marks_a_paste(
    tmp_path: Path, capsys, monkeypatch
) -> None:  # noqa: ANN001
    """A paste hands its lines over together: more input already waiting asks first."""
    from ract import console_interrupt

    monkeypatch.setattr(console_interrupt, "input_waiting", lambda: True)
    session, _, _ = _ready(tmp_path, answers=["n"])
    session.handle("!echo first-line-of-a-paste")
    assert _records(tmp_path) == []


def test_a_real_two_line_paste_asks_before_the_first_line_runs(tmp_path: Path) -> None:
    """Through the real console: two lines written at once, as a paste delivers them."""
    from tests.fixtures.fake_model_server import FakeModelServer
    from tests.ux import run_baseline as rb
    from tests.ux.terminal_driver import spawn

    with FakeModelServer("baseline_j6_today") as server:
        ws = rb._workspace(tmp_path, "paste", git=True, files=rb.APP_FILES)
        rb._configure(ws, server.base_url, "fake-slow")
        session = spawn([str(rb.RACT)], cwd=str(ws), env=rb._env(), cols=100, rows=30)
        try:
            assert session.expect(r"(ract|plan)> ", timeout=60), "no prompt at startup"
            session.send("!echo pasted-one\r!echo pasted-two\r")
            assert session.expect("looks pasted", timeout=20), (
                "the paste was not noticed"
            )
            session.send_line("n")
            assert session.expect("not run", timeout=20)
        finally:
            recording = session.close()
    assert "running as you" not in recording.plain  # neither pasted line ran
    # The rest of the paste was dropped, so it could not answer the question.
    assert "pasted-two" not in recording.plain.split("looks pasted", 1)[1]


def test_a_private_key_in_the_output_is_masked_whole(tmp_path: Path, capsys) -> None:  # noqa: ANN001
    """The whole output is redacted before it is split into lines, so a key body never shows."""
    session, _, _ = _ready(tmp_path, answers=["y"])
    body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"
    script = tmp_path / "key.py"
    script.write_text(
        "print('-----BEGIN PRIVATE KEY-----')\n"
        f"print('{body}')\n"
        "print('-----END PRIVATE KEY-----')\n",
        encoding="utf-8",
    )
    session.handle(f"!{sys.executable} key.py")
    shown = capsys.readouterr()
    assert body not in shown.out and body not in shown.err


def _console_session(tmp_path: Path, answers):  # noqa: ANN001, ANN202
    """A session printing through a real rich console, so markup in a line would be read."""
    import io

    from rich.console import Console

    from ract import cli
    from ract.repl import ReplSession

    (tmp_path / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    buffer = io.StringIO()
    rich = Console(file=buffer, width=120, color_system=None)

    class Shown:
        def print(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
            rich.print(*args, **kwargs)

        info = success = warning = error = print

    typed = list(answers)

    def read_line(prompt: str) -> str:
        if not typed:
            raise EOFError
        return typed.pop(0)

    session = ReplSession(
        tmp_path / "ract.yaml",
        dispatch=lambda argv: 0,
        read_line=read_line,
        console=Shown(),
        verbs=cli.CLI_VERBS,
    )
    return session, buffer


@pytest.mark.parametrize(
    "text", ["hi [/x]", "hi [bold]loud[/bold]"], ids=["closing-tag", "style"]
)
def test_square_brackets_in_the_command_are_shown_as_typed(
    tmp_path: Path, capsys, text: str
) -> None:  # noqa: ANN001
    """The echo line is printed with markup off: no crash, no restyled command."""
    session, buffer = _console_session(tmp_path, answers=["y"])
    assert session.handle(f"!echo {text}") is True
    assert f"echo {text}" in " ".join(buffer.getvalue().split())


def test_ctrl_c_at_the_confirmation_is_no(tmp_path: Path, capsys) -> None:  # noqa: ANN001
    """Ctrl-C at the question runs nothing and keeps the session."""
    session, _, _ = _ready(tmp_path)

    def pressed(prompt: str) -> str:
        raise KeyboardInterrupt

    session._read_line = pressed
    assert session.handle("!echo a; echo b") is True
    assert _records(tmp_path) == []


def test_a_line_read_after_a_burst_is_the_tail_of_a_paste(
    tmp_path: Path, capsys, monkeypatch
) -> None:  # noqa: ANN001
    """When a line is read with more input waiting, the next line is marked as pasted too."""
    from ract import console_interrupt

    waiting = iter([True, False])
    monkeypatch.setattr(
        console_interrupt, "input_waiting", lambda: next(waiting, False)
    )
    session, _, _ = _ready(tmp_path, answers=["/help", "!echo tail-of-paste", "n"])
    session.run()
    assert _records(tmp_path) == []  # the tail asked and was answered no


def test_a_shell_line_from_the_type_ahead_queue_asks_first(
    tmp_path: Path, capsys, monkeypatch
) -> None:  # noqa: ANN001
    """A ! line typed during a turn and run from the queue was not typed at a prompt: it asks."""
    session, _, _ = _ready(tmp_path, answers=["n"])
    queued = iter(["!echo from-the-queue", None])
    monkeypatch.setattr(session, "_take_queued", lambda: next(queued, None))
    session.run()
    assert _records(tmp_path) == []


def test_a_pgp_private_key_block_is_masked(tmp_path: Path, capsys) -> None:  # noqa: ANN001
    from ract.redaction import redact

    block = "-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOYBF0secretbody\n-----END PGP PRIVATE KEY BLOCK-----"
    assert "lQOYBF0secretbody" not in redact(block)


def test_a_real_paste_led_by_a_slash_command_still_asks(tmp_path: Path) -> None:
    """Through the real console: a slash command then a ! line in one write."""
    from tests.fixtures.fake_model_server import FakeModelServer
    from tests.ux import run_baseline as rb
    from tests.ux.terminal_driver import spawn

    with FakeModelServer("baseline_j6_today") as server:
        ws = rb._workspace(tmp_path, "paste2", git=True, files=rb.APP_FILES)
        rb._configure(ws, server.base_url, "fake-slow")
        session = spawn([str(rb.RACT)], cwd=str(ws), env=rb._env(), cols=100, rows=30)
        try:
            assert session.expect(r"(ract|plan)> ", timeout=60), "no prompt at startup"
            session.send("/help\r!echo tail-x\r")
            assert session.expect("looks pasted", timeout=30), (
                "the tail of the paste ran unasked"
            )
            session.send_line("n")
            assert session.expect("not run", timeout=20)
        finally:
            recording = session.close()
    assert "running as you" not in recording.plain


def test_a_real_ctrl_c_at_the_confirmation_keeps_the_session(tmp_path: Path) -> None:
    from tests.fixtures.fake_model_server import FakeModelServer
    from tests.ux import run_baseline as rb
    from tests.ux.terminal_driver import spawn

    with FakeModelServer("baseline_j6_today") as server:
        ws = rb._workspace(tmp_path, "ctrlc", git=True, files=rb.APP_FILES)
        rb._configure(ws, server.base_url, "fake-slow")
        session = spawn([str(rb.RACT)], cwd=str(ws), env=rb._env(), cols=100, rows=30)
        try:
            assert session.expect(r"(ract|plan)> ", timeout=60), "no prompt at startup"
            session.send_line("!echo a; echo b")
            assert session.expect("Run it as you", timeout=20)
            session.ctrl_c()
            assert session.expect("not run", timeout=20)
            session.send_line("/settings")
            assert session.expect("settings|model|provider", timeout=30)
        finally:
            recording = session.close()
    assert "Traceback" not in recording.plain
