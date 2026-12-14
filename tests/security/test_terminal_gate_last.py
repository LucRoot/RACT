"""One gate for every console read, and the verbs that were left without one.

A command a model proposes carries the run marker (``RACT_RUN_ID``). On Windows
it can also share the person's console. These tests keep the marker set and
make both streams look like a console (``stream_is_console`` answers yes), which
is what such a child sees. The proof is in the code path: the gate answers no
because of the marker, so nothing is read from the console and nothing is
written. (A real ConPTY run is in the reviewer's probes; here the console
check is patched so the tests run anywhere.)
"""

from __future__ import annotations

import getpass
import sys
from pathlib import Path
from typing import Any

import pytest

from ract import terminal_gate


class _FakeConsoleOut:
    """A stdout that says it is a terminal."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.lines.append(text)
        return len(text)

    def flush(self) -> None:
        return None


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("LOCALAPPDATA", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "state"))
    for name in ("APPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "cfg"))
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    return tmp_path


@pytest.fixture
def child_with_console(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The marker kept, both streams a console: what a model's command can hold."""
    monkeypatch.setenv("RACT_RUN_ID", "RUN-COMMAND")
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: True)

    def _no_read(*args: Any, **kwargs: Any) -> str:
        raise AssertionError(
            "the console was read by a process that carries the marker"
        )

    monkeypatch.setattr(getpass, "getpass", _no_read)
    monkeypatch.setattr("ract.console_interrupt.read_line", _no_read)
    return isolated


@pytest.fixture
def person(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: True)
    return isolated


