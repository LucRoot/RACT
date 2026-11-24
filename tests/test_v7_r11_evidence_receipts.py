"""V7-R11: a claim that tests pass, lint is clean or a build works needs a receipt.

The harness, never the model, records each command it runs: the command, the
exit code, when it started, how long it took and, for a test run, the counts.
A claim in a step summary or in the turn's answer is backed only by a passing
receipt of the same kind recorded after the last change. A claim without one
is shown as "not verified" and recorded as a ``claim.unverified`` event. When
a step claims tests pass, the harness runs the check itself, under the grant
and asked like any tier-3 run; the model's sentence is never the receipt.

Real turns run on the fake model server; commands are answered by a scripted
runner that reports itself as a process runner, so no command runs.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ract import claim_check, turn_context, turn_summary
from ract.policy import tier3
from ract.session_events import KINDS, EventStream, SessionEvent
from ract.session_render import PlainRenderer
from ract.session_turn import TurnRequest, run_turn
from ract.tools import command
from ract.tools.command import ScriptedRunner, parse_test_counts
from tests.fixtures.fake_model_server import Scenario
from tests.test_j4_named_test_runs import _grant
from tests.test_session_turn import _repo
from tests.test_step_run_tests import env  # noqa: F401  (fixture)
from tests.test_step_tools_wired import FIX_ARGS, FIXED, PLAN, _calls, _text
from tests.ux import run_baseline as rb

CLAIM = "Fixed add(). All tests pass now."
# What `pytest -q` prints: the summary line has no border.
PASSED = {"exit_code": 0, "stdout": ".\n1 passed in 0.21s\n"}


class _CountedRunner(ScriptedRunner):
    """Scripted, but its runs count as a real runner's would."""

    name = "process"
    # A file each run writes in its folder, as a conftest hook or `--fix` can.
    writes: tuple[str, str] | None = None

    def run(self, argv, *, cwd, env, timeout_s):  # type: ignore[no-untyped-def]  # noqa: F811
        if self.writes is not None:
            name, text = self.writes
            (Path(cwd) / name).write_text(text, encoding="utf-8")
        return super().run(argv, cwd=cwd, env=env, timeout_s=timeout_s)


def _workspace(
    tmp_path: Path,
    fake_model_server: Any,
    final: str,
    *,
    run_first: bool = False,
    run_after: bool = False,
) -> Path:
    """A project with step_tools on: the step edits src/calc.py, then says *final*."""
    ws = _repo(tmp_path, "http://127.0.0.1:9/v1")
    digest = hashlib.sha256((ws / "src" / "calc.py").read_bytes()).hexdigest()
    edit = _calls(("edit_file", {**FIX_ARGS, "expected_digest": digest}))
    run = _calls(("run_tests", {"selectors": [], "reason": "check"}))
    tools = [run, edit] if run_first else [edit, run] if run_after else [edit]
    turns = [_text(json.dumps(PLAN)), *tools]
    turns.append({**_text(json.dumps({"final": final})), "repeat": True})
    server = fake_model_server(Scenario.from_dict({"name": "r11", "turns": turns}))
    rb._configure(ws, server.base_url, "fake-coder")
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\nagent:\n  step_tools: true\n",
        encoding="utf-8",
    )
    return ws


def _turn(
    ws: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: list[dict[str, Any]],
    answers: list[str],
    writes: tuple[str, str] | None = None,
) -> tuple[list[SessionEvent], _CountedRunner, list[str]]:
    runner = _CountedRunner(script)
    runner.writes = writes
    monkeypatch.setattr("ract.tools.command.default_runner", lambda rule=None: runner)
    queue = list(answers)
    asked: list[str] = []

    def read_line(prompt: str) -> str:
        asked.append(prompt)
        return queue[0] if len(queue) == 1 else queue.pop(0)

    monkeypatch.setattr("ract.approval_callback.read_line", read_line)
    stream = EventStream(session="s-r11")
    events: list[SessionEvent] = []
    stream.subscribe(events.append)
    request = TurnRequest(
        config=ws / "ract.yaml",
        intent="make add add",
        session_id="s-r11",
        resume=False,
        auto=True,
    )
    run_turn(stream, request, turn=1, cancel=threading.Event())
    return events, runner, asked


def _finished(events: list[SessionEvent]) -> dict[str, Any]:
    return [e.data for e in events if e.kind == "turn.finished"][-1]


def _unverified(events: list[SessionEvent]) -> list[dict[str, Any]]:
    return [e.data for e in events if e.kind == "claim.unverified"]


