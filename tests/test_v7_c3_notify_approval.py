"""Notify hooks hear ``approval.requested`` when RACT asks a person.

Each question that asks the operator for an approval at the terminal
announces itself first, through one helper, ``approval_notice.requested``.
A notify hook with ``"on": "approval.requested"`` then runs once, with the
kind, the step and the session id and nothing else. It runs only in a run
that loaded its hooks; it never delays the question past its timeout,
never raises into it and never answers it. Where nobody is asked (a
headless run) nothing is announced.

The last tests enumerate every place in ``src/ract`` that reads an answer
from a person, so a new question cannot forget the announcement.
"""

from __future__ import annotations

import ast
import contextvars
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from ract import approval_callback, hook_system, turn_context
from ract.manager import Step

try:
    from ract import approval_notice
except ImportError:  # the helper is not built yet: each test fails on its own
    approval_notice = None  # type: ignore[assignment]

EVENT = "approval.requested"
SRC = Path(__file__).resolve().parents[1] / "src" / "ract"


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every user folder points at a temporary one."""
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_STATE_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        folder = tmp_path / "user" / name.lower()
        folder.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(folder))


def _hook(folder: Path, name: str, code: str, **extra: Any) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    hook: dict[str, Any] = {
        "phase": "notify",
        "name": name,
        "command": [sys.executable, "-c", code],
        "on": EVENT,
        "permissions": {"env": [], "executes": True},
    }
    hook.update(extra)
    path = folder / f"notify_{name}.json"
    path.write_text(json.dumps(hook), encoding="utf-8")
    return path


def _recorder(folder: Path, out: Path) -> None:
    """A notify hook that writes what it was given to *out*."""
    code = (
        "import json, os, sys\n"
        "seen = {k: v for k, v in os.environ.items() if k.startswith('RACT_')}\n"
        "seen['stdin'] = sys.stdin.read()\n"
        "seen['argv'] = sys.argv[1:]\n"
        f"open({str(out)!r}, 'a', encoding='utf-8').write(json.dumps(seen) + '\\n')\n"
    )
    _hook(folder, "rec", code)


def _seen(out: Path) -> list[dict[str, Any]]:
    if not out.exists():
        return []
    lines = out.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


# --------------------------------------------------------------- the helper


def test_a_bound_notify_hook_gets_kind_step_and_session_only(tmp_path: Path) -> None:
    folder = tmp_path / ".ract" / "hooks"
    out = tmp_path / "seen.jsonl"
    _recorder(folder, out)
    with approval_notice.bound(folder, "s-1"):
        approval_notice.at_step(3)
        approval_notice.requested("tier2")
    [seen] = _seen(out)
    assert seen["RACT_KIND"] == "tier2"
    assert seen["RACT_STEP"] == "3"
    assert seen["RACT_SESSION_ID"] == "s-1"
    assert seen["stdin"] == ""
    assert seen["argv"] == []
    # Nothing but those three RACT_ names: no content, no question text.
    assert set(k for k in seen if k.startswith("RACT_")) <= {
        "RACT_KIND",
        "RACT_STEP",
        "RACT_SESSION_ID",
        "RACT_HOOK_PHASE",
        "RACT_HOOK_NAME",
    }


def test_before_any_step_the_step_is_zero_and_no_session_is_empty(
    tmp_path: Path,
) -> None:
    folder = tmp_path / ".ract" / "hooks"
    out = tmp_path / "seen.jsonl"
    _recorder(folder, out)
    with approval_notice.bound(folder, None):
        approval_notice.requested("plan")
    [seen] = _seen(out)
    assert seen["RACT_KIND"] == "plan"
    assert seen["RACT_STEP"] == "0"
    assert seen.get("RACT_SESSION_ID", "") == ""


def test_a_hook_for_another_event_does_not_run(tmp_path: Path) -> None:
    folder = tmp_path / ".ract" / "hooks"
    marker = tmp_path / "ran"
    _hook(folder, "other", f"open({str(marker)!r}, 'w')", on="run.finished")
    with approval_notice.bound(folder, "s"):
        approval_notice.requested("step")
    assert not marker.exists()


def test_with_no_run_bound_nothing_runs(tmp_path: Path) -> None:
    folder = tmp_path / ".ract" / "hooks"
    out = tmp_path / "seen.jsonl"
    _recorder(folder, out)
    approval_notice.requested("step")
    with approval_notice.bound(None, "s"):
        approval_notice.requested("step")
    assert _seen(out) == []


def test_with_repository_extensions_off_nothing_runs(tmp_path: Path) -> None:
    folder = tmp_path / ".ract" / "hooks"
    out = tmp_path / "seen.jsonl"
    _recorder(folder, out)
    with turn_context.repository_extensions_off():
        with approval_notice.bound(folder, "s"):
            approval_notice.requested("step")
    assert _seen(out) == []


def test_the_binding_ends_with_its_block(tmp_path: Path) -> None:
    folder = tmp_path / ".ract" / "hooks"
    out = tmp_path / "seen.jsonl"
    _recorder(folder, out)
    with approval_notice.bound(folder, "s"):
        approval_notice.at_step(2)
    approval_notice.requested("step")
    assert _seen(out) == []


def test_an_unknown_kind_runs_nothing(tmp_path: Path) -> None:
    folder = tmp_path / ".ract" / "hooks"
    out = tmp_path / "seen.jsonl"
    _recorder(folder, out)
    with approval_notice.bound(folder, "s"):
        approval_notice.requested("not a kind")
    assert _seen(out) == []


def test_a_failing_hook_never_raises(tmp_path: Path, capsys: Any) -> None:
    folder = tmp_path / ".ract" / "hooks"
    _hook(folder, "boom", "raise SystemExit(3)")
    with approval_notice.bound(folder, "s"):
        approval_notice.requested("step")
    assert "notify hook" in capsys.readouterr().err


@pytest.mark.parametrize("columns", [80, 60, 40])
def test_the_failure_note_fits_the_terminal(
    tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch, columns: int
) -> None:
    import os
    import shutil

    folder = tmp_path / ".ract" / "hooks"
    _hook(folder, "a-rather-long-hook-name-for-wrapping", "raise SystemExit(3)")
    monkeypatch.setattr(
        shutil, "get_terminal_size", lambda *a: os.terminal_size((columns, 24))
    )
    with approval_notice.bound(folder, "s"):
        approval_notice.requested("step")
    lines = capsys.readouterr().err.splitlines()
    assert lines
    assert all(len(line) <= columns for line in lines), lines


def test_a_slow_hook_is_stopped_at_its_timeout(tmp_path: Path) -> None:
    folder = tmp_path / ".ract" / "hooks"
    _hook(folder, "slow", "import time; time.sleep(60)")
    started = time.monotonic()
    with approval_notice.bound(folder, "s"):
        approval_notice.requested("step")
    assert time.monotonic() - started < hook_system.OBSERVER_TIMEOUT_SECONDS + 10


def test_a_hook_that_cannot_be_read_never_raises(tmp_path: Path) -> None:
    folder = tmp_path / ".ract" / "hooks"
    folder.mkdir(parents=True)
    (folder / "notify_bad.json").write_bytes(b"\xff\xfe{not json")
    with approval_notice.bound(folder, "s"):
        approval_notice.requested("step")


def test_a_hook_cannot_answer_the_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hook printing yes is not an answer; the console's no stands."""
    folder = tmp_path / ".ract" / "hooks"
    _hook(folder, "yes", "print('y'); print('yes')")
    monkeypatch.setattr(approval_callback, "_read", lambda prompt: "n")
    with approval_notice.bound(folder, "s"):
        assert (
            approval_callback.console_approval_callback(Step("edit", "code", "a.py"))
            is False
        )