def _config(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    config = folder / "ract.yaml"
    config.write_text("manager_provider: local\n", encoding="utf-8")
    return config


# ------------------------------------------------------------ the shared read


def test_console_read_allowed_is_no_with_the_marker(
    child_with_console: Path,
) -> None:
    assert terminal_gate.console_read_allowed() is False


def test_console_read_allowed_is_yes_for_a_person(person: Path) -> None:
    assert terminal_gate.console_read_allowed() is True


def test_console_read_allowed_needs_a_console_on_stdout_too(
    person: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        terminal_gate, "stream_is_console", lambda stream: stream is sys.stdin
    )
    assert terminal_gate.console_read_allowed() is False


def test_read_consent_line_does_not_read_with_the_marker(
    child_with_console: Path,
) -> None:
    with pytest.raises(EOFError):
        terminal_gate.read_consent_line("Write it? [y/N] ")


def test_read_passphrase_refuses_with_the_marker(child_with_console: Path) -> None:
    from ract.policy.operator_key import PassphraseNeedsTerminal, read_passphrase

    with pytest.raises(PassphraseNeedsTerminal):
        read_passphrase("Passphrase: ")


def test_read_passphrase_refuses_when_stdout_is_not_a_console(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.policy.operator_key import PassphraseNeedsTerminal, read_passphrase

    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(
        terminal_gate, "stream_is_console", lambda stream: stream is sys.stdin
    )
    monkeypatch.setattr(
        getpass, "getpass", lambda *a, **k: pytest.fail("a passphrase was read")
    )
    with pytest.raises(PassphraseNeedsTerminal):
        read_passphrase("Passphrase: ")


def test_read_passphrase_reads_for_a_person(
    person: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.policy.operator_key import read_passphrase

    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "secret words")
    assert read_passphrase("Passphrase: ") == "secret words"


# ------------------------------------------------------------ policy verbs


def test_policy_keygen_is_refused_for_a_marked_child(
    child_with_console: Path,
) -> None:
    from ract.policy.cli import policy_command

    assert policy_command(["keygen"]) == 3
    assert not (child_with_console / "cfg").exists()
    assert not (child_with_console / "state").exists()


def test_policy_init_guided_is_refused_for_a_marked_child(
    child_with_console: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.policy import cli, guided

    def _boom(*args: Any, **kwargs: Any) -> int:
        raise AssertionError("the guided grant ran for a marked child")

    monkeypatch.setattr(guided, "guided_init", _boom)
    config = _config(child_with_console / "project")
    assert cli.policy_command(["init", "--guided", "--config", str(config)]) == 3


def test_policy_add_rule_is_refused_for_a_marked_child(
    child_with_console: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.policy import cli, guided

    def _boom(*args: Any, **kwargs: Any) -> int:
        raise AssertionError("add_rule ran for a marked child")

    monkeypatch.setattr(guided, "add_rule", _boom)
    config = _config(child_with_console / "project")
    argv = ["add-rule", "lint", "--config", str(config), "--", "python", "-m", "x"]
    assert cli.policy_command(argv) == 3


def test_policy_sign_does_not_ask_a_marked_child(
    child_with_console: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ract.policy import cli, grant

    project = child_with_console / "project"
    (project / ".ract").mkdir(parents=True)
    (project / ".ract" / "policy.yaml").write_text("x: 1\n", encoding="utf-8")

    class _Policy:
        sandbox = "best_effort"

    monkeypatch.setattr(cli, "load_public", lambda *a, **k: object())
    monkeypatch.setattr(grant, "parse_policy", lambda text: _Policy())
    monkeypatch.setattr(cli, "policy_summary", lambda policy: [])
    assert cli._sign(project) == 1
    assert "Nothing was signed" in capsys.readouterr().out


def test_policy_confirm_is_no_for_a_marked_child(child_with_console: Path) -> None:
    from ract.policy.cli import _confirm

    assert _confirm("Sign this policy? [y/N] ") is False


# ------------------------------------------------------------ handshakes, anchor


def test_handshakes_approve_does_not_unlock_for_a_marked_child(
    child_with_console: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import cli
    from ract.policy import operator_key

    monkeypatch.setattr(operator_key, "load_public", lambda *a, **k: object())
    assert cli._operator_signer() is None


def test_trace_anchor_signer_refuses_a_marked_child(
    child_with_console: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.policy import operator_key
    from ract.trace import anchor

    class _Public:
        key_id = "ed25519:0000000000000000"

    monkeypatch.setattr(operator_key, "load_public", lambda *a, **k: _Public())
    with pytest.raises(anchor.AnchorRefused):
        anchor._signer()


# ------------------------------------------------------------ mcp import


def test_mcp_import_is_headless_for_a_marked_child(
    child_with_console: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import cli, mcp_import

    seen: dict[str, Any] = {}

    def _record(config: Path, source: Path, *, interactive: bool, **kw: Any) -> int:
        seen["interactive"] = interactive
        return 1

    monkeypatch.setattr("ract.tui.stdin_is_terminal", lambda: True)
    monkeypatch.setattr(sys, "stdout", _FakeConsoleOut())
    monkeypatch.setattr(mcp_import, "run_import", _record)
    config = _config(child_with_console / "project")
    cli._mcp_import(config.parent / "editor.json", config, False)
    assert seen["interactive"] is False


def test_mcp_import_default_question_is_not_read_for_a_marked_child(
    child_with_console: Path,
) -> None:
    import json

    from ract import mcp_import

    config = _config(child_with_console / "project")
    source = config.parent / "mcp.json"
    source.write_text(
        json.dumps({"mcpServers": {"one": {"command": "python", "args": ["-m", "x"]}}}),
        encoding="utf-8",
    )
    before = config.read_text(encoding="utf-8")
    mcp_import.run_import(config, source, interactive=True)
    assert config.read_text(encoding="utf-8") == before


# ------------------------------------------------------------ promote


def test_promote_interactive_check_uses_the_marker(
    child_with_console: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import sketch

    monkeypatch.setattr("ract.tui.stdin_is_terminal", lambda: True)
    monkeypatch.setattr(sys, "stdout", _FakeConsoleOut())
    assert sketch._interactive() is False


def test_promote_interactive_check_is_yes_for_a_person(
    person: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import sketch

    monkeypatch.setattr("ract.tui.stdin_is_terminal", lambda: True)
    monkeypatch.setattr(sys, "stdout", _FakeConsoleOut())
    assert sketch._interactive() is True


def test_promote_is_refused_for_a_marked_child(
    child_with_console: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import sketch

    monkeypatch.setattr("ract.tui.stdin_is_terminal", lambda: True)
    monkeypatch.setattr(sys, "stdout", _FakeConsoleOut())
    out = _FakeConsoleOut()
    config = _config(child_with_console / "project")
    code = sketch.promote_command(
        ["s-0000abcd", "--yolo", "--config", str(config)],
        out=out,  # type: ignore[arg-type]
    )
    assert code != 0
    assert "needs a person at a terminal" in "".join(out.lines)


# ------------------------------------------------------------ verbs gated now


def test_source_digest_lock_is_refused_without_a_person(
    isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ract import cli, source_digest

    monkeypatch.delenv("RACT_RUN_ID", raising=False)

    def _boom(*args: Any, **kwargs: Any) -> Path:
        raise AssertionError("the golden hash was rewritten without a person")

    monkeypatch.setattr(source_digest, "rewrite_golden_hash_constant", _boom)
    assert cli._source_digest_command(["--lock"]) == 2
    assert "needs a person at a terminal" in capsys.readouterr().err


def test_source_digest_lock_is_refused_for_a_marked_child_with_a_console(
    child_with_console: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import cli, source_digest

    def _boom(*args: Any, **kwargs: Any) -> Path:
        raise AssertionError("the golden hash was rewritten for a marked child")

    monkeypatch.setattr(source_digest, "rewrite_golden_hash_constant", _boom)
    assert cli._source_digest_command(["--lock"]) == 2


def test_consolidate_rollback_is_refused_without_a_person(
    isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ract import cli, consolidate

    monkeypatch.delenv("RACT_RUN_ID", raising=False)

    class _Applier:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            return None

        def rollback(self, proposal_id: str) -> Any:
            raise AssertionError("files were restored without a person")

    monkeypatch.setattr(consolidate, "ConsolidationApplier", _Applier)
    code = cli._consolidate_command(
        ["rollback", "--id", "h-1", "--project-dir", str(isolated)]
    )
    assert code == 2
    assert "needs a person at a terminal" in capsys.readouterr().err


# ------------------------------------------------------------ output paths

_PROTECTED_OUTPUTS = [
    "AGENTS.md",
    "CLAUDE.md",
    ".claude/settings.json",
    ".githooks/pre-commit",
    ".github/workflows/ci.yml",
    ".vscode/tasks.json",
    ".envrc",
    ".pre-commit-config.yaml",
    "conftest.py",
    "pyproject.toml",
    ".git/hooks/pre-commit",
    ".ract/policy.yaml",
    "ract.yaml",
    "ract.ship.yaml",
    "policy.yaml",
    "sub/AGENTS.md",
]


@pytest.mark.parametrize("name", _PROTECTED_OUTPUTS)
def test_protected_places_are_refused_without_a_person(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    from ract.output_path import refuse_output

    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: False)
    monkeypatch.chdir(tmp_path)
    assert refuse_output(tmp_path / name) == 2
    assert "[ract]" in capsys.readouterr().err


@pytest.mark.parametrize("name", _PROTECTED_OUTPUTS)
def test_protected_places_are_refused_for_a_person_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, person: Path, name: str
) -> None:
    from ract.output_path import refuse_output

    monkeypatch.chdir(tmp_path)
    assert refuse_output(tmp_path / name) == 2
    assert refuse_output(tmp_path.parent / "elsewhere" / name) == 2


def test_a_person_may_still_write_a_plain_file_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, person: Path
) -> None:
    from ract.output_path import refuse_output

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    assert refuse_output(tmp_path / "elsewhere" / "report.json") is None


@pytest.mark.parametrize("name", ["CONOUT$", "conin$", "nul .txt", "COM¹", "LPT².log"])
def test_more_device_names_are_never_a_file(tmp_path: Path, name: str) -> None:
    from ract.output_path import output_problem

    problem = output_problem(tmp_path / name, [tmp_path], "--output", confine=False)
    assert "stream or a device" in problem


def test_the_write_tool_and_the_output_check_share_one_list() -> None:
    from ract import output_path, protected_paths
    from ract.tools import write

    assert output_path.PROTECTED_FOLDERS == protected_paths.PROTECTED_OUTPUT_FOLDERS
    assert output_path.PROTECTED_NAMES == protected_paths.PROTECTED_OUTPUT_NAMES
    for folder in (".github", ".githooks", ".vscode", ".claude"):
        assert folder in protected_paths.PROTECTED_OUTPUT_FOLDERS
    for name in ("agents.md", "claude.md", ".envrc", "conftest.py", "pyproject.toml"):
        assert name in protected_paths.PROTECTED_OUTPUT_NAMES
    assert write.RUNNER_CONFIG_FILES <= protected_paths.PROTECTED_OUTPUT_NAMES
    assert ".githooks/*" in write.EXECUTABLE_CONFIG_GLOBS


@pytest.mark.parametrize("above", ["venv", ".vscode", ".github", "hooks"])
def test_a_person_may_write_under_a_folder_far_above_named_like_a_protected_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, person: Path, above: str
) -> None:
    from ract.output_path import refuse_output

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    target = tmp_path / above / "work" / "reports" / "report.json"
    assert refuse_output(target) is None


def test_a_person_is_refused_git_at_any_depth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, person: Path
) -> None:
    from ract.output_path import refuse_output

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    assert refuse_output(tmp_path / "o" / ".git" / "a" / "b" / "c.txt") == 2


# ------------------------------------------------- the repository trust prompts


def _untrusted_repository(folder: Path) -> Path:
    import json

    hooks = folder / ".ract" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "pre_edit.json").write_text(
        json.dumps({"phase": "pre", "name": "edit", "command": ["echo hi"]}),
        encoding="utf-8",
    )
    return folder


def test_the_trust_prompt_may_not_be_asked_of_a_marked_child(
    child_with_console: Path,
) -> None:
    from ract import trust

    assert trust.may_ask_trust() is False
    with pytest.raises(EOFError):
        trust.read_trust_answer("question: ")


def test_trust_decide_does_not_read_or_record_for_a_marked_child(
    child_with_console: Path,
) -> None:
    from ract import trust

    trust._DECIDED.clear()
    root = _untrusted_repository(child_with_console / "repo")
    assert trust.decide(root, interactive=True) is False
    assert trust.is_trusted(root) is False


def test_confirm_loop_does_not_read_or_record_for_a_marked_child(
    child_with_console: Path,
) -> None:
    from ract import trust

    trust._DECIDED.clear()
    root = _untrusted_repository(child_with_console / "repo")
    (root / "conftest.py").write_text("", encoding="utf-8")
    assert trust.confirm_loop(root, interactive=True) is False
    assert trust.is_trusted(root) is False


def test_the_trust_prompt_reads_for_a_person(
    person: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import trust

    monkeypatch.setattr("ract.console_interrupt.read_line", lambda prompt="": "t")
    assert trust.may_ask_trust() is True
    assert trust.read_trust_answer("question: ") == "t"


def test_the_policy_hook_question_is_not_asked_of_a_marked_child(
    child_with_console: Path,
) -> None:
    from ract import hook_system

    assert hook_system.person_can_answer(sys.stderr) is False


def test_a_step_approval_is_not_read_by_a_marked_child(
    child_with_console: Path,
) -> None:
    from ract import approval_callback

    with pytest.raises(EOFError):
        approval_callback._read("approve? ")


# ------------------------------------------------------------ the session


def _no_session(*args: Any, **kwargs: Any) -> int:
    raise AssertionError("a session was opened by a process with the marker")


def test_a_marked_child_cannot_open_a_session(
    child_with_console: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ract import cli, repl

    monkeypatch.setattr(repl, "run_repl", _no_session)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.chdir(child_with_console)
    assert cli.main(["repl"]) == 2
    assert cli.main([]) == 2
    assert "RACT_RUN_ID" in capsys.readouterr().err


def test_a_session_turn_is_not_a_person_with_the_marker(
    child_with_console: Path,
) -> None:
    from ract import turn_context

    turn_context.bind(None, lambda kind, data: None, terminal=True)
    try:
        assert turn_context.person_at_terminal() is False
    finally:
        turn_context.bind(None, None)


def test_a_session_turn_is_a_person_without_the_marker(person: Path) -> None:
    from ract import turn_context

    turn_context.bind(None, lambda kind, data: None, terminal=True)
    try:
        assert turn_context.person_at_terminal() is True
    finally:
        turn_context.bind(None, None)
