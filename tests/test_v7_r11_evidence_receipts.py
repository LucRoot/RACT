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
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ract import claim_check, turn_context, turn_summary
from ract.policy import tier3
from ract.session_events import KINDS, EventStream, SessionEvent
from ract.session_render import PlainRenderer
from ract.session_turn import TurnRequest, run_turn
from ract.tools.command import ScriptedRunner, parse_test_counts
from tests.fixtures.fake_model_server import Scenario
from tests.test_j4_named_test_runs import _grant
from tests.test_session_turn import _repo
from tests.test_step_run_tests import env  # noqa: F401  (fixture)
from tests.test_step_tools_wired import FIX_ARGS, PLAN, _calls, _text
from tests.ux import run_baseline as rb

CLAIM = "Fixed add(). All tests pass now."
PASSED = {"exit_code": 0, "stdout": "===== 1 passed in 0.01s ====="}


class _CountedRunner(ScriptedRunner):
    """Scripted, but its runs count as a real runner's would."""

    name = "process"


def _workspace(
    tmp_path: Path, fake_model_server: Any, final: str, *, run_first: bool = False
) -> Path:
    """A project with step_tools on: the step edits src/calc.py, then says *final*."""
    ws = _repo(tmp_path, "http://127.0.0.1:9/v1")
    digest = hashlib.sha256((ws / "src" / "calc.py").read_bytes()).hexdigest()
    edit = _calls(("edit_file", {**FIX_ARGS, "expected_digest": digest}))
    run = _calls(("run_tests", {"selectors": [], "reason": "check"}))
    tools = [run, edit] if run_first else [edit]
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
) -> tuple[list[SessionEvent], _CountedRunner, list[str]]:
    runner = _CountedRunner(script)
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
    return _Run(argv=["pytest", "-q"], runner=runner, passed=passed)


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


def test_an_edit_after_the_receipt_invalidates_it(tmp_path: Path) -> None:
    runs: list[Any] = []
    turn_context.bind(threading.Event(), None, runs=runs)
    try:
        turn_context.record_run("tests", _run())
        first = claim_check.check_step(tmp_path, CLAIM, "step 1")
        assert [c.backed for c in first] == [True]
        assert first[0].receipt == "pytest -q"

        turn_context.note_changed("src/calc.py", b"def add(a, b):\n    return 0\n")
        second = claim_check.check_step(tmp_path, CLAIM, "step 2")
        assert [c.backed for c in second] == [False]
        assert second[0].reason == "stale"
        assert "before a later change" in second[0].why
        # No tier-3 context in this step, so the harness could not run it.
        assert "tier 3 is off for this step" in second[0].why
        assert [c.source for c in turn_context.claims_noted()] == ["step 1", "step 2"]
    finally:
        turn_context.bind(None)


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
    assert [c["reason"] for c in _unverified(events)] == ["failed"]
    finished = _finished(events)
    assert finished["outcome"] == "failed"
    assert finished["verification"]["runs"][0]["test_counts"]["failed"] == 1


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
    # "verified" names no check: any passing run after the last change backs it.
    assert claim_check.evaluate("verified", "x", lint, 0, "answer").backed


def test_a_fake_run_is_never_a_receipt() -> None:
    fake = [("tests", _run(runner="fake"), 0)]
    check = claim_check.evaluate("tests pass", "x", fake, 0, "answer")
    assert not check.backed and check.reason == "no_receipt"


def test_the_last_run_after_the_change_decides() -> None:
    receipts = [("tests", _run(True), 1), ("tests", _run(False), 1)]
    check = claim_check.evaluate("tests pass", "x", receipts, 1, "answer")
    assert check.reason == "failed"


@pytest.mark.parametrize(
    ("text", "claim"),
    [
        ("Lint is clean now.", "lint clean"),
        ("There are no lint errors.", "lint clean"),
        ("The linter passes.", "lint clean"),
        ("The build works.", "build works"),
        ("It builds cleanly on this machine.", "build works"),
        ("The build succeeded.", "build works"),
    ],
)
def test_lint_and_build_claims_are_found(text: str, claim: str) -> None:
    assert turn_summary.unverified_claims(text) == [claim]


@pytest.mark.parametrize(
    "text",
    [
        "Run ruff to check that lint is clean.",
        "If the build works, commit it.",
        "The build does not work yet.",
        "The lint is not clean.",
    ],
)
def test_instructions_and_negations_are_not_lint_or_build_claims(text: str) -> None:
    assert turn_summary.unverified_claims(text) == []


def test_hostile_text_never_raises_and_is_capped() -> None:
    text = "All tests pass " + "\x1b[31m" + "x" * 5000 + "."
    found = turn_summary.claim_sentences(text)
    assert found and len(found[0][1]) <= turn_summary.CLAIM_TEXT_CAP
    event = claim_check.check(found, [], 0, "answer")[0].to_event()
    assert "\x1b" not in event["text"]
    assert turn_summary.claim_sentences(None) == []  # type: ignore[arg-type]
    assert claim_check.check_step(None, "All tests pass.", "step 1") == []


def test_test_counts_come_from_the_runners_summary_line_only() -> None:
    assert parse_test_counts("=== 3 passed, 1 error, 2 skipped in 1.2s ===") == {
        "passed": 3,
        "failed": 1,
        "skipped": 2,
    }
    assert parse_test_counts("I ran it and 40 passed") is None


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