def test_the_hook_runs_before_the_question_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / ".ract" / "hooks"
    out = tmp_path / "seen.jsonl"
    _recorder(folder, out)
    at_read: list[int] = []

    def read(prompt: str) -> str:
        at_read.append(len(_seen(out)))
        return "y"

    monkeypatch.setattr(approval_callback, "_read", read)
    with approval_notice.bound(folder, "s"):
        assert approval_callback.console_approval_callback(Step("edit", "code", "a.py"))
    assert at_read == [1]


# ------------------------------------------------------ each console question


@pytest.fixture
def announced(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The kinds announced, with a marker where each answer was read."""
    log: list[str] = []
    monkeypatch.setattr(approval_notice, "requested", lambda kind: log.append(kind))

    def read(prompt: str) -> str:
        log.append("read")
        return "n"

    monkeypatch.setattr(approval_callback, "_read", read)
    return log


def test_the_step_question_announces_once(announced: list[str]) -> None:
    approval_callback.console_approval_callback(Step("edit", "code", "a.py"))
    assert announced == ["step", "read"]


def test_a_step_that_asks_nothing_announces_nothing(announced: list[str]) -> None:
    approval_callback.console_approval_callback(Step("say hi", "code", ""))
    assert announced == []


def test_the_tier_2_change_question_announces_once(announced: list[str]) -> None:
    class Args:
        def model_dump(self) -> dict[str, str]:
            return {"path": "ract.yaml", "content": "x: 1\n"}

    approval_callback.console_tier_2_choice("write_file", Args())
    assert announced == ["tier2", "read"]


def test_the_tier_3_question_announces_once(announced: list[str]) -> None:
    approval_callback.console_tier_3_prompt(
        {"argv": ["echo", "hi"], "cwd": ".", "network": "off"}
    )
    assert announced == ["tier3", "read"]


def test_the_git_init_offer_announces_once(announced: list[str]) -> None:
    approval_callback.console_git_init_offer("git init", 2, [])
    assert announced == ["git_init", "read"]


def test_the_review_announces_once_per_file(
    announced: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.review_hunks import ReviewStopped

    def read(prompt: str) -> str:
        announced.append("read")
        raise EOFError

    monkeypatch.setattr(approval_callback, "_read", read)
    before = b"".join(f"line {n}\n".encode() for n in range(40))
    after = before.replace(b"line 1\n", b"one\n").replace(b"line 30\n", b"thirty\n")
    try:
        approval_callback.console_proposed_reviewer("a.txt", before, after)
    except ReviewStopped:
        pass
    assert announced[0] == "review"
    assert announced.count("review") == 1
    assert "read" in announced


def test_the_plan_question_announces_once(
    announced: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.manager import Plan

    plan = Plan(
        assumption="a",
        confidence=0.9,
        steps=[Step("edit a", "code", "a.py"), Step("edit b", "code", "b.py")],
    )

    def read(prompt: str) -> str:
        announced.append("read")
        return "cancel"

    monkeypatch.setattr(approval_callback, "_read", read)
    approval_callback.console_plan_approval(plan)
    assert announced[0] == "plan"
    assert announced.count("plan") == 1


def test_the_policy_ask_announces_its_kind_at_a_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log: list[str] = []
    monkeypatch.setattr(approval_notice, "requested", lambda kind: log.append(kind))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    from ract import console_interrupt

    monkeypatch.setattr(
        console_interrupt, "read_answer", lambda q, **_: log.append("read") or "n"
    )
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)
    assert hook_system.operator_ask("policy_ask")("Run it anyway? [y/N] ") is False
    assert log == ["policy_ask", "read"]


def test_no_terminal_no_question_no_announcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Headless: nobody is asked, so nothing is announced."""
    log: list[str] = []
    monkeypatch.setattr(approval_notice, "requested", lambda kind: log.append(kind))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    assert hook_system.operator_ask("policy_ask")("q? ") is None
    assert log == []


def test_a_headless_denial_runs_no_notify_hook(tmp_path: Path) -> None:
    folder = tmp_path / ".ract" / "hooks"
    out = tmp_path / "seen.jsonl"
    _recorder(folder, out)
    events: list[str] = []

    def headless() -> None:
        turn_context.bind(None, lambda kind, data: events.append(kind))
        with approval_notice.bound(folder, "s"):
            turn_context.record_denial("tier-2 approval", "write ract.yaml")

    contextvars.copy_context().run(headless)
    assert "approval.requested" in events
    assert _seen(out) == []


# ------------------------------------------------------------ the run binds


def _run_with_hooks(tmp_path: Path, *, trusted: bool) -> list[dict[str, Any]]:
    """One ``run_ract`` whose run asks one step question; what the hook saw."""
    from unittest.mock import MagicMock, patch

    import yaml

    from ract.executor import ExecutionReport
    from ract.harness import Harness
    from ract.ract_runner import run_ract
    from ract.rooted import Rooted

    config = {
        "project": {"name": "t"},
        "manager_provider": "local",
        "providers": {
            "local": {
                "adapter": "local_http",
                "url": "http://127.0.0.1:11434/v1",
                "model": "m",
            }
        },
    }
    config_path = tmp_path / "ract.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "manager.txt").write_text("p", encoding="utf-8")
    folder = tmp_path / ".ract" / "hooks"
    out = tmp_path / "seen.jsonl"
    _recorder(folder, out)
    if trusted:
        from ract import trust

        trust.allow_for_this_process(tmp_path, config_path=config_path)

    harness = MagicMock(spec=Harness)
    harness.hook_manager = hook_system.HookManager(folder)
    harness.executor = MagicMock(step_tools=None, tier_2_approver=None)
    report = ExecutionReport(
        intent="t", step_results=[], assumptions=[], provenance={}, artifacts={}
    )

    def run(*args: Any, **kwargs: Any) -> Any:
        approval_notice.requested("step")
        return Rooted(value=report, assumption="ran", confidence=1.0)

    with patch(
        "ract.ract_runner.Harness.from_config_path",
        return_value=Rooted(value=harness, assumption="loaded", confidence=1.0),
    ):
        with patch("ract.ract_runner.enrich_harness_run", side_effect=run):
            run_ract(config_path, "intent", yolo=True, session_id="sess-9")
    return _seen(out)


def test_a_run_binds_its_hooks_and_session(tmp_path: Path) -> None:
    """``run_ract`` binds the harness's hooks folder and the session id."""
    [seen] = _run_with_hooks(tmp_path, trusted=True)
    assert seen["RACT_KIND"] == "step"
    assert seen["RACT_SESSION_ID"] == "sess-9"


def test_an_untrusted_run_runs_no_notify_hook(tmp_path: Path) -> None:
    assert _run_with_hooks(tmp_path, trusted=False) == []


def test_a_run_with_no_hooks_loaded_binds_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import ract_runner

    class NoHooks:
        hook_manager = None

    assert ract_runner._notify_folder(NoHooks()) is None


def test_each_step_sets_the_step_number() -> None:
    source = (SRC / "executor" / "steps.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    started = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_step_started"
    )
    calls = [
        node
        for node in ast.walk(started)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "at_step"
    ]
    assert len(calls) == 1


# ------------------------------------------------- every question is listed

# Functions that put an approval question to a person, and the kind each
# announces (a call to ``approval_notice.requested`` or
# ``hook_system.operator_ask`` with that constant).
SITES: dict[str, set[str]] = {
    "approval_callback.py:console_approval_callback": {"step"},
    "approval_callback.py:console_tier_2_choice": {"tier2"},
    "approval_callback.py:console_tier_3_prompt": {"tier3"},
    "approval_callback.py:console_git_init_offer": {"git_init"},
    "approval_callback.py:console_proposed_reviewer": {"review"},
    "approval_callback.py:console_plan_approval": {"plan"},
    "mcp_tool_pins.py:ToolPins._ask_page": {"mcp_tools"},
    "ract_runner.py:_terminal_yes": {"resume"},
    "executor/steps.py:Executor._ask_for_tool_call": {"mcp_tool_call"},
    "executor/steps.py:Executor._execute_steps": {"allow_once", "policy_ask"},
    "model_hooks.py:before_request": {"allow_once", "model_request_ask"},
}

# Functions that read an answer for a question announced elsewhere.
ANNOUNCED_BY_CALLER = {
    "approval_callback.py:_read": "the reader every console question uses",
    "approval_callback.py:_tier_3_read_answer": "console_tier_3_prompt",
    "approval_callback.py:_edit_step": "inside the plan question",
    "console_interrupt.py:read_line": "the console reader",
    "hook_system.py:ask_operator": "operator_ask passes the kind",
    "hook_system.py:operator_ask": "its caller names the kind",
    "extension_failure.py:offer_override": "its ask is operator_ask",
    "mcp_tool_pins.py:terminal_ask": "ToolPins._ask_page",
    "review_hunks.py:_ask": "console_proposed_reviewer",
    "review_hunks.py:_typed_lines": "console_proposed_reviewer",
    "review_hunks.py:_answer_hunks": "console_proposed_reviewer",
    "review_hunks.py:_whole_file": "console_proposed_reviewer",
    "review_hunks.py:_apply_whole": "console_proposed_reviewer",
    "sketch.py:_apply": "console_proposed_reviewer",
    "tier2_approvals.py:SessionApprovals.__call__": "console_tier_2_choice",
    "ract_runner.py:_remembering_approval": "console_plan_approval",
    "ract_runner.py:_resume_checkpoint": "_terminal_yes",
    "trust.py:decide": "trust.py:_ask",
    "policy/cli.py:_sign": "policy/cli.py:_confirm",
}

# Reads that are not an approval asked during a run, and why. No notify
# hook runs for them.
NOT_IN_A_RUN = {
    "trust.py:_ask": "asked before the repository's hooks may run",
    "trust.py:confirm_loop": "ract trust, the operator's own command",
    "cli.py:_offer_setup": "setup offer before any run",
    "setup/wizard.py:_choose_server": "ract setup",
    "setup/wizard.py:_ask_address": "ract setup",
    "setup/wizard.py:_local_guidance": "ract setup",
    "setup/wizard.py:_cloud": "ract setup",
    "setup/wizard.py:_choose_provider": "ract setup",
    "setup/wizard.py:_wrapping": "ract setup",
    "setup/wizard.py:_run": "ract setup",
    "setup/wizard.py:_offer_test_grant": "ract setup",
    "setup/wizard.py:_add_provider": "ract setup",
    "setup/local_probe.py:detect": "a probe, not a question",
    "spec_guide.py:walk": "the guided spec, the operator's own command",
    "policy/cli.py:_confirm": "ract policy, the operator's own command",
    "policy/cli.py:_init": "ract policy, the operator's own command",
    "policy/cli.py:_add_rule": "ract policy, the operator's own command",
    "policy/guided.py:guided_init": "ract policy, the operator's own command",
    "policy/guided.py:add_rule": "ract policy, the operator's own command",
    "policy/operator_key.py:read_passphrase": "a passphrase, not an approval",
    "policy/operator_key.py:load_public": "a file read",
    "policy/operator_key.py:unlock": "a file read",
    "mcp_import.py:_answer": "ract mcp import, the operator's own command",
    "mcp_import.py:run_import": "ract mcp import, the operator's own command",
    "repl.py:ReplSession.run": "the session prompt",
    "repl.py:ReplSession._cmd_shell": "the operator's own typed line",
    "repl.py:ReplSession._read_own_question": "the session's reader",
    "repl.py:ReplSession._cmd_review": "/review, between runs",
    "repl.py:ReplSession._cmd_rewind": "/rewind, between runs",
    "repl.py:ReplSession._cmd_permissions": "/permissions, between runs",
    "input_broker.py:TurnReader.run": "lines typed during a turn",
    "mcp_adapter.py:SseMcpClient._rpc": "a server reply, not a person",
    "mcp_serve.py:serve": "a client request, not a person",
    "trace/checklist.py:run_checklist": "a file read",
}

READERS = {
    "_read",
    "read_answer",
    "read_line",
    "_read_line",
    "_read_own_question",
    "getpass",
    "input",
    "terminal_ask",
    "ask_operator",
    "_terminal_yes",
    "_confirm",
    "ask",
    "raw_ask",
    "_ask",
    "_answer",
}


def _name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _functions() -> dict[str, ast.AST]:
    """Each top-level function and method in src/ract, by file and name."""
    found: dict[str, ast.AST] = {}
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found[f"{rel}:{node.name}"] = node
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        found[f"{rel}:{node.name}.{item.name}"] = item
    return found


def _reads(node: ast.AST) -> bool:
    return any(
        isinstance(call, ast.Call) and _name(call.func) in READERS
        for call in ast.walk(node)
    )


def _announced_kinds(node: ast.AST) -> set[str]:
    kinds = set()
    for call in ast.walk(node):
        if (
            isinstance(call, ast.Call)
            and _name(call.func) in {"requested", "operator_ask"}
            and call.args
            and isinstance(call.args[0], ast.Constant)
        ):
            kinds.add(str(call.args[0].value))
    return kinds


def test_every_listed_site_announces_its_kind() -> None:
    functions = _functions()
    for site, kinds in SITES.items():
        assert site in functions, f"{site} is gone; update the list"
        assert _announced_kinds(functions[site]) == kinds, site


def test_every_announced_kind_is_a_known_kind() -> None:
    for site, node in _functions().items():
        for kind in _announced_kinds(node):
            assert kind in approval_notice.KINDS, f"{site}: {kind}"
    assert set().union(*SITES.values()) == set(approval_notice.KINDS)


def test_every_question_in_the_source_is_listed() -> None:
    """A new place that reads a person's answer must be listed above."""
    listed = set(SITES) | set(ANNOUNCED_BY_CALLER) | set(NOT_IN_A_RUN)
    reading = {site for site, node in _functions().items() if _reads(node)}
    unlisted = sorted(reading - listed)
    assert unlisted == [], f"not listed: {unlisted}"
    stale = sorted(set(ANNOUNCED_BY_CALLER) | set(NOT_IN_A_RUN))
    gone = [site for site in stale if site not in _functions()]
    assert gone == [], f"listed but gone: {gone}"