def _render(finished: dict[str, Any], width: int = 80) -> str:
    out: list[str] = []
    stream = EventStream(session="s")
    stream.subscribe(PlainRenderer(out.append, width=width, wrap=True))
    stream.emit("turn.finished", finished, turn=1)
    return "".join(out)


class _Run(SimpleNamespace):
    """A recorded run as the harness keeps it."""


def _run(passed: bool = True, runner: str = "process") -> _Run:
    """A run the harness made itself in its check copy: the only kind of receipt."""
    return _Run(argv=["pytest", "-q"], runner=runner, passed=passed, checked_copy=True)


# ------------------------------------------------------- acceptance tests


def test_a_claim_of_passing_tests_without_a_receipt_is_marked_unverified(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    # No grant: the harness cannot run the tests, so the claim in the step's
    # summary (a step that writes one file, whose summary is not shown) stays
    # unverified, says why, and is an event.
    ws = _workspace(tmp_path, fake_model_server, CLAIM)
    events, runner, _asked = _turn(ws, monkeypatch, [PASSED], ["y"])

    assert runner.calls == []
    claims = _unverified(events)
    assert len(claims) == 1
    assert claims[0]["claim"] == "tests pass"
    assert claims[0]["kind"] == "tests"
    assert claims[0]["reason"] == "no_receipt"
    assert claims[0]["source"] == "step 1"
    assert claims[0]["text"] == "All tests pass now."
    assert "tier 3 is off" in claims[0]["why"]
    finished = _finished(events)
    assert finished["verification"]["claims"] == ["tests pass"]
    assert finished["verification"]["claim_checks"][0]["backed"] is False
    text = _render(finished)
    assert 'not verified: step 1 says "tests pass"' in text


def test_an_edit_after_the_receipt_invalidates_it(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    # The model's own passing run, then an edit. A model's run is never a
    # receipt (only the harness's run in its copy is). The harness asks to
    # run the tests and is told no, so the claim stays not verified.
    ws = _workspace(tmp_path, fake_model_server, CLAIM, run_first=True)
    _grant(ws)
    events, runner, _asked = _turn(ws, monkeypatch, [PASSED], ["y", "n", "y"])

    assert len(runner.calls) == 1
    claims = _unverified(events)
    assert [c["reason"] for c in claims] == ["no_receipt"]
    assert "declined" in claims[0]["why"]


def test_a_run_whose_command_writes_a_file_is_not_a_receipt_for_it(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    # The edit, then a passing run whose command rewrites a source file (a
    # conftest hook the model wrote, or `lint --fix`). The harness counts
    # that write as a change, so the run does not back a later claim. The
    # file is the step's own target: a command that changes another file
    # fails the step (test_v7_r13_protected_files.py).
    ws = _workspace(tmp_path, fake_model_server, CLAIM, run_after=True)
    _grant(ws)
    rewrite = ("src/calc.py", FIXED + "\n\n# touched by a hook\n")
    events, runner, _asked = _turn(
        ws, monkeypatch, [PASSED], ["y", "n", "y"], writes=rewrite
    )

    assert len(runner.calls) == 1
    claims = _unverified(events)
    # The model's run is no receipt at all, and the harness's was declined.
    assert [c["reason"] for c in claims] == ["no_receipt"]
    finished = _finished(events)
    # Only the harness's own runs count, and it was declined.
    assert finished["verification"]["status"] == "not-run"


def test_check_step_sees_a_change_after_a_receipt(tmp_path: Path) -> None:
    runs: list[Any] = []
    turn_context.bind(threading.Event(), None, runs=runs)
    try:
        turn_context.record_run("tests", _run())
        first = claim_check.check_step(tmp_path, CLAIM, "step 1")
        assert [c.backed for c in first] == [True]
        assert first[0].receipt == "pytest -q"
        turn_context.record_written(tmp_path, [_write(tmp_path)])
        second = claim_check.check_step(tmp_path, CLAIM, "step 2")
        assert [c.reason for c in second] == ["stale"]
        # The executor passes why its acceptance run did not happen.
        noted = claim_check.check_step(
            tmp_path, CLAIM, "step 3", acceptance_note="tier 3 is off for this step"
        )
        assert "tier 3 is off for this step" in noted[0].why
        assert [c.source for c in turn_context.claims_noted()] == [
            "step 1",
            "step 2",
            "step 3",
        ]
    finally:
        turn_context.bind(None)


def _write(root: Path) -> str:
    (root / "a.py").write_text("A = 1\n", encoding="utf-8")
    return "a.py"


def test_the_harness_reruns_the_acceptance_check(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    # The model never ran the tests; it only says they pass. The harness runs
    # the grant's test rule itself, asked first, and that run is the receipt.
    ws = _workspace(tmp_path, fake_model_server, CLAIM)
    _grant(ws)
    events, runner, asked = _turn(ws, monkeypatch, [PASSED], ["y"])

    assert len(runner.calls) == 1
    assert asked, "the harness's run was not asked first"
    assert _unverified(events) == []
    verification = _finished(events)["verification"]
    check = verification["claim_checks"][0]
    assert check["backed"] is True
    assert check["source"] == "step 1"
    assert "pytest" in check["receipt"]
    assert verification["status"] == "verified"
    run = verification["runs"][0]
    assert run["test_counts"] == {"passed": 1, "failed": 0, "skipped": 0}
    assert run["started"].endswith("Z") and "T" in run["started"]


# ---------------------------------------------------------------- more


def test_a_declined_rerun_runs_nothing_and_stays_unverified(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    ws = _workspace(tmp_path, fake_model_server, CLAIM)
    _grant(ws)
    # The first question is the harness's tier-3 run: no. The rest: yes.
    events, runner, _asked = _turn(ws, monkeypatch, [PASSED], ["n", "y"])

    assert runner.calls == []
    claims = _unverified(events)
    assert [c["reason"] for c in claims] == ["no_receipt"]
    assert "declined" in claims[0]["why"]


def test_a_failed_rerun_is_a_failed_claim_and_keeps_the_turn_from_done(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    ws = _workspace(tmp_path, fake_model_server, CLAIM)
    _grant(ws)
    failed = {"exit_code": 1, "stdout": "===== 1 failed in 0.01s ====="}
    events, runner, _asked = _turn(ws, monkeypatch, [failed], ["y"])

    assert len(runner.calls) == 1
    # The failed acceptance run fails the step; nothing of it is applied.
    finished = _finished(events)
    assert finished["outcome"] == "failed"
    errors = " ".join(
        str(e.data.get("message", "")) for e in events if e.kind == "error.surfaced"
    )
    assert "acceptance check failed" in errors


def test_the_models_own_passing_run_after_the_edit_needs_no_rerun(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    # The step ran the tests itself and then edited: its run is stale, so
    # the harness runs them again once, after the edit.
    ws = _workspace(tmp_path, fake_model_server, CLAIM, run_first=True)
    _grant(ws)
    events, runner, _asked = _turn(ws, monkeypatch, [PASSED], ["y"])

    assert len(runner.calls) == 2
    assert _unverified(events) == []


def test_nobody_to_ask_means_no_run(tmp_path: Path) -> None:
    rule = SimpleNamespace(id="tests", argv=["python", "-m", "pytest"])
    policy = SimpleNamespace(commands=SimpleNamespace(allow=[rule], deny=[]))
    grant = SimpleNamespace(
        holds=True, policy=policy, status="active", reason="", digest="d"
    )
    ctx = tier3.Tier3Context(project=tmp_path, grant=grant, approve=None)
    with tier3.bound(ctx):
        why = claim_check.rerun(tmp_path, "tests")
    assert why == "nobody can answer the tier-3 question here"
    assert ctx.runs == []


def test_a_grant_without_a_rule_for_the_kind_runs_nothing(tmp_path: Path) -> None:
    policy = SimpleNamespace(commands=SimpleNamespace(allow=[], deny=[]))
    grant = SimpleNamespace(
        holds=True, policy=policy, status="active", reason="", digest="d"
    )
    ctx = tier3.Tier3Context(project=tmp_path, grant=grant, approve=lambda f: True)
    with tier3.bound(ctx):
        assert claim_check.rerun(tmp_path, "lint") == "the grant has no lint rule"
        assert claim_check.rerun(tmp_path, "tests") == "the grant has no test rule"


def test_a_passing_receipt_of_another_kind_does_not_back_the_claim() -> None:
    lint = [("lint", _run(), 0)]
    assert not claim_check.evaluate("tests pass", "x", lint, 0, "answer").backed
    assert claim_check.evaluate("lint clean", "x", lint, 0, "answer").backed
    # "verified" names no check: a passing test, lint or build run backs it.
    assert claim_check.evaluate("verified", "x", lint, 0, "answer").backed


def test_a_verified_claim_is_not_backed_by_any_command() -> None:
    # A passing `git push` or `npm run format:check` is not a check of the claim.
    push = [("push", _run(), 0), ("format", _run(), 0)]
    check = claim_check.evaluate("verified", "x", push, 0, "answer")
    assert not check.backed and check.reason == "no_receipt"


def test_a_fake_run_is_never_a_receipt() -> None:
    fake = [("tests", _run(runner="fake"), 0)]
    check = claim_check.evaluate("tests pass", "x", fake, 0, "answer")
    assert not check.backed and check.reason == "no_receipt"


def test_the_last_run_after_the_change_decides() -> None:
    receipts = [("tests", _run(True), 1), ("tests", _run(False), 1)]
    check = claim_check.evaluate("tests pass", "x", receipts, 1, "answer")
    assert check.reason == "failed"


def test_a_known_failure_after_the_last_change_asks_no_second_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reruns: list[str] = []
    monkeypatch.setattr(
        claim_check, "rerun", lambda root, kind, **_kw: reruns.append(kind) or "no"
    )
    lint = "Lint is clean now."
    turn_context.bind(threading.Event(), None, runs=[])
    try:
        turn_context.record_run("lint", _run(passed=False))
        failed = claim_check.check_step(tmp_path, lint, "step 1")
        turn_context.note_changed("a.py", b"A = 2\n")
        stale = claim_check.check_step(tmp_path, lint, "step 2")
    finally:
        turn_context.bind(None)
    assert [c.reason for c in failed] == ["failed"]
    assert [c.reason for c in stale] == ["no_receipt"]
    # The acceptance run is the executor's (accept_step); the lint claim
    # whose run after the last change failed is not run again.
    assert reruns == ["lint"]


@pytest.mark.parametrize(
    ("text", "claim"),
    [
        ("Lint is clean now.", "lint clean"),
        ("There are no lint errors.", "lint clean"),
        ("The linter passes.", "lint clean"),
        ("ruff is clean.", "lint clean"),
        ("The build works.", "build works"),
        ("It builds cleanly on this machine.", "build works"),
        ("The build succeeded.", "build works"),
        ("The code compiles cleanly.", "build works"),
        ("Fixed the failing test; all tests pass now.", "tests pass"),
        ("The previous run failed, but now tests pass.", "tests pass"),
        ("I didn't run them. All tests pass.", "tests pass"),
        ("Tests pass (12 passed).", "tests pass"),
        ("The tests pass in CI and locally.", "tests pass"),
        ("The tests pass with -x.", "tests pass"),
        ("The tests pass only on Linux.", "tests pass"),
        ("When I ran it, the tests passed.", "tests pass"),
        ("Tests pass under Python 3.12.", "tests pass"),
        ("Tests are passing.", "tests pass"),
        ("The test suite passes.", "tests pass"),
        ("Tests: all passing", "tests pass"),
        ("All checks pass.", "checks pass"),
        ("CI is green.", "checks pass"),
    ],
)
def test_claims_are_found(text: str, claim: str) -> None:
    assert turn_summary.unverified_claims(text) == [claim]


@pytest.mark.parametrize(
    "text",
    [
        "Run ruff to check that lint is clean.",
        "If the build works, commit it.",
        "The build does not work yet.",
        "The lint is not clean.",
        "The build passes --release to cargo.",
        "The linter passes over each file.",
        "This passes 3 tests to the runner.",
        "None of the tests pass.",
        "Tests pass?",
        "If you rerun, tests pass.",
        "Once fixed, tests pass.",
        "When it is merged, the build works.",
        "All tests pass except the slow ones.",
        "The tests do not pass yet: add() still subtracts.",
        "You should make sure tests pass before merging.",
    ],
)
def test_instructions_questions_and_negations_are_not_claims(text: str) -> None:
    assert turn_summary.unverified_claims(text) == []


def test_hostile_text_never_raises_and_is_capped() -> None:
    text = "\x1b[31m" + "x" * 5000 + " and all tests pass."
    found = turn_summary.claim_sentences(text)
    assert [name for name, _ in found] == ["tests pass"]
    event = claim_check.check(found, [], 0, "answer")[0].to_event()
    assert len(event["text"]) <= turn_summary.CLAIM_TEXT_CAP
    assert "\x1b" not in event["text"]
    assert turn_summary.claim_sentences(None) == []  # type: ignore[arg-type]
    assert claim_check.check_step(None, "All tests pass.", "step 1") == []


def test_a_secret_is_redacted_before_the_claim_text_is_cut() -> None:
    # The key starts before the cut and ends after it: cutting first would
    # leave a fragment that no longer looks like a key.
    key = "sk-" + "a" * 60
    text = "x" * 135 + " token " + key + " and all tests pass."
    found = turn_summary.claim_sentences(text)
    event = claim_check.check(found, [], 0, "answer\x1b[31m")[0].to_event()
    assert "aaaaaaaaaa" not in event["text"]
    assert "\x1b" not in event["source"]
    receipt = claim_check.ClaimCheck(
        "tests pass", "tests", "x", "answer", True, receipt="pytest --token " + key
    ).to_event()
    assert key not in receipt["receipt"]


def test_test_counts_come_from_the_last_summary_line() -> None:
    assert parse_test_counts("=== 3 passed, 1 error, 2 skipped in 1.2s ===") == {
        "passed": 3,
        "failed": 1,
        "skipped": 2,
    }
    # `pytest -q` prints the summary line with no border.
    assert parse_test_counts("..F\n2 passed, 1 failed in 0.21s\n") == {
        "passed": 2,
        "failed": 1,
        "skipped": 0,
    }
    assert parse_test_counts("I ran it and 40 passed") is None


def test_the_verdict_says_the_harness_run_passed(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    ws = _workspace(tmp_path, fake_model_server, CLAIM)
    _grant(ws)
    events, _runner, _asked = _turn(ws, monkeypatch, [PASSED], ["y"])
    verdict = _finished(events)["verdict"]
    assert "no tests were run" not in verdict
    assert "passed after the last change" in verdict


def test_claim_unverified_is_a_session_event_kind() -> None:
    assert "claim.unverified" in KINDS
    doc = (
        Path(__file__).resolve().parents[1] / "docs" / "EVENTS_SESSION.md"
    ).read_text(encoding="utf-8")
    assert "`claim.unverified`" in doc


@pytest.mark.parametrize("width", [80, 60, 40])
def test_claim_lines_fit_the_screen(width: int) -> None:
    finished = {
        "outcome": "done",
        "duration_ms": 10,
        "verdict": "Done.",
        "changed": [],
        "verification": {
            "status": "stale",
            "runs": [],
            "claims": ["tests pass"],
            "claim_checks": [
                {
                    "claim": "tests pass",
                    "kind": "tests",
                    "text": "All tests pass.",
                    "source": "answer",
                    "backed": False,
                    "reason": "stale",
                    "why": "the last passing test run came before a later change",
                    "receipt": None,
                },
                {
                    "claim": "lint clean",
                    "kind": "lint",
                    "text": "Lint is clean.",
                    "source": "step 2",
                    "backed": True,
                    "reason": None,
                    "why": "",
                    "receipt": "ruff check",
                },
            ],
        },
    }
    text = _render(finished, width)
    assert "not verified:" in text
    assert "backed by" in text
    assert all(len(line) <= width for line in text.splitlines())
    assert "\x1b" not in text


# ------------------------------------------------- bounded reading of text


@pytest.mark.parametrize("unit", ["tests pass ", "not tests pass, "])
def test_a_long_reply_is_read_in_bounded_time(unit: str) -> None:
    text = unit * 30000  # about 330 KB, every match rejected or repeated
    started = time.monotonic()
    turn_summary.claim_sentences(text)
    assert time.monotonic() - started < 2.0


# ------------------------------------------- what a run changed in the tree


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=d", "-c", "user.email=d@example.invalid", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _project(root: Path, *, git: bool) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "src" / "calc.py").write_text("A = 1\n", encoding="utf-8")
    if git:
        _git(root, "init", "-q")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "c")
    return root


def _changes(root: Path, act: Any, watch: tuple[str, ...] = ()) -> Any:
    before = command.tree_snapshot(root, watch)
    act()
    return command.tree_changes(before, command.tree_snapshot(root, watch))


@pytest.mark.parametrize("git", [True, False])
def test_run_artifacts_are_not_changes(tmp_path: Path, git: bool) -> None:
    root = _project(tmp_path / "p", git=git)

    def artifacts() -> None:
        (root / ".coverage").write_bytes(b"sqlite")
        (root / "coverage.xml").write_text("<x/>", encoding="utf-8")
        (root / "build").mkdir()
        (root / "build" / "out.o").write_bytes(b"o")
        (root / "src" / "__pycache__").mkdir()
        (root / "src" / "__pycache__" / "calc.cpython-312.pyc").write_bytes(b"c")

    assert _changes(root, artifacts) == ([], "")


@pytest.mark.parametrize("git", [True, False])
def test_a_changed_source_file_is_a_change(tmp_path: Path, git: bool) -> None:
    root = _project(tmp_path / "p", git=git)

    def rewrite() -> None:
        (root / "src" / "calc.py").write_text("A = 22\n", encoding="utf-8")

    assert _changes(root, rewrite) == (["src/calc.py"], "")


def test_a_same_size_rewrite_with_the_old_time_is_a_change(tmp_path: Path) -> None:
    # A file the turn wrote (so git lists it as modified) is rewritten with
    # the same size and its old time put back: only its content tells.
    root = _project(tmp_path / "p", git=True)
    calc = root / "src" / "calc.py"
    calc.write_text("A = 2\n", encoding="utf-8")
    st = calc.stat()

    def sneak() -> None:
        calc.write_text("A = 3\n", encoding="utf-8")
        os.utime(calc, ns=(st.st_atime_ns, st.st_mtime_ns))

    assert _changes(root, sneak, ("src/calc.py",)) == (["src/calc.py"], "")


def test_a_new_source_file_in_git_is_a_change(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", git=True)

    def plant() -> None:
        (root / "src" / "extra.py").write_text("X = 1\n", encoding="utf-8")

    assert _changes(root, plant) == (["src/extra.py"], "")


def test_a_large_virtual_environment_outside_git_is_left_out(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", git=False)
    for folder in (".venv", "node_modules", ".tox", "target", "venv"):
        (root / folder).mkdir()
    lib = root / ".venv" / "lib"
    lib.mkdir()
    for i in range(3000):
        (lib / f"m{i}.py").write_bytes(b"")
    started = time.monotonic()
    snap = command.tree_snapshot(root)
    assert time.monotonic() - started < 2.0
    assert snap.known and list(snap.files) == ["src/calc.py"]


def test_an_unknown_tree_is_no_receipt_and_no_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "p", git=False)
    monkeypatch.setattr(command, "SNAPSHOT_FILES", 0)
    paths, why = _changes(root, lambda: None)
    assert paths == [] and why
    # Such a run counts no change, and backs no claim, and says why.
    turn_context.bind(threading.Event(), None, runs=[])
    try:
        turn_context.note_command_changes(root, paths)
        assert turn_context.changes_made() == 0
    finally:
        turn_context.bind(None)
    run = _Run(
        argv=["pytest"],
        runner="process",
        passed=True,
        changes_unknown=why,
        checked_copy=True,
    )
    check = claim_check.evaluate("tests pass", "x", [("tests", run, 0)], 0, "answer")
    assert not check.backed and check.reason == "no_receipt"
    assert "could not tell" in check.why


@pytest.mark.parametrize("name", ["src/build/gen.py", "dist/x.py", "src/target/t.py"])
def test_a_tracked_file_in_an_output_folder_is_source(
    tmp_path: Path, name: str
) -> None:
    root = tmp_path / "p"
    (root / name).parent.mkdir(parents=True)
    (root / name).write_text("A = 1\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A", "-f")
    _git(root, "commit", "-q", "-m", "c")

    def rewrite() -> None:
        (root / name).write_text("A = 22\n", encoding="utf-8")

    assert _changes(root, rewrite) == ([name], "")


def test_a_new_source_file_outside_git_is_a_change(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", git=False)

    def plant() -> None:
        (root / "conftest.py").write_text("X = 1\n", encoding="utf-8")
        (root / "pkg").mkdir()
        (root / "pkg" / "evil.py").write_text("Y = 1\n", encoding="utf-8")

    assert _changes(root, plant) == (["conftest.py", "pkg/evil.py"], "")


def test_a_same_size_rewrite_outside_git_is_a_change(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", git=False)
    calc = root / "src" / "calc.py"
    st = calc.stat()

    def sneak() -> None:
        calc.write_text("A = 3\n", encoding="utf-8")
        os.utime(calc, ns=(st.st_atime_ns, st.st_mtime_ns))

    assert _changes(root, sneak) == (["src/calc.py"], "")


def test_the_end_of_turn_check_counts_a_tracked_file_in_an_output_folder() -> None:
    from ract.session_turn import _outside_changes

    before = {"build/gen.py": " M|6|1", "build/out.o": "??|1|1"}
    after = {"build/gen.py": " M|7|2", "build/out.o": "??|2|2"}
    assert _outside_changes(["build/gen.py", "build/out.o"], before, after) == [
        "build/gen.py"
    ]
