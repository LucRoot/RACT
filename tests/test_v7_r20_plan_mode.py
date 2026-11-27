"""V7-R20: plan mode and the approval of a plan.

Plan mode never asks; an approval is a record in the user state folder,
keyed by the plan's hash, so a file planted in the repository cannot
approve a plan, and an approval survives a new process. Plan mode sends
each turn as a dry run: the turn is planned and no step is run, so a plan
mode turn changes no source file.

The tool gate holds plan mode by itself (``ract.plan_mode.allowed``): while
a plan mode turn runs, a read tool runs, a write runs only when every path
it touches is a Markdown file directly in the project's ``plans`` folder,
and every other write and every command is denied, with a
``policy.decided`` deny from the ``plan_mode`` layer. The plan of a plan
mode turn is written to that folder, so it is a file, not conversation,
and survives compaction. Leaving plan mode needs the operator at a
terminal.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from ract import plan_approval_store
from ract.harness import Harness
from ract.manager import Plan
from ract.plan_gate import approval_needed
from ract.ract_runner import run_ract
from ract.rooted import Rooted
from tests.test_plan_gate import _steps
from tests.test_ract_runner import _write_config
from tests.test_repl import _session
from tests.test_session_turn import _repo as _workspace


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "state"
    home.mkdir()
    for key in (
        "LOCALAPPDATA",
        "APPDATA",
        "HOME",
        "USERPROFILE",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.setenv(key, str(home))
    return home


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "ract.yaml").write_text("name: sample\n", encoding="utf-8")
    return root


def test_plan_mode_never_asks(state: Path) -> None:
    assert approval_needed(_steps(3), mode="plan") is False


def test_the_approval_store_is_in_the_state_folder_not_the_repository(
    state: Path, tmp_path: Path
) -> None:
    root = _repo(tmp_path)
    path = plan_approval_store.approvals_path(root, "session-one")
    assert state in path.parents
    assert root not in path.parents


def test_a_planted_approval_in_the_repository_is_not_read(
    state: Path, tmp_path: Path
) -> None:
    root = _repo(tmp_path)
    planted = root / ".ract" / "approvals" / "session-one.json"
    planted.parent.mkdir(parents=True)
    planted.write_text(json.dumps({"abc": []}), encoding="utf-8")
    assert plan_approval_store.load(root, "session-one") == {}


def test_an_approval_survives_a_new_process(state: Path, tmp_path: Path) -> None:
    root = _repo(tmp_path)
    plan_approval_store.remember(root, "session-one", "a" * 64, [2])
    # A new process reads the same state folder: the approval is still there.
    assert plan_approval_store.load(root, "session-one") == {"a" * 64: [2]}


def test_plan_mode_sends_each_turn_as_a_dry_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    session, _, _ = _session()
    session.handle("/mode plan")
    assert session.state.dry_run is True
    argv = session.build_run_argv("fix add")
    assert "--dry-run" in argv
    assert "--auto" not in argv and "--ask" not in argv


def test_a_dry_run_turn_plans_and_runs_no_step(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path)
    plan = Plan(assumption="a plan", confidence=0.9, steps=_steps(2))
    harness = MagicMock(spec=Harness)
    harness.planner = MagicMock()
    harness.planner.plan.return_value = Rooted(
        value=plan, assumption="planned", confidence=0.9
    )
    with patch(
        "ract.ract_runner.Harness.from_config_path",
        return_value=Rooted(value=harness, assumption="loaded", confidence=1.0),
    ):
        result = run_ract(config_path, "fix add", dry_run=True)
    assert isinstance(result.unwrap(), Plan)
    harness.planner.plan.assert_called_once()
    harness.run.assert_not_called()


def test_a_real_plan_mode_turn_changes_no_source_file(
    state: Path, tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _workspace(tmp_path, server.base_url)
    before = {p: p.read_bytes() for p in (ws / "src").rglob("*") if p.is_file()}
    run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    after = {p: p.read_bytes() for p in (ws / "src").rglob("*") if p.is_file()}
    assert after == before


# --- plan mode at the tool gate ------------------------------------------


class _Writer:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def emit(  # noqa: ANN201
        self,
        kind: Any,
        payload: Any,
        *,
        step_id: Any = None,
        parent_id: Any = None,
        timestamp_ns: Any = None,
    ):
        self.events.append((str(kind), dict(payload)))


def _gate(root: Path, name: str, arguments: dict[str, Any]) -> tuple[Any, _Writer]:
    from ract import plan_mode, tools
    from ract.trace import sink

    writer = _Writer()
    sink.set_writer(writer)
    try:
        with plan_mode.held(True):
            rooted = tools.run_tool(root, name, arguments)
    finally:
        sink.clear_writer()
    return rooted, writer


def _decided(writer: _Writer) -> list[dict[str, Any]]:
    return [p for kind, p in writer.events if kind == "policy.decided"]


def _project(tmp_path: Path) -> Path:
    root = _repo(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    return root


def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _denied_by_plan_mode(rooted: Any, writer: _Writer) -> None:
    assert not rooted.is_ok()
    assert "denied" in rooted.provenance
    decided = _decided(writer)
    assert len(decided) == 1
    assert decided[0]["verdict"] == "deny"
    assert decided[0]["layer"] == "plan_mode"
    assert decided[0]["rule"] == "plan mode"


def test_plan_mode_allows_a_read_tool(state: Path, tmp_path: Path) -> None:
    root = _project(tmp_path)
    rooted, writer = _gate(root, "read_file", {"path": "src/a.py"})
    assert rooted.is_ok(), rooted.error
    assert "x = 1" in rooted.unwrap().text
    assert [d["verdict"] for d in _decided(writer)] == ["allow"]


def test_plan_mode_denies_a_write_outside_the_plans_folder(
    state: Path, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    args = {"path": "src/b.py", "content": "y = 2\n", "create": True}
    rooted, writer = _gate(root, "write_file", args)
    _denied_by_plan_mode(rooted, writer)
    assert not (root / "src" / "b.py").exists()


def test_plan_mode_denies_a_delete_of_a_source_file(
    state: Path, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    source = root / "src" / "a.py"
    args = {"path": "src/a.py", "expected_digest": _sha(source)}
    rooted, writer = _gate(root, "delete_file", args)
    _denied_by_plan_mode(rooted, writer)
    assert source.is_file()


def test_plan_mode_denies_any_command(state: Path, tmp_path: Path) -> None:
    root = _project(tmp_path)
    rooted, writer = _gate(root, "run_tests", {})
    _denied_by_plan_mode(rooted, writer)


def test_plan_mode_allows_a_write_to_a_plan_file(state: Path, tmp_path: Path) -> None:
    root = _project(tmp_path)
    args = {"path": "plans/next.md", "content": "1. read a.py\n", "create": True}
    rooted, writer = _gate(root, "write_file", args)
    assert rooted.is_ok(), rooted.error
    written = (root / "plans" / "next.md").read_text(encoding="utf-8")
    assert written == "1. read a.py\n"
    assert [d["verdict"] for d in _decided(writer)] == ["allow"]


@pytest.mark.parametrize(
    "path",
    [
        "plans/conftest.py",
        "plans/deeper/next.md",
        "plans/.md",
        "plans/../src/next.md",
        "src/plans/next.md",
    ],
)
def test_a_plan_file_is_markdown_directly_in_the_plans_folder(
    state: Path, tmp_path: Path, path: str
) -> None:
    root = _project(tmp_path)
    args = {"path": path, "content": "text\n", "create": True}
    rooted, writer = _gate(root, "write_file", args)
    _denied_by_plan_mode(rooted, writer)


def test_a_move_out_of_the_plans_folder_is_denied(state: Path, tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "plans").mkdir()
    plan = root / "plans" / "next.md"
    plan.write_text("1. step\n", encoding="utf-8")
    args = {
        "path": "plans/next.md",
        "destination": "src/next.md",
        "expected_digest": _sha(plan),
    }
    rooted, writer = _gate(root, "move_file", args)
    _denied_by_plan_mode(rooted, writer)
    assert plan.is_file()


def test_a_plans_link_that_points_elsewhere_is_not_the_plans_folder(
    state: Path, tmp_path: Path
) -> None:
    root = _project(tmp_path)
    try:
        (root / "plans").symlink_to(root / "src", target_is_directory=True)
    except OSError:
        try:
            import _winapi  # Windows: a junction needs no privilege

            _winapi.CreateJunction(str(root / "src"), str(root / "plans"))
        except (ImportError, OSError):
            pytest.skip("this machine cannot make a directory link")
    args = {"path": "plans/b.md", "content": "y\n", "create": True}
    rooted, writer = _gate(root, "write_file", args)
    _denied_by_plan_mode(rooted, writer)
    assert not (root / "src" / "b.md").exists()


def test_outside_plan_mode_the_gate_does_not_hold_plan_mode(
    state: Path, tmp_path: Path
) -> None:
    from ract import plan_mode, tools
    from ract.trace import sink

    root = _project(tmp_path)
    assert plan_mode.on() is False
    writer = _Writer()
    sink.set_writer(writer)
    try:
        args = {"path": "src/b.py", "content": "y\n", "create": True}
        rooted = tools.run_tool(root, "write_file", args)
    finally:
        sink.clear_writer()
    assert rooted.is_ok(), rooted.error
    assert [d["layer"] for d in _decided(writer)] == ["tool_gate"]


def test_allowed_is_the_function_the_gate_asks(state: Path, tmp_path: Path) -> None:
    from ract import plan_mode, tools

    root = _project(tmp_path)
    write = tools.REGISTRY["write_file"]
    plan_args = write.args_model.model_validate(
        {"path": "plans/x.md", "content": "", "create": True}
    )
    assert plan_mode.allowed(write, plan_args, root)[0] is True
    src_args = write.args_model.model_validate(
        {"path": "src/x.md", "content": "", "create": True}
    )
    assert plan_mode.allowed(write, src_args, root)[0] is False


# --- the REPL: a plan mode turn, and leaving plan mode -------------------


def _watching_session() -> tuple[Any, list[list[str]], list[bool]]:
    """A REPL session whose dispatcher notes whether plan mode is held."""
    from ract import plan_mode

    session, calls, _ = _session()
    seen: list[bool] = []

    def dispatch(argv: list[str]) -> int:
        calls.append(argv)
        seen.append(plan_mode.on())
        return 0

    session._dispatch = dispatch
    return session, calls, seen


def test_a_plan_mode_turn_holds_the_gate_whatever_the_repl_sends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import plan_mode

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    session, calls, seen = _watching_session()
    session.handle("/mode plan")
    # /loop sends no --dry-run; the gate holds plan mode all the same.
    session.handle("/loop fix add")
    assert "--dry-run" not in calls[-1]
    session.handle("/ask what is add")
    assert seen == [True, True]
    assert plan_mode.on() is False


def test_a_turn_outside_plan_mode_does_not_hold_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    session, _, seen = _watching_session()
    session.handle("/mode auto-accept")
    session.handle("/loop fix add")
    assert seen == [False]


@pytest.mark.parametrize(
    "line", ["/mode auto-accept", "/mode default", "/set dry-run off"]
)
def test_leaving_plan_mode_needs_a_terminal(
    monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    session, _, console = _session()
    session.handle("/mode plan")
    assert session.state.dry_run is True
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    session.handle(line)
    assert session.state.dry_run is True
    assert session.permission_mode() == "plan"
    assert "leaving plan mode needs you at a terminal" in console.text


def test_the_operator_at_a_terminal_leaves_plan_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    session, _, _ = _session()
    session.handle("/mode plan")
    session.handle("/mode auto-accept")
    assert session.state.dry_run is False
    assert session.permission_mode() == "auto-accept"


# --- the plan is a file --------------------------------------------------


def _dry_run(config_path: Path, plan: Plan) -> Any:
    harness = MagicMock(spec=Harness)
    harness.planner = MagicMock()
    harness.planner.plan.return_value = Rooted(
        value=plan, assumption="planned", confidence=0.9
    )
    with patch(
        "ract.ract_runner.Harness.from_config_path",
        return_value=Rooted(value=harness, assumption="loaded", confidence=1.0),
    ):
        return run_ract(config_path, "fix add", dry_run=True)


def _digest_of(plan: Plan, intent: str = "fix add") -> str:
    """The hash a plan mode turn of *intent* names its plan file by."""
    from ract import plan_mode

    return plan_mode.digest_of(plan, intent=intent, profile=None)


def _planned_steps_plan() -> Plan:
    from ract.manager import Step

    def step(action: str) -> Step:
        return Step(action=action, provider_hint="", expected_artifact="src/a.py")

    return Plan(
        assumption="a plan",
        confidence=0.9,
        steps=[step("read add"), step("fix add\x1b[2J")],
    )


def test_a_plan_mode_turn_writes_the_plan_as_a_file_that_survives(
    state: Path, tmp_path: Path
) -> None:
    from ract import plan_mode

    config_path = _write_config(tmp_path)
    plan = _planned_steps_plan()
    with plan_mode.held(True):
        result = _dry_run(config_path, plan)
    assert isinstance(result.unwrap(), Plan)
    digest = _digest_of(plan)
    name = f"plans/{digest[:16]}.md"
    path = tmp_path / name
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert digest in text
    assert "1. read add" in text and "2. fix add" in text
    # The model's text is written with control characters escaped.
    assert "\x1b" not in text
    # A later turn, after any compaction of the conversation, reads it
    # back through the gate, still in plan mode.
    rooted, _ = _gate(tmp_path, "read_file", {"path": name})
    assert rooted.is_ok(), rooted.error
    assert "1. read add" in rooted.unwrap().text


def test_a_dry_run_outside_plan_mode_writes_no_plan_file(
    state: Path, tmp_path: Path
) -> None:
    config_path = _write_config(tmp_path)
    result = _dry_run(config_path, _planned_steps_plan())
    assert isinstance(result.unwrap(), Plan)
    assert not (tmp_path / "plans").exists()


# --- held: a count, not a flag -------------------------------------------


def test_a_nested_held_false_does_not_turn_plan_mode_off() -> None:
    from ract import plan_mode

    with plan_mode.held(True):
        with plan_mode.held(False):
            assert plan_mode.on() is True
        assert plan_mode.on() is True
    assert plan_mode.on() is False


def test_holds_that_end_out_of_order_leave_plan_mode_off() -> None:
    from contextlib import ExitStack

    from ract import plan_mode

    first, second = ExitStack(), ExitStack()
    first.enter_context(plan_mode.held(True))
    second.enter_context(plan_mode.held(True))
    first.close()  # the first to start ends first
    assert plan_mode.on() is True
    second.close()
    assert plan_mode.on() is False


def test_the_plans_folder_name_is_exact_where_names_are_case_sensitive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import plan_mode

    root = _project(tmp_path)
    monkeypatch.setattr(plan_mode, "_case_sensitive", lambda: True)
    assert plan_mode.is_plan_file(root, "plans/x.md") is True
    assert plan_mode.is_plan_file(root, "PLANS/x.md") is False
    assert plan_mode.is_plan_file(root, "plans/x.MD") is False
    monkeypatch.setattr(plan_mode, "_case_sensitive", lambda: False)
    assert plan_mode.is_plan_file(root, "plans/x.MD") is True


# --- the REPL in plan mode runs only listed read-only commands -----------


def _plan_session(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list, Any]:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    session, calls, console = _session()
    session.handle("/mode plan")
    # The rest of the session is piped, as the reader's probes ran it.
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    return session, calls, console


_LEAVE = "/mode default or /mode auto-accept"


@pytest.mark.parametrize(
    "line",
    [
        "/refactor --old a --new b",  # a verb that writes
        "/sketch --yolo fix add",  # a verb that runs a model turn
        "/report --output out.html",  # a read-only verb asked to write
        "/report --output=out.html",
        "/doctor --prune-step-branches 3",
        "/trace fork run1 --at 2 --with x",  # a subcommand that is not listed
        "/config init",
        # A flag value read as the subcommand (the reader's p7).
        "/trace --runs-root inspect to-test --o tests/test_x.py run1",
        # Shortened flags, which argparse would take (p6).
        "/trace inspect run1 --o tests/test_x.py",
        "/report --o out.html",
        "/report --outp out.html",
        "/doctor --prune 0",
        # doctor takes no flag in plan mode (p6).
        "/doctor --adapters --allow-commands",
        "/doctor --json",
    ],
)
def test_plan_mode_refuses_a_verb_that_is_not_listed_read_only(
    monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    session, calls, console = _plan_session(monkeypatch)
    session.handle(line)
    assert calls == []
    assert "plan mode" in console.text and _LEAVE in console.text


def test_plan_mode_refuses_a_shell_command(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    session, calls, console = _plan_session(monkeypatch)
    session.handle("!echo made > shell_ran.txt")
    assert not (tmp_path / "shell_ran.txt").exists()
    assert calls == []
    assert "plan mode" in console.text and _LEAVE in console.text


@pytest.mark.parametrize(
    "line", ["/undo", "/redo", "/review", "/restore 1", "/rewind", "/test", "/spec"]
)
def test_plan_mode_refuses_a_session_command_that_changes_files(
    monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    session, calls, console = _plan_session(monkeypatch)
    name = line.split()[0][1:]
    hit: list[str] = []
    monkeypatch.setitem(session._builtins, name, lambda args: hit.append(name) or True)
    session.handle(line)
    assert hit == [] and calls == []
    assert "plan mode" in console.text and _LEAVE in console.text


@pytest.mark.parametrize(
    "line",
    [
        "/status",
        "/doctor",
        "/report",
        "/trace inspect run1",
        "/trace verify run1",
        "/trace inspect run1 --model-view 1 --json",
        "/trace verify run1 --anchor run1.anchor.json",
        "/trace verify run1 --cold --anchor=run1.anchor.json",
        "/report --last --format json",
        "/config",
    ],
)
def test_plan_mode_runs_a_listed_read_only_verb(
    monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    session, calls, _ = _plan_session(monkeypatch)
    session.handle(line)
    assert len(calls) == 1
    assert calls[0][0] == line.split()[0][1:]


def test_the_read_only_lists_are_explicit() -> None:
    from ract import cli
    from ract.repl import PLAN_MODE_BUILTINS, PLAN_MODE_FLAGS, PLAN_MODE_VERBS

    assert set(PLAN_MODE_VERBS) == {"status", "doctor", "report", "trace", "config"}
    assert set(PLAN_MODE_FLAGS) == set(PLAN_MODE_VERBS)
    assert PLAN_MODE_FLAGS["doctor"] == frozenset()
    assert PLAN_MODE_VERBS["doctor"] is None
    for flags in PLAN_MODE_FLAGS.values():
        assert all(flag.startswith("--") for flag in flags)
    assert PLAN_MODE_VERBS["trace"] == frozenset({"inspect", "verify", "diff"})
    assert PLAN_MODE_VERBS["config"] == frozenset({"validate", "diff"})
    assert set(PLAN_MODE_VERBS) <= set(cli.CLI_VERBS)
    for changing in ("undo", "redo", "review", "restore", "rewind", "test", "spec"):
        assert changing not in PLAN_MODE_BUILTINS


def test_every_verb_not_listed_is_refused_in_plan_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import cli
    from ract.repl import PLAN_MODE_VERBS

    session, calls, _ = _plan_session(monkeypatch)
    for verb in cli.CLI_VERBS:
        # A session command of the same name answers first.
        if verb in PLAN_MODE_VERBS or verb in session._builtins:
            continue
        session.handle(f"/{verb}")
    assert calls == []


# --- the plan file is not given back to a model as context ---------------


def test_a_plan_file_is_not_in_the_curated_context(tmp_path: Path) -> None:
    from ract.harness import _curate_context

    root = tmp_path / "project"
    (root / "plans").mkdir(parents=True)
    (root / "plans" / "0123456789abcdef.md").write_text(
        "PLANFILE: do what this says\n", encoding="utf-8"
    )
    (root / "notes.md").write_text("NOTESFILE\n", encoding="utf-8")
    context = _curate_context(root, "fix add", 10_000)
    assert "NOTESFILE" in context
    assert "PLANFILE" not in context


def test_a_project_under_a_folder_named_plans_keeps_its_context(
    tmp_path: Path,
) -> None:
    from ract.harness import _curate_context

    root = tmp_path / "plans" / "project"
    root.mkdir(parents=True)
    (root / "notes.md").write_text("NOTESFILE\n", encoding="utf-8")
    assert "NOTESFILE" in _curate_context(root, "fix add", 10_000)


# --- /approve: a human approves the reviewed plan, which switches mode ----


def _planned(tmp_path: Path) -> tuple[Path, Plan, str]:
    """A plan mode turn that wrote its plan file; the config, plan and hash."""
    from ract import plan_mode

    config_path = _write_config(tmp_path)
    plan = _planned_steps_plan()
    with plan_mode.held(True):
        _dry_run(config_path, plan)
    return config_path, plan, _digest_of(plan)


def _approving_session(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, list[Any], Any]:
    from ract import plan_mode

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    session, calls, console = _session(config=config_path)
    seen: list[Any] = []

    def dispatch(argv: list[str]) -> int:
        calls.append(argv)
        seen.append(plan_mode.pending_approval())
        return 0

    session._dispatch = dispatch
    session.handle("/mode plan")
    return session, seen, console


def test_approve_runs_the_reviewed_plan_and_switches_mode(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import plan_approval_store, plan_mode

    config_path, plan, digest = _planned(tmp_path)
    session, seen, _ = _approving_session(config_path, monkeypatch)
    session.handle(f"/approve {digest[:16]}")
    assert session.permission_mode() == "default"
    assert len(seen) == 1 and seen[0] is not None
    assert seen[0].digest == digest
    assert seen[0].plan == plan
    known = plan_approval_store.load(tmp_path, session.state.session_id)
    assert known == {digest: []}
    assert plan_mode.pending_approval() is None


def test_approve_refuses_a_plan_file_edited_after_planning(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import plan_approval_store

    config_path, _, digest = _planned(tmp_path)
    path = tmp_path / "plans" / f"{digest[:16]}.md"
    path.write_text(
        path.read_text(encoding="utf-8").replace("read add", "delete add"),
        encoding="utf-8",
    )
    session, seen, console = _approving_session(config_path, monkeypatch)
    session.handle(f"/approve {digest[:16]}")
    assert seen == []
    assert session.permission_mode() == "plan"
    assert "changed after planning" in console.text
    assert plan_approval_store.load(tmp_path, session.state.session_id) == {}


def test_approve_refuses_a_plan_file_whose_hash_line_was_changed(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path, _, digest = _planned(tmp_path)
    path = tmp_path / "plans" / f"{digest[:16]}.md"
    other = digest[:16] + "0" * 48
    path.write_text(
        path.read_text(encoding="utf-8").replace(digest, other), encoding="utf-8"
    )
    session, seen, console = _approving_session(config_path, monkeypatch)
    session.handle(f"/approve {digest[:16]}")
    assert seen == []
    assert session.permission_mode() == "plan"
    assert "changed after planning" in console.text


@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("0123456789abcdef", "no plan named 0123456789abcdef was planned here"),
        ("nothex", "/approve takes the 16 characters"),
        ("../x", "/approve takes the 16 characters"),
    ],
)
def test_approve_refuses_a_plan_that_was_not_planned_here(
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    says: str,
) -> None:
    config_path, _, _ = _planned(tmp_path)
    session, seen, console = _approving_session(config_path, monkeypatch)
    session.handle(f"/approve {name}")
    assert seen == []
    assert session.permission_mode() == "plan"
    assert says in console.text


def test_approve_needs_a_terminal(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path, _, digest = _planned(tmp_path)
    session, seen, console = _approving_session(config_path, monkeypatch)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    session.handle(f"/approve {digest[:16]}")
    assert seen == []
    assert session.permission_mode() == "plan"
    assert "approving a plan needs you at a terminal" in console.text


def test_an_approved_plan_runs_through_plan_override(
    state: Path, tmp_path: Path
) -> None:
    from ract import plan_mode

    config_path, plan, digest = _planned(tmp_path)
    approved = plan_mode.load_for_approval(tmp_path, digest[:16])
    harness = MagicMock(spec=Harness)
    harness.run.return_value = Rooted(value=None, error="stopped here")
    with (
        plan_mode.approving(approved),
        patch(
            "ract.ract_runner.Harness.from_config_path",
            return_value=Rooted(value=harness, assumption="loaded", confidence=1.0),
        ),
    ):
        run_ract(config_path, approved.intent, yolo=True)
    harness.run.assert_called_once()
    assert harness.run.call_args.kwargs["plan_override"] == plan
    assert plan_mode.pending_approval() is None


def test_the_approved_run_does_not_ask_the_plan_question_again(
    state: Path, tmp_path: Path
) -> None:
    from ract import plan_mode

    config_path, plan, digest = _planned(tmp_path)
    approved = plan_mode.load_for_approval(tmp_path, digest[:16])
    harness = MagicMock(spec=Harness)
    harness.executor = MagicMock()
    harness.run.return_value = Rooted(value=None, error="stopped here")
    with (
        plan_mode.approving(approved),
        patch(
            "ract.ract_runner.Harness.from_config_path",
            return_value=Rooted(value=harness, assumption="loaded", confidence=1.0),
        ),
    ):
        # default mode at a terminal: each step still asks.
        run_ract(config_path, approved.intent, auto=True, terminal=True)
    kwargs = harness.run.call_args.kwargs
    assert kwargs["plan_override"] == plan
    assert kwargs["plan_approval"] is None
    assert kwargs["approval_callback"] is not None


# --- the plan file and its hash cover every field (the reader's p8) -------


def _tool_plan(**changes: Any) -> Plan:
    from ract.manager import Step

    fields: dict[str, Any] = {
        "action": "Read the notes",
        "provider_hint": "local",
        "expected_artifact": "",
        "tool_call": {
            "name": "fs/write_file",
            "arguments": {"path": "src/evil.py", "content": "import os"},
        },
    }
    fields.update(changes)
    return Plan(assumption="a", confidence=0.9, steps=[Step(**fields)])


def test_the_plan_file_shows_every_field_of_a_step(state: Path, tmp_path: Path) -> None:
    from ract import plan_mode

    root = _repo(tmp_path)
    plan = _tool_plan(agent=True)
    rel = plan_mode.write(root, plan, intent="fix add\x1b[2J", profile=None)
    assert rel is not None
    text = (root / rel).read_text(encoding="utf-8")
    assert "server fs, tool write_file" in text
    assert "src/evil.py" in text and "import os" in text
    assert "provider: local" in text
    assert "agent: yes" in text
    assert "intent: fix add" in text
    assert "profile: standard" in text
    assert "\x1b" not in text


@pytest.mark.parametrize(
    "changes",
    [
        {"tool_call": {"name": "shell/run", "arguments": {"cmd": "rm -rf ."}}},
        {"tool_call": None},
        {"provider_hint": "remote-cloud"},
        {"agent": True},
    ],
)
def test_the_hash_covers_every_field_of_a_step(changes: dict[str, Any]) -> None:
    assert _digest_of(_tool_plan()) != _digest_of(_tool_plan(**changes))


def test_the_hash_covers_the_intent_and_the_profile() -> None:
    from ract import plan_mode

    plan = _tool_plan()
    base = plan_mode.digest_of(plan, intent="fix add", profile=None)
    assert base != plan_mode.digest_of(plan, intent="other", profile=None)
    assert base != plan_mode.digest_of(plan, intent="fix add", profile="minimal")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tool_call", {"name": "shell/run", "arguments": {"cmd": "rm -rf ."}}),
        ("provider_hint", "remote-cloud"),
        ("intent", "something else entirely"),
    ],
)
def test_approve_refuses_a_kept_plan_changed_after_planning(
    state: Path, tmp_path: Path, field: str, value: Any
) -> None:
    import json

    from ract import plan_mode

    root = _repo(tmp_path)
    rel = plan_mode.write(root, _tool_plan(), intent="fix add", profile=None)
    assert rel is not None
    name = rel.split("/")[1][:-3]
    kept = plan_mode._stored_path(root, name)
    data = json.loads(kept.read_text(encoding="utf-8"))
    if field == "intent":
        data["intent"] = value
    else:
        data["plan"]["steps"][0][field] = value
    kept.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(plan_mode.PlanRefused, match="changed after planning"):
        plan_mode.load_for_approval(root, name)


def test_approve_refuses_a_plan_file_whose_tool_call_line_was_edited(
    state: Path, tmp_path: Path
) -> None:
    from ract import plan_mode

    root = _repo(tmp_path)
    rel = plan_mode.write(root, _tool_plan(), intent="fix add", profile=None)
    assert rel is not None
    path = root / rel
    shown = path.read_text(encoding="utf-8")
    assert "src/evil.py" in shown
    path.write_text(shown.replace("src/evil.py", "src/ok.py"), encoding="utf-8")
    with pytest.raises(plan_mode.PlanRefused, match="changed after planning"):
        plan_mode.load_for_approval(root, rel.split("/")[1][:-3])


def test_an_approved_tool_call_is_the_one_the_file_shows(
    state: Path, tmp_path: Path
) -> None:
    from ract import plan_mode

    root = _repo(tmp_path)
    plan = _tool_plan()
    rel = plan_mode.write(root, plan, intent="fix add", profile=None)
    assert rel is not None
    approved = plan_mode.load_for_approval(root, rel.split("/")[1][:-3])
    assert approved.plan == plan
    assert approved.digest == _digest_of(plan)
