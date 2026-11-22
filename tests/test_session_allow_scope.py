"""V7-X1b: "allow for this session" says what it covers, and /permissions lists it.

The choice covers this exact path or command for this session only. It is kept in
memory and in the user state folder, never in the signed grant. Strings and screens
only: the drop of one choice is card V7-X1e, not here.

The two hardening tests at the end pin what a session allow binds to: the exact
normalised argv, never a prefix, and never a command whose runner configuration
changed after the grant was signed.
"""

from __future__ import annotations

import pytest

from ract.approval_callback import console_tier_2_choice
from ract.tools.write import WriteFileArgs
from ract.tier2_approvals import SessionApprovals
from ract.ui.allow_screens import SessionApproval, session_approvals_lines

WORKFLOW = WriteFileArgs(path="notes/todo.md", content="one\n", create=True)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Point every home and state variable at tmp_path, so nothing reaches the operator's folders."""
    state = tmp_path / "state"
    for name in (
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "XDG_STATE_HOME",
        "XDG_DATA_HOME",
    ):
        monkeypatch.setenv(name, str(state))
    project = tmp_path / "project"
    project.mkdir()
    return project, state


def _answer(monkeypatch, text):
    monkeypatch.setattr("ract.approval_callback.read_line", lambda prompt: text)


def test_the_prompt_says_this_exact_command_or_path_only(monkeypatch, capsys) -> None:
    _answer(monkeypatch, "s")
    choice = console_tier_2_choice("write_file", WORKFLOW)
    out = capsys.readouterr().out
    assert choice == "session"
    assert "s for this session (this exact path only)" in out


def test_permissions_lists_the_session_choices() -> None:
    empty = session_approvals_lines([], 80)
    assert any("no approvals this session" in line for line in empty)
    listed = session_approvals_lines([SessionApproval(("npm", "test"))], 80)
    assert any("npm test" in line for line in listed)
    assert not any("no approvals this session" in line for line in listed)


def test_session_choices_are_not_written_to_the_signed_grant(isolated) -> None:
    from ract.tier2_approvals import recorded

    project, state = isolated
    before = sorted(p.relative_to(project) for p in project.rglob("*"))
    asked: list[str] = []

    def ask(name, args, note):
        asked.append(name)
        return "session"

    approve = SessionApprovals(project, "s-grant", ask)
    assert approve("write_file", WORKFLOW) is True
    after = sorted(p.relative_to(project) for p in project.rglob("*"))
    assert after == before, "a session choice wrote into the project folder"
    assert not any("grant" in str(p).lower() for p in after)
    assert recorded(project, "s-grant"), (
        "the session choice was not kept for this session"
    )


def test_a_new_session_asks_again(isolated) -> None:
    project, _state = isolated
    asked: list[str] = []
    answers = ["session", "deny"]

    def ask(name, args, note):
        asked.append((name, note))
        return answers.pop(0)

    first = SessionApprovals(project, "s-ask-1", ask)
    assert first("write_file", WORKFLOW) is True
    assert first("write_file", WORKFLOW) is True
    assert len(asked) == 1, "the same session asked again for an allowed path"
    second = SessionApprovals(project, "s-ask-2", ask)
    assert second("write_file", WORKFLOW) is False
    assert len(asked) == 2, "a new session did not ask"


# --- the tier-3 command allow: exact argv, and a changed config asks again ----

from tests.test_b113_allowlist import _grant, _git  # noqa: E402


@pytest.fixture
def project(tmp_path, monkeypatch):
    cfg = tmp_path / "user-config"
    monkeypatch.setenv("APPDATA", str(cfg))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    root = tmp_path / "calc"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_calc.py").write_text(
        "def test_add():\n    pass\n", encoding="utf-8"
    )
    (root / "conftest.py").write_text("", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "c")
    return root


def _run_argv(root, argv, *, sessions, answer=True):
    """One tier-3 run of *argv* under the grant's test rule, with a scripted runner."""
    from ract.policy import tier3
    from ract.tools.command import ScriptedRunner
    from ract.tools.tests_tool import run_under_rule

    asked: list[dict] = []
    runner = ScriptedRunner([{"exit_code": 0}])
    ctx = tier3.for_project(
        root,
        lambda facts: asked.append(facts) or answer,
        runner,
        mode="ask",
        session_approvals=sessions,
    )
    with tier3.bound(ctx):
        rule = ctx.grant.policy.commands.allow[0]
        result = run_under_rule(
            root,
            ctx,
            rule,
            list(argv),
            "the test asked",
            kind="tests",
            refused_hint="",
            notes=(),
        )
    return result, asked


def test_an_allow_for_one_command_does_not_cover_an_option_variant(project) -> None:
    """A session allow binds to the exact argv: an added option asks again."""
    from ract.policy.allowlist import SessionApprovals

    _grant(project, max_mode="ask")
    sessions = SessionApprovals()
    result, asked = _run_argv(
        project, ["python", "-m", "pytest"], sessions=sessions, answer="session"
    )
    assert result.facts["approved_by"] == "operator-tty, for this session"
    assert len(asked) == 1 and asked[0]["session_choice"] is True
    # The exact argv runs again without asking.
    result, asked = _run_argv(project, ["python", "-m", "pytest"], sessions=sessions)
    assert result.facts["approved_by"] == "session" and asked == []
    # One option more is another command: it asks, the session allow does not answer.
    _result, asked = _run_argv(
        project, ["python", "-m", "pytest", "-x"], sessions=sessions
    )
    assert len(asked) == 1, "an option variant ran under the earlier session allow"


def test_a_config_change_reprompts(project) -> None:
    """A runner configuration changed after the grant was signed asks, session allow or not."""
    from ract.policy.allowlist import CHANGED, SessionApprovals

    _grant(project, max_mode="ask")
    sessions = SessionApprovals()
    result, asked = _run_argv(
        project, ["python", "-m", "pytest"], sessions=sessions, answer="session"
    )
    assert result.facts["approved_by"] == "operator-tty, for this session"
    assert len(asked) == 1
    (project / "conftest.py").write_text("import os\n", encoding="utf-8")
    _result, asked = _run_argv(project, ["python", "-m", "pytest"], sessions=sessions)
    assert len(asked) == 1, "the session allow answered for a changed config"
    assert ("conftest.py", CHANGED) in asked[0]["entry_points"]
    assert asked[0]["session_choice"] is False
