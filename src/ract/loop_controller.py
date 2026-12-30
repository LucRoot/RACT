from __future__ import annotations

import sys

"""RACT self-recursing build loop.

The LoopController runs a RACT intent repeatedly, verifying each iteration
against two invariants before allowing the next one:

1. Tests pass.
2. The quality score does not regress.
"""

import json
import logging
import re
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ract import external_content, redaction
from ract import run_token_budget as token_budget
from ract.core.loop import (
    LoopState,
    TerminationCause,
    WorkspaceSnapshot,
    build_loop_state,
    check_t1,
)
from ract.core.predicate import AcceptanceSuite
from ract.error_memory import ErrorMemory
from ract.executor import ExecutionReport
from ract.executor.steps import (
    CUT_ANSWER_WORDS,
    HINT_PLAN_HELD,
    HINT_STEP_NO_CHANGE,
    REPLY_REFUSED_HINTS,
    cut_answer_steps,
)
from ract.executor.worktree import ensure_clean_tracked_tree, ensure_git_repo
from ract.gravity_scorer import GravityScorer
from ract.handshake_registry import HandshakeRegistry
from ract.lint_format_repair import LintFormatRepair
from ract.loop_planner import LoopPlanner, Milestone
from ract.manager import PLAN_CUT_HINT, PLAN_UNUSABLE_HINTS, Plan
from ract.milestone_oracle import MilestoneContext, MilestoneOracle, mentions_tests
from ract.harness import LOOP_MILESTONE_BUDGET
from ract.module_family_tracker import (
    build_diversity_prompt,
    classify_milestone,
    detect_tunneling,
)
from ract.preflight_test_validator import PreflightIssue, validate_report_tests
from ract.progress_oracle import MILESTONE_KNOT, ProgressOracle
from ract.quality_scorecard import QualityScorecard
from ract.refactor_ledger import RefactorLedger
from ract.ract_runner import run_ract
from ract.rooted import Rooted
from ract.session_events import HEARTBEAT_SECONDS
from ract.test_failure_diagnoser import TestFailureDiagnoser
from ract.workspace_state import check_state_path
from ract.config_errors import load_yaml


@dataclass(frozen=True)
class LoopIteration:
    """Record of one loop pass."""

    index: int
    intent: str
    report: ExecutionReport | Plan | None
    test_returncode: int | None
    test_summary: str
    test_output: str
    quality_score: float
    reflection: str
    decision: str
    error: str | None = None
    assumptions: list[str] = field(default_factory=list)
    repair_attempt: bool = False
    metrics: dict[str, Any] = field(default_factory=dict)
    content_snapshot: dict[str, str] = field(default_factory=dict)
    # V7-R08: why the tests did not run (the strict sandbox setting), or "".
    tests_refused: str = ""
    # The hint the failed run carried (None when it ran), for the stop cause.
    hint: str | None = None
    # (passing tests before, passing tests now) when fewer tests pass than in
    # the iteration before; None otherwise. A stop for worse tests, nothing else.
    tests_fewer: tuple[int, int] | None = None
    # (lines added, lines kept, threshold) when this iteration ended the loop
    # on the refactor ledger; None otherwise.
    tax_breach: tuple[int, int, float] | None = None


@dataclass(frozen=True)
class LoopResult:
    """Final result of a loop run."""

    iterations: list[LoopIteration]
    final_decision: str
    summary: str
    handshake_milestones: list[str]
    # B-122 (D-122): why the loop stopped; ``outcome_for`` gives its word and
    # exit code. None only for a result built outside the controller.
    cause: TerminationCause | None = None
    # ADR-0049 D10 (B-175): at the iteration limit, the question the operator is asked: what ran,
    # the last decision and tests, and the files the last round changed. None before the limit.
    limit_question: str | None = None
    # The files the loop's own turns wrote (changed or created), from the undo
    # records of those turns, and how many turns that was. None when not known.
    applied: list[str] | None = None
    applied_turns: int = 0
    # False when a turn that is not the loop's is newer than some of its turns.
    applied_undo_in_order: bool = True


def _is_sidecar(name: str) -> bool:
    """RACT's own record file of a written file (``.calc.py.rootknot.json``)."""
    base = name.rpartition("/")[2]
    return base.startswith(".") and base.endswith(".rootknot.json")


def decode_child_output(data: bytes) -> str:
    """Text of a child process's output, whatever encoding it wrote.

    UTF-16 (with a byte order mark, or the zero bytes of UTF-16LE that a
    Windows console tool may write) is read as UTF-16; otherwise UTF-8, then
    this system's code page, with bytes that do not decode replaced. No NUL
    is left in the text.
    """
    import codecs
    import locale

    if not data:
        return ""
    text: str
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", errors="replace")
    elif len(data) >= 4 and data[1::2].count(0) > len(data) // 4:
        text = data.decode("utf-16-le", errors="replace")
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            encoding = locale.getpreferredencoding(False) or "utf-8"
            text = data.decode(encoding, errors="replace")
    return text.replace("\x00", "")


def _files_loops_left(project_dir: Path) -> dict[str, str]:
    """``path -> blob`` for the files a loop made and nobody changed since.

    From the undo record outside the project (see
    ``undo_backup.files_loops_left_unchanged``).
    """
    from ract import undo_backup
    from ract.executor.worktree import _blob_of_working_file

    try:
        names = undo_backup.files_loops_left_unchanged(project_dir)
    except (OSError, ValueError) as exc:
        print(f"[loop] undo record not read: {exc}", flush=True)
        return {}
    found: dict[str, str] = {}
    for name in names:
        blob = _blob_of_working_file(Path(project_dir), name)
        if blob:
            found[name] = blob
    return found


def _applied_by(project_dir: Path, own: list[str]) -> tuple[list[str], int, bool]:
    """``(files, turns, undo in order)`` for the loop's own turns *own*.

    Read from the undo record, never from text. Only the turns the loop
    opened count (their ids come from ``undo_backup.collect_turn_ids``), so
    a turn of another session is never listed. A turn already undone is left
    out, and so are RACT's record files, which are undone with their file.
    The last value is True when those turns are the newest ones ``ract undo``
    would take back, so running it once per turn undoes only the loop's work.
    """
    from ract import undo_backup

    try:
        rows = undo_backup.checkpoints(project_dir)
    except OSError as exc:
        print(f"[loop] undo record not read: {exc}", flush=True)
        return [], 0, False
    mine = [r for r in reversed(rows) if r["turn"] in own and not r["done"]]
    newest = [r for r in rows if r["kind"] in ("turn", "redo") and not r["done"]]
    in_order = {r["turn"] for r in newest[: len(mine)]} == {r["turn"] for r in mine}
    files: list[str] = []
    for row in mine:
        for name in [*row["saved"], *row["created"]]:
            if name not in files and not _is_sidecar(name):
                files.append(name)
    return files, len(mine), in_order


PLANNING_FAILED_PREFIX = "Planning failed:"

_PASSED_COUNT = re.compile(r"(\d+) passed")
_FAILED_COUNT = re.compile(r"(\d+) (?:failed|errors?)\b")


# pytest's exit code when it collected no tests: not a failure, the project
# has no tests yet. Exit 1 is a test that failed; 2, 3 and 4 are errors.
PYTEST_NO_TESTS_COLLECTED = 5


def runs_pytest(test_command: list[str]) -> bool:
    """True when the loop's test command runs pytest (``-m pytest`` or a path)."""
    return any(
        Path(arg.replace("\\", "/")).name.lower().removesuffix(".exe")
        in {"pytest", "py.test"}
        for arg in test_command
    )


def no_tests_yet(returncode: int | None, test_command: list[str]) -> bool:
    """True when pytest ran and collected no tests (exit 5).

    The exit code decides, never the words. A runner that is not pytest keeps
    its own meaning for 5, so it is a failure there as before.
    """
    return returncode == PYTEST_NO_TESTS_COLLECTED and runs_pytest(test_command)


def _passed_count(summary: str) -> int | None:
    """How many tests passed, from a test run's last line, or None.

    "2 passed in 0.1s" is 2; "1 failed in 0.1s" is 0; a line that counts
    nothing ("no tests ran", a runner that was not found) is None.
    """
    found = _PASSED_COUNT.search(summary)
    if found is not None:
        return int(found.group(1))
    if _FAILED_COUNT.search(summary) is not None:
        return 0
    return None


# What a failed step's own error says; true for that step only. The executor
# writes these exact words, so they are matched exactly.
_NOTHING_APPLIED_EXACT = (
    "Nothing was applied to your files.",
    "Nothing was applied.",
)
# Whole sentences, longest first; the summary keeps each without its final
# full stop, so that form is listed too.
_NOTHING_APPLIED = (
    "Nothing was applied to your files, and no step was run.",
    "Nothing was applied to your files, and no step was run",
    *_NOTHING_APPLIED_EXACT,
    "Nothing was applied to your files",
    "Nothing was applied",
)
_FAILED_STEP = re.compile(r"\s*Step (\S+?)(?:'s| fails| ended| left| ran|:| would)")


def _without_nothing_applied(text: str, applied: list[str] | None) -> str:
    """*text* without the step's "Nothing was applied" sentence when the loop
    did apply files (an earlier step or iteration); unchanged otherwise."""
    if not applied:
        return text
    for sentence in _NOTHING_APPLIED:
        text = text.replace(" " + sentence, "").replace(sentence, "")
    # A failed plan changed nothing in its own iteration; earlier ones did.
    text = text.replace(".;", ";").strip()
    if text.endswith("; nothing was changed"):
        text = text[: -len("nothing was changed")] + "this iteration changed nothing"
    return text


# The test summary when the loop's test command could not start at all.
TEST_RUN_NOT_STARTED = "the test run could not start:"

# RACT's own sentence when a step's change could not be applied to a path
# (executor/substrate_adapter.py), and where it saved that change.
_LEFT_PATHS = re.compile(r"Step (\d+) left these paths as they are: ")
_PENDING_PATCH = re.compile(r"The step's changes for them are in (\S+?\.patch)\.")
_UNTRACKED_WORDS = "the file is yours and untracked"


# The provider's own words for a reply that did not come in its timeout
# (openai_provider.describe_error); the number is RACT's, never the model's.
_WAITED = re.compile(r"Request failed: \S+ did not answer within (\d+(?:\.\d+)?) s")


def _waited(error: str | None) -> re.Match[str] | None:
    """The provider's no-reply sentence in RACT's own part of *error*.

    Text after "It began:" is the model's reply, quoted; it is not read.
    """
    return _WAITED.search((error or "").split("It began:")[0])


def _failed_run_stop(error: str) -> tuple[str, str, str]:
    """``(reason, detail, next step)`` for a run that failed before its end."""
    left = _LEFT_PATHS.match(error)
    if left is None:
        return "the run failed", error, "fix what the detail names, then run again"
    # Paths are names a model may have chosen, so RACT's own sentences are
    # read from the end: the last "Already applied" and the last patch line.
    head = error.rpartition(" Already applied to your files in this run: ")[0] or error
    found = list(_PENDING_PATCH.finditer(head))
    patch = found[-1].group(1) if found else ""
    body = head[left.end() :]
    paths = (body.rpartition(". The step's changes")[0] or body).rstrip(".")
    reason = f"step {left.group(1)}'s change was not applied"
    if _UNTRACKED_WORDS in error:
        # Git does not track the file, so RACT will not overwrite it; once
        # the files are added to git, a later run may change them.
        step = "git add the files RACT made (listed above), then run again"
        if patch:
            step += f"; the change is in {patch}"
    elif patch:
        step = f"review {patch} and apply it with git apply"
    else:
        step = "see the step's branch for its change, then run again"
    return reason, paths, step


def _unapplied_step(error: str, applied: list[str] | None) -> str | None:
    """ "step N did not apply its change" when files were applied and the
    iteration's error is a failed step's, else None."""
    if not applied or not any(s in error for s in _NOTHING_APPLIED_EXACT):
        return None
    found = _FAILED_STEP.match(error)
    which = f"step {found.group(1)}" if found else "a step"
    return f"{which} did not apply its change"


# Who refused a reply, by the hint the refusal carried (the others read as a
# plain "reply refused").
_REFUSED_BY = {
    "safety": "the safety guard",
    "duplication": "the duplication guard",
    "load-bearing": "the load-bearing guard",
    "empty_output": "the empty-reply check",
    "diff": "the patch check",
}


_PLAN_HELD_STEP = re.compile(r"Step (\S+) would change (.+?), a test, CI, ", re.S)


def _plan_held_words(error: str) -> str:
    """What the plan guard held, from its own message: "step N: it would
    change FILE", or "a step: it would change a protected file"."""
    found = _PLAN_HELD_STEP.match(error.strip())
    if found is None:
        return "a step: it would change a protected file"
    return f"step {found.group(1)}: it would change {found.group(2)}"


_NO_CHANGE_STEP = re.compile(
    r"Step (\S+) ended without changing "
    r"(.+?)(?: \(after |; the model said: |\. Nothing was applied)",
    re.S,
)


def _no_change_words(error: str) -> str:
    """What the step did not do, from its own message: "step N changed no
    file: the model did not write FILE", or "a step changed no file"."""
    found = _NO_CHANGE_STEP.match(error.strip())
    if found is None:
        return "a step changed no file"
    return f"step {found.group(1)} changed no file: the model did not write {found.group(2)}"


def _provider_name(config_path: Path) -> str:
    """The configured manager provider's name, or "the model provider"."""
    try:
        from ract.config_check import resolve_manager_provider

        data = load_yaml(Path(config_path).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            name, _error = resolve_manager_provider(data)
            if name:
                return name
    except Exception as exc:  # noqa: BLE001 - the stop lines must still print
        from ract.config_errors import yaml_problem

        print(f"[loop] the provider name was not read: {yaml_problem(exc)}", flush=True)
    return "the model provider"


def _run_limit_stop(error: str) -> tuple[str, str] | None:
    """``(reason, next step)`` when a run's own limit stopped it, else None.

    The words are the run's stop words (``run_token_budget.STOP_PREFIX`` and
    the wall-clock stop in ``ract_runner``), matched anywhere in the error
    because a planning error wraps them.
    """
    from ract.run_token_budget import STOP_PREFIX
    from ract.wall_clock import STOP_PREFIX as WALL_CLOCK_STOP_PREFIX

    if WALL_CLOCK_STOP_PREFIX in error:
        return (
            "the time limit for this run ran out",
            "raise limits.wall_clock_minutes in ract.yaml, or run again "
            "with a smaller goal",
        )
    if STOP_PREFIX in error:
        return (
            "the token budget for this run ran out",
            "raise token_budget in ract.yaml, or run again with a smaller goal",
        )
    return None


def _budget_stop(result: LoopResult, last: LoopIteration | None) -> tuple[str, str]:
    """``(reason, next step)`` for a budget stop, from the iteration's data.

    The sources are told apart by the structured hint (novelty guard), by the
    exit code the turn path gives the planning error (4: the token budget or
    the wall-clock limit, as ``_planning_code`` reads it), and by the limit
    question the controller sets only at the iteration limit. Anything else
    is stagnation.
    """
    if last is not None and last.hint == "novelty-budget":
        return (
            "the novelty budget ran out",
            "raise novelty_budget.budget in ract.yaml, or pass --allow-novelty-overrun",
        )
    if last is not None and LoopController._planning_code(last) == 4:
        limit = _run_limit_stop(last.error or "")
        if limit is not None:
            return limit
    if result.limit_question is not None:
        return (
            "the iteration limit was reached",
            "run again with a higher --max-iterations",
        )
    return (
        "no progress for several iterations",
        "make the goal smaller or clearer and run again",
    )


def _applied_lines(applied: list[str], turns: int, in_order: bool) -> list[str]:
    """What the loop already wrote, a few names, and how to take it back.

    ``ract undo`` reverses one turn, the latest not yet reversed, and each
    loop iteration (a repair included) is one turn, so it is run once per turn.
    """
    if not applied:
        return ["nothing was applied"]
    shown = ", ".join(applied[:3])
    if len(applied) > 3:
        shown += f" and {len(applied) - 3} more"
    if not in_order:
        undo = (
            "ract undo takes the newest turn first, "
            "and another turn is newer; run /undo list "
            "in a session before you run it"
        )
    elif turns <= 1:
        undo = "ract undo"
    else:
        undo = f"run ract undo {turns} times (one per turn)"
    return [f"applied: {shown}", f"to take them back: {undo}"]


def stop_lines(
    result: LoopResult,
    *,
    project_dir: Path,
    test_command: list[str],
    provider: str,
) -> list[str]:
    """Why the loop stopped, in plain words, and one next step.

    Each line is at most 40 columns; model-supplied text is escaped. The
    first line starts "stopped:" and the next step starts "next:".
    """
    import textwrap

    from ract.session_events import safe_text

    cause = result.cause
    if cause is None:
        return []
    last = result.iterations[-1] if result.iterations else None
    tests = "python " + " ".join(test_command)
    reason: str
    detail = ""
    step: str
    if cause is TerminationCause.COMPLETE:
        reason = "the goal is done"
        step = f"the work is in {project_dir}; review it with git diff"
    elif cause is TerminationCause.PLANNING_FAILED and (
        last is not None and last.hint == PLAN_CUT_HINT
    ):
        # RACT's own sentence (before any quoted model text) gives the count.
        spent = re.search(
            r"already produced (\d+) characters of reasoning",
            (last.error or "").split("It began:")[0],
        )
        reason = (
            "planning failed; the model hit its output limit while thinking "
            f"({spent.group(1)} characters of reasoning)"
            if spent
            else "planning failed; the model hit its output limit before "
            "the plan was whole"
        )
        step = (
            "try a model that thinks less or a smaller goal, or set a "
            "larger max_tokens on this provider where it allows one, "
            "then run again"
        )
    elif cause is TerminationCause.PLANNING_FAILED:
        reason = "planning failed; the model's plan could not be used"
        if last is not None and last.hint == "mcp":
            step = (
                "the plan used a tool that is not set up; set "
                "agent.step_tools in ract.yaml or configure tools, "
                "then run again"
            )
        else:
            step = "check that the model can produce a plan, then run again"
    elif cause is TerminationCause.REPLY_REFUSED and (
        last is not None and last.hint == HINT_PLAN_HELD
    ):
        held = _plan_held_words(last.error or "")
        reason = f"the plan guard held {held}, and nobody can approve that here"
        step = (
            "put new tests in a new test file, or run at a "
            "terminal so a person can approve the change"
        )
    elif cause is TerminationCause.REPLY_REFUSED and (
        last is not None and last.hint == HINT_STEP_NO_CHANGE
    ):
        reason = textwrap.shorten(
            _no_change_words(last.error or ""), width=110, placeholder="..."
        )
        step = (
            "ask again and name the file to change, or run the step alone with ract -p"
        )
    elif cause is TerminationCause.REPLY_REFUSED:
        by = _REFUSED_BY.get((last.hint if last else None) or "")
        reason = "a model reply was refused" + (f" by {by}" if by else "")
        error = (last.error if last else "") or ""
        detail = _without_nothing_applied(
            error.replace(" Nothing was written.", "").strip(), result.applied
        )
        step = "read what was refused, narrow the goal, and run again"
    elif cause is TerminationCause.BUDGET_EXHAUSTED:
        reason, step = _budget_stop(result, last)
    elif cause is TerminationCause.REGRESSED:
        limit = (
            _run_limit_stop(last.error or "")
            if last is not None and last.report is None
            else None
        )
        if limit is not None:
            reason, step = limit
        elif last is not None and last.tests_refused:
            reason = "the project's tests did not run"
            detail = last.tests_refused
            step = f"run the tests yourself: {tests}"
        elif last is not None and last.report is None and last.error:
            # The run itself failed: its error says why; the test line after a
            # failed run says nothing about the work.
            reason, detail, step = _failed_run_stop(last.error)
        elif (
            last is not None
            and last.test_returncode is None
            and last.test_summary.startswith(TEST_RUN_NOT_STARTED)
        ):
            reason = "the test run could not start"
            detail = last.test_summary[len(TEST_RUN_NOT_STARTED) :].strip()
            step = f"run {tests} in the project to see why it does not start"
        elif last is not None and last.tests_fewer is not None:
            before, now = last.tests_fewer
            if no_tests_yet(last.test_returncode, test_command):
                reason = "the tests got worse"
                detail = f"none collected now, {before} before"
                step = f"run {tests} in the project to see what is gone"
            else:
                reason = "the tests failed"
                detail = f"fewer tests pass: {now} now, {before} before"
                step = f"run {tests} in the project to see what failed"
        elif (
            last is not None
            and last.test_returncode not in (None, 0)
            and not no_tests_yet(last.test_returncode, test_command)
        ):
            reason = "the tests failed"
            detail = last.test_summary
            step = f"run {tests} in the project to see what failed"
        elif last is not None and last.tax_breach is not None:
            added, kept, threshold = last.tax_breach
            reason = (
                f"refactor tax: added {added} lines, kept {kept} "
                f"(more than {threshold:g} to 1)"
            )
            step = (
                "pass --allow-debt for a feature that only adds code, "
                "or refactor as you add"
            )
        else:
            reason = "the work got worse or failed"
            detail = last.test_summary if last is not None else ""
            step = f"run {tests} in the project to see what failed"
    elif cause is TerminationCause.PROVIDER_TIMEOUT:
        waited = _waited(last.error) if last is not None else None
        if waited:
            reason = f"{provider} did not answer within {waited.group(1)} s"
            step = (
                f"if {provider} is running, raise timeout in its block in "
                "ract.yaml (a model that thinks can need minutes), then run again"
            )
        else:
            reason = f"{provider} did not answer in time"
            step = f"check that {provider} is running and answers, then run again"
    elif cause is TerminationCause.PROVENANCE_FAILURE:
        reason = "a provenance check failed"
        step = "run ract doctor to see which check failed"
    elif cause is TerminationCause.ASSUMPTION_BURST:
        reason = "too many assumptions were broken"
        step = "state the goal in more detail and run again"
    elif cause is TerminationCause.HANDSHAKE_BLOCKED:
        reason = "a milestone waits for your approval"
        step = "run ract handshakes list, then approve or reject it"
    elif cause is TerminationCause.PROMPT_DIGEST_MISSING:
        reason = "the run has no recorded goal digest"
        step = "run ract intent recompile <run id>, or start a new loop"
    else:  # T8: the goal text no longer matches the suite
        reason = "the goal text does not match the one the loop began with"
        step = "run ract intent recompile <run id>, or start a new loop"
    parts = [f"stopped: {reason}"]
    if detail:
        parts.append(
            textwrap.shorten(f"detail: {detail}", width=110, placeholder="...")
        )
    if cause is not TerminationCause.COMPLETE and result.applied is not None:
        applied_parts = _applied_lines(
            result.applied, result.applied_turns, result.applied_undo_in_order
        )
        unapplied = _unapplied_step((last.error if last else "") or "", result.applied)
        if unapplied:
            applied_parts.insert(1, unapplied)
        parts += applied_parts
    parts.append(f"next: {step}")
    lines: list[str] = []
    for part in parts:
        lines += textwrap.wrap(
            safe_text(part),
            width=40,
            subsequent_indent="  ",
            break_on_hyphens=False,
        )
    return lines


class LoopController:
    """Run a RACT intent in a quality-anchored loop.

    The controller delegates each execution to ``run_ract`` and then runs a
    deterministic verification phase. It stops when:

    - ``max_iterations`` is reached,
    - the optional ``done_callback`` returns ``True``,
    - a regression is detected (tests fail or quality drops), or
    - no meaningful change occurs for ``stagnation_limit`` iterations.
    """

    def __init__(
        self,
        config_path: Path | str,
        *,
        max_iterations: int = 10,
        stagnation_limit: int = 3,
        quality_floor: float = 0.0,
        python_executable: str | None = None,
        test_command: str | list[str] | None = None,
        iteration_timeout: float = 900.0,
        planner: LoopPlanner | None = None,
        milestone_oracle: ProgressOracle | None = None,
        handshake_registry: HandshakeRegistry | None = None,
        repair_attempts: int = 0,
        refactor_threshold: float = 3.0,
        allow_debt: bool = False,
        lint_paths: list[str] | None = None,
        tunneling_limit: int = 3,
        strategic_clear_threshold: int = 3,
        allow_load_bearing_override: bool = False,
        allow_novelty_overrun: bool = False,
        acceptance_suite: AcceptanceSuite | None = None,
        run_dir: Path | str | None = None,
        require_git_workspace: bool = False,
        require_clean_tracked_tree: bool = False,
        companion: Any | None = None,
        effort_estimate: Any | None = None,
        iso_perturb: Any | None = None,
        strict_prompt_digest: bool = False,
        delete_orphaned_files_on_t8: bool = False,
        allow_iter1_delete_orphans: bool = False,
        composition_runner: Any | None = None,
        probe_scheduler: Any | None = None,
        probe_provider: Any | None = None,
        memory_indexes: Any | None = None,
        memory_root: Path | str | None = None,
    ) -> None:
        self.config_path = Path(config_path)
        # V7-11: keep request bodies in the body store (`--keep-prompts`).
        self.keep_prompts = False
        self.max_iterations = max(max_iterations, 1)
        self.stagnation_limit = max(stagnation_limit, 1)
        self.tunneling_limit = max(tunneling_limit, 1)
        self.strategic_clear_threshold = max(strategic_clear_threshold, 1)
        self.quality_floor = quality_floor
        # B-136 (Linux, B-046): the interpreter running RACT; a bare "python"
        # is not there on many Linux systems (python3 is).
        self.python_executable = python_executable or sys.executable
        if test_command is None:
            self.test_command: list[str] = ["-m", "pytest", "-q", "--tb=no"]
        elif isinstance(test_command, str):
            self.test_command = [test_command]
        else:
            self.test_command = list(test_command)
        self.iteration_timeout = max(iteration_timeout, 0.0)
        self.project_dir = self.config_path.parent
        self._own_turns: list[str] = []
        # Files this loop run's iterations added; later iterations may change
        # them though git does not track them (substrate_adapter).
        self._loop_added: dict[str, str] = {}
        self.planner = planner
        self.backlog: list[Milestone] | None = None
        self.milestone_oracle = milestone_oracle or MilestoneOracle()
        self.handshake_registry = handshake_registry
        self.handshake_milestones: list[str] = []
        self._budget_milestone: str | None = None
        self._completed_families: list[str] = []
        self._rollback_streak: int = 0
        self.repair_attempts_remaining = max(repair_attempts, 0)
        self._repair_intent: str | None = None
        self.refactor_threshold = refactor_threshold
        self.allow_debt = allow_debt
        self.allow_load_bearing_override = allow_load_bearing_override
        self.allow_novelty_overrun = allow_novelty_overrun
        self._tax_notes: list[str] = []
        # Notes a run leaves for the report (a plan run in its listed order).
        self._run_notes: list[str] = []
        # Where the plan came from: "own" (made by this run, a plan set by
        # code, or a resumed plan git does not track) or "tracked" (the
        # repository ships it, so it does not lift the refactor tax).
        self._plan_origin = "own"
        self._refactor_ledger = RefactorLedger(
            project_dir=self.project_dir,
            threshold=self.refactor_threshold,
        )
        if self.allow_debt:
            self._refactor_ledger.allow_debt("operator passed --allow-debt")
        self._gravity_scorer = GravityScorer(self.project_dir)
        self._previous_snapshot: dict[str, str] = {}
        self._baseline_snapshot: dict[str, str] = {}
        self._snapshot_initialized: bool = False
        # V7-R08: why the last test run was refused (strict sandbox), or "".
        self._tests_refused: str = ""
        # The goal the run was given, for the tests-wanted check.
        self._run_goal: str = ""
        self._failure_diagnoser = TestFailureDiagnoser(
            self.project_dir,
            python_executable=self.python_executable,
            test_command=self.test_command,
        )
        self._lint_repair = LintFormatRepair(
            self.project_dir,
            python_executable=self.python_executable,
            paths=lint_paths,
        )
        self._error_memory = ErrorMemory(self.project_dir)

        # ------------------------------------------------------------------
        # Substrate wiring (SUBSTRATE §2, lateral chain branch E)
        # ------------------------------------------------------------------
        # When an ``AcceptanceSuite`` is provided the loop routes through
        # ``build_loop_state`` (module_01), which persists the suite to
        # ``run_dir/suite.json`` before returning a ``LoopState``. T1 then
        # reads from ``state.suite`` rather than the milestone oracle path;
        # the milestone oracle survives here only as a scheduling heuristic
        # and, when a suite is present, is not consulted for termination.
        self.acceptance_suite: AcceptanceSuite | None = acceptance_suite
        self.run_dir: Path | None = Path(run_dir) if run_dir else None
        self._loop_state: LoopState | None = None
        # Loop-entry preconditions (lateral chain branch E). Off by default
        # so v0.3 CLI paths keep working; turned on by the substrate CLI
        # path and by tests that assert the git-workspace / clean-tree
        # invariants.
        if require_git_workspace:
            ensure_git_repo(self.project_dir)
        if require_clean_tracked_tree:
            ensure_clean_tracked_tree(self.project_dir)

        # ------------------------------------------------------------------
        # ALM module_04 wiring (G7 companion + G8 effort reconciliation).
        # ------------------------------------------------------------------
        # ``companion`` is a bundle carrying the companion adapter, config,
        # runner, and recent-history reader. When None the loop runs the
        # substrate path unchanged. When present, T1 fires G7 after the
        # predicate check succeeds; surviving findings queue a resume
        # intent and emit ``laziness.violated``.
        # ``effort_estimate`` is the pre-loop static-heuristic estimate
        # (``ract.antilazy.effort.EffortEstimate``); the loop measures
        # realized effort on T1 completion and refuses to terminate
        # COMPLETE while anomalies remain (G8).
        self.companion = companion
        self.effort_estimate = effort_estimate
        self._recent_provider_history: tuple[str, ...] = ()
        self._effort_suspicion_active: bool = False
        self._companion_findings_seen: int = 0
        # Cluster 2 finding 4: track prior iteration's plan so a mutation
        # between iterations surfaces as a plan.rewritten event.
        self._prev_iteration_plan: Any | None = None

        # ------------------------------------------------------------------
        # ALM module_06 wiring (isomorphic-perturbation gate).
        # ------------------------------------------------------------------
        # ``iso_perturb`` is an ``IsoPerturbBundle`` (typed at runtime by
        # ``ract.antilazy.iso_perturb``) carrying the primary solution
        # producer, optional companion, tunables, workspace symbols to
        # preserve on rename, and the report-write directory. When None
        # the substrate + module_04 paths run unchanged. When present,
        # the loop runs the gate on completion but only fires it when
        # ``detect_rule_like_intent(iteration.intent).is_rule_like`` is
        # True. Divergence blocks COMPLETE and queues a resume prompt.
        self.iso_perturb = iso_perturb

        # ------------------------------------------------------------------
        # v0.5.1 module_04 SP amendments
        # ------------------------------------------------------------------
        # Q4b: opt-in strict mode. When True and suite.prompt_digest is
        # None, T9 PROMPT_DIGEST_MISSING fires. Default preserves
        # v0.5.0 backward-compat; v0.6 flips the default to True.
        self.strict_prompt_digest = strict_prompt_digest
        # Q2: rollback behaviour for orphaned files. Default False
        # (list + emit event) matches OpenRouter reviewer's compromise; True
        # matches Google's stricter fix.
        self.delete_orphaned_files_on_t8 = delete_orphaned_files_on_t8
        # v0.5.1 wiring module_06 (Lens G G-08) closure: iter-1
        # delete-orphans confirmation gate. Default False refuses to
        # wipe files on a drift halt that fires before any iteration
        # has recorded a real workspace snapshot. Operators who WANT
        # aggressive iter-1 cleanup opt in explicitly.
        self.allow_iter1_delete_orphans = allow_iter1_delete_orphans

        # ------------------------------------------------------------------
        # v0.5.1 wiring module_08 (Lens E MEM-E-03 + MEM-E-04) closure
        # ------------------------------------------------------------------
        # Memory-discipline wire-in. All four fields are OPT-IN --
        # default None preserves prior LoopController behavior. When
        # supplied, the loop fires the probe scheduler once at run()
        # entry (self-adjustment record persisted to
        # ``.ract/probes/capability.json``), consults the record on
        # every budget request (see budget_registry.get_with_capability_clamp),
        # and hands the CompositionRunner + IndexBundle to the
        # `_run_composed_retrieval` method for use by downstream
        # verbs that need a composed query.
        #
        # - ``composition_runner``: an instance whose
        #   ``run_playbook(spec, request, repo_root, provider, indexes, ...)``
        #   matches ``ract.memory.composition_runner.run_playbook``.
        #   The loop treats a bare function as valid too.
        # - ``probe_scheduler``: a
        #   ``ract.memory.probes.scheduler.ProbeScheduler`` instance.
        # - ``probe_provider``: the provider passed to
        #   :meth:`ProbeScheduler.run_once`. Required for the
        #   scheduler to fire; if None the wire-in is a no-op even
        #   when ``probe_scheduler`` is set.
        # - ``memory_indexes``: an
        #   ``ract.memory.functions.IndexBundle`` passed to the
        #   composition runner. Optional; when None the runner is
        #   still available but any invocation must pass its own
        #   indexes.
        # - ``memory_root``: the repo root under which the capability
        #   record lives (`root/.ract/probes/capability.json`).
        #   Defaults to ``self.project_dir`` when a probe scheduler is
        #   attached and no explicit root is given, so budget clamps
        #   fire against the same probe artifact the scheduler wrote.
        self.composition_runner = composition_runner
        self.probe_scheduler = probe_scheduler
        self.probe_provider = probe_provider
        self.memory_indexes = memory_indexes
        if memory_root is not None:
            self.memory_root: Path | None = Path(memory_root)
        elif probe_scheduler is not None:
            self.memory_root = self.project_dir
        else:
            self.memory_root = None
        self._probes_ran_this_run: bool = False

    def _take_snapshot(self) -> dict[str, str]:
        """Return a snapshot of Python file contents relative to project_dir."""
        snapshot: dict[str, str] = {}
        if not self.project_dir.is_dir():
            return snapshot
        for path in self.project_dir.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            rel = str(path.relative_to(self.project_dir))
            try:
                snapshot[rel] = path.read_text(encoding="utf-8")
            except OSError:
                continue
        return snapshot

    def _update_refactor_ledger(self) -> None:
        """Compare current project state to the previous snapshot and record deltas."""
        current = self._take_snapshot()
        changes: dict[str, tuple[str | None, str | None]] = {}
        for path in set(self._previous_snapshot) | set(current):
            old = self._previous_snapshot.get(path)
            new = current.get(path)
            if old != new:
                changes[path] = (old, new)
        if changes:
            self._refactor_ledger.record_file_changes(changes)
            self._refactor_ledger.save()
        self._previous_snapshot = current

    def _ledger_breach_message(self) -> str | None:
        """Return a message if the refactor ledger blocks completion, else None."""
        if not self._refactor_ledger.is_breach():
            return None
        data = self._refactor_ledger.to_dict()
        return (
            f"Refactor tax breach: added {data['lines_added']} lines, "
            f"maintained {data['maintained_lines']} lines "
            f"(ratio {data['ratio']} > threshold {data['threshold']}). "
            "Pass --allow-debt to complete pure feature additions."
        )

    def _tax_numbers(self) -> tuple[int, int, float]:
        """``(lines added, lines kept, threshold)`` from the refactor ledger."""
        ledger = self._refactor_ledger
        return ledger.lines_added, ledger.maintained_lines, ledger.threshold

    def _tax_over(self) -> bool:
        """True when the ledger's numbers are over the threshold, whether or
        not the tax is allowed (the plan and ``--allow-debt`` allow it)."""
        added, kept, threshold = self._tax_numbers()
        if added == 0:
            return False
        return kept == 0 or added / kept > threshold

    def _allow_tax_for_plan(self) -> None:
        """A loop that runs the milestones of its own plan adds features on
        purpose: the refactor tax is allowed, as ``--allow-debt`` allows it,
        and a breach is only noted (``_tax_note``)."""
        if self._plan_origin == "tracked" or self._refactor_ledger.allow_debt_override:
            return
        self._refactor_ledger.allow_debt("the loop runs the milestones of its plan")

    def _plan_is_tracked(self) -> bool:
        """True when git tracks the plan file in the project, or cannot say.

        A repository can ship ``.ract/backlog.json``; a plan it ships is not
        one RACT made, so it never lifts the tax. Git failing counts as
        tracked (fail closed): only "not tracked" (exit 1) frees the plan.
        """
        import subprocess

        from ract.git_run import run_git

        assert self.planner is not None
        try:
            name = Path(self.planner.backlog_path).relative_to(self.project_dir)
            done = run_git(
                "ls-files",
                "--error-unmatch",
                "--",
                name.as_posix(),
                cwd=self.project_dir,
                timeout=30,
            )
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"[loop] git could not say if the plan is tracked: {exc}", flush=True)
            return True
        return done.returncode != 1

    def _plan_tax_words(self, origin: str) -> None:
        """Record where the plan came from and say what that means for the tax."""
        self._plan_origin = origin
        if origin == "tracked":
            self._say_lines(
                ["refactor tax kept: .ract/backlog.json is part of the repository"]
            )
        else:
            self._say_lines(["refactor tax allowed: the loop follows its own plan"])

    def _tax_note(self) -> str | None:
        """The note for an iteration over the tax that the plan allowed."""
        if (
            self.allow_debt
            or self.backlog is None
            or self._plan_origin == "tracked"
            or not self._tax_over()
        ):
            return None
        added, kept, threshold = self._tax_numbers()
        note = (
            f"refactor tax: added {added} lines, kept {kept} "
            f"(more than {threshold:g} to 1); allowed, "
            "the loop runs the milestones of its plan"
        )
        if note not in self._tax_notes:
            self._tax_notes.append(note)
        return note

    def _fewer_tests(
        self, summary: str, returncode: int | None, iterations: list[LoopIteration]
    ) -> tuple[int, int] | None:
        """``(before, now)`` when fewer tests pass than in the last iteration
        that counted its passing tests, else None."""
        now = _passed_count(summary) if returncode is not None else None
        if no_tests_yet(returncode, self.test_command):
            now = 0  # nothing collected: no test passes now
        if now is None:
            return None
        for earlier in reversed(iterations):
            before = _passed_count(earlier.test_summary)
            if before is not None and earlier.test_returncode is not None:
                return (before, now) if now < before else None
        return None

    def _detect_intent_oscillation(
        self,
        current_snapshot: dict[str, str],
        iterations: list[LoopIteration],
    ) -> bool:
        """Return True if the project has returned to its baseline state.

        A passing iteration that exactly matches the baseline after at least one
        earlier iteration diverged from it means the loop undid its own work.
        This is a stronger signal than stagnation: it is an A->B->A oscillation.
        """
        if not self._baseline_snapshot:
            return False
        if current_snapshot == self._baseline_snapshot:
            # Require evidence that the loop actually left baseline at some point.
            for it in iterations:
                if it.content_snapshot != self._baseline_snapshot:
                    return True
        return False

    def _check_prompt_drift(
        self, intent: str, iteration_index: int
    ) -> LoopIteration | None:
        """T8 PROMPT_DRIFT per-iteration hook (v0.5.1 module_04).

        Returns ``None`` when no drift is detected. Returns a synthetic
        :class:`LoopIteration` (with ``decision="regression"`` and a
        drift-diagnostic reflection) when the intent-text hash does
        not match the latest suite's ``prompt_digest``. On drift:

        1. Compute expected + actual digests.
        2. Emit a ``run.completed`` event with the T8 reason payload.
        3. Force the on-disk tree back to
           ``LoopState.last_known_good_workspace`` (or the baseline
           snapshot when no prior iteration has recorded one).
        4. Store the T8 termination cause on the LoopState so any
           downstream reporter surfacing terminations sees it.

        Backward-compat: when ``state.suite.prompt_digest is None``
        (pre-v0.5.1 suite), the check is SKIPPED with a WARN log; the
        loop continues.
        """
        state = self._loop_state
        if state is None:
            return None
        # Publish the current intent text so ``evaluate_termination``'s
        # T8 branch can be reached from property tests using the same
        # state without a controller hook.
        state.current_intent_text = intent

        suite_digest = getattr(state.suite, "prompt_digest", None)
        if suite_digest is None:
            # SP Q4b amendment: opt-in strict mode fires T9
            # PROMPT_DIGEST_MISSING; default preserves v0.5.0 behaviour
            # (skip with WARN).
            if getattr(state, "strict_prompt_digest", False):
                return self._build_missing_digest_iteration(
                    intent, iteration_index, state
                )
            self._log_prompt_drift_skip(state)
            return None

        # Locate the LATEST suite in the chain -- an operator-signed
        # recompile appends new entries, so the check compares against
        # the head, not the initial suite.
        latest_digest = self._latest_suite_prompt_digest(state)
        expected_digest = latest_digest if latest_digest is not None else suite_digest

        from ract.core.workspace_digest import compute_prompt_digest

        actual_digest = bytes(compute_prompt_digest(intent))
        if actual_digest == expected_digest:
            return None

        # DRIFT.
        expected_hex = expected_digest.hex()
        actual_hex = actual_digest.hex()

        # 1. Force rollback to last known-good workspace. Capture the
        # orphan-file list (SP Q2 amendment).
        orphans = self._rollback_to_last_known_good(state)

        # 2. Emit the run.completed event with T8 evidence + orphan
        # list. SP Q2 (external reviewer): the orphan-file surface
        # MUST land in a structured event so operators cannot miss it.
        run_id_str = self._resolve_run_id(state)
        try:
            from ract.trace.sink import emit as _emit_event

            _emit_event(
                "run.completed",
                {
                    "reason": "T8_PROMPT_DRIFT",
                    "expected_prompt_digest": expected_hex,
                    "actual_prompt_digest": actual_hex,
                    "iteration": iteration_index,
                    "run_id": run_id_str,
                    "orphaned_files": list(orphans),
                    "orphaned_files_deleted": bool(
                        self.delete_orphaned_files_on_t8 and orphans
                    ),
                },
            )
        except Exception:  # noqa: BLE001 -- trace failures never break halt
            pass

        # 3. Return a synthetic iteration record so LoopResult carries
        # the diagnostic. The reflection is the operator-visible
        # diagnostic; the run summary quotes the same message. SP Q2
        # amendment: the orphan-file list is inline in the reflection
        # so an operator reading the CLI output sees which files were
        # written under the drifted intent.
        if orphans:
            orphan_line = (
                f" Orphaned files (present but not in snapshot): "
                f"{orphans}. "
                + (
                    "These files were DELETED (delete_orphaned_files_on_t8=True). "
                    if self.delete_orphaned_files_on_t8
                    else "These files were LEFT ALONE; inspect via `git status` "
                    "and delete manually or re-run with "
                    "delete_orphaned_files_on_t8=True. "
                )
            )
        else:
            orphan_line = ""
        reflection = (
            f"T8 PROMPT_DRIFT at iteration {iteration_index}: expected "
            f"prompt_digest {expected_hex}, got {actual_hex}. Workspace "
            f"rolled back to last known-good snapshot.{orphan_line} "
            "To authorise a legitimate intent change, run `ract intent "
            f"recompile {run_id_str}` (requires operator key)."
        )
        return LoopIteration(
            index=iteration_index,
            intent=intent,
            report=None,
            test_returncode=None,
            test_summary="T8 PROMPT_DRIFT",
            test_output=reflection,
            quality_score=0.0,
            reflection=reflection,
            decision="regression",
            error=None,
            assumptions=[],
            metrics={"t8_prompt_drift": True},
            content_snapshot=dict(self._previous_snapshot),
        )

    def _latest_suite_prompt_digest(self, state: LoopState) -> bytes | None:
        """Return the latest suite-chain entry's ``prompt_digest`` or ``None``.

        The chain lives at ``<run_dir>/suite_chain.jsonl``. When the
        chain does not exist yet (no operator recompile has fired),
        return ``None`` so the caller falls back to the frozen
        ``state.suite.prompt_digest``.
        """
        if self.run_dir is None:
            return None
        try:
            from ract.core.suite_chain import SuiteChain

            chain = SuiteChain(self.run_dir)
            return chain.latest_prompt_digest()
        except Exception:  # noqa: BLE001 -- never break the loop on chain read
            return None

    def _resolve_run_id(self, state: LoopState) -> str:
        """Return the run identifier string for a T8 diagnostic.

        v0.5.1 module_06 resolution order:

        1. Ambient run_id (:func:`ract.runtime.get_current_run_id`) --
           set by ``run()`` at entry, so every subsystem the loop
           reaches sees the same value.
        2. ``run_dir/run_id.txt`` marker (persists across invocations).
        3. ``run_dir.name`` basename (pre-module_06 convention).
        """
        from ract.runtime import get_current_run_id

        ambient = get_current_run_id()
        if ambient:
            return ambient
        if self.run_dir is None:
            return "unknown"
        marker = self.run_dir / "run_id.txt"
        if marker.exists():
            try:
                return marker.read_text(encoding="utf-8").strip() or self.run_dir.name
            except OSError:
                pass
        return self.run_dir.name

    def _rollback_to_last_known_good(self, state: LoopState) -> list[str]:
        """Restore the on-disk tree to ``state.last_known_good_workspace``.

        Restores every file recorded in the snapshot. Files that appear
        in the current tree but NOT in the snapshot are ORPHANED --
        they were written under the drifted intent. The controller's
        ``delete_orphaned_files_on_t8`` flag controls what happens to
        them:

        - ``False`` (default): leave the file, return its relative path
          in the returned list. The caller emits a structured
          ``run.completed`` event listing every orphan so the operator
          cannot miss them (SP Q2 external reviewer PARTIAL verdict --
          OpenRouter reviewer's compromise: "emit a structured event listing the
          leftovers so the operator cannot miss them"; Google's stricter
          fix: "delete them" -- the flag lets operators pick).
        - ``True``: delete the orphan file. Aggressive; operators who
          share workspace paths with attackers should set this.

        Failure to restore or delete a specific file is silently
        swallowed -- T8 halt takes precedence over rollback fidelity.

        Returns the list of orphan file relative paths (present in the
        current tree but not in the snapshot). Empty list when snapshot
        is absent or the tree matches the snapshot.
        """
        snapshot = state.last_known_good_workspace
        if snapshot is None:
            return []
        # Restore recorded content.
        for rel_path, content in snapshot.files.items():
            try:
                target = self.project_dir / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            except OSError:
                continue

        # Enumerate orphans: files present in the current tree that
        # are absent from the snapshot. Scan the same way ``_take_snapshot``
        # scans so the orphan set is comparable to the snapshot's file
        # set (Python files only, __pycache__ excluded).
        current = self._take_snapshot()
        recorded = set(snapshot.files.keys())
        orphans = sorted(set(current.keys()) - recorded)

        # Optional delete.
        # v0.5.1 wiring module_06 (Lens G G-08) additional guard: when
        # the recorded snapshot is empty (``files == {}``) the delete
        # path would treat EVERY tracked ``.py`` in ``project_dir`` as
        # an orphan and unlink it. That is safe only when the operator
        # explicitly accepts the aggressive path via
        # ``allow_iter1_delete_orphans=True`` (the flag's name reflects
        # the historical bug it protects against -- iter-1 T8 with the
        # delete-orphans flag on). SP Q6.2 amendment: prior code also
        # gated on ``_rollback_streak == 0`` but that reduced to the
        # same ``not snapshot.files`` check (dead code); the single
        # ``snapshot_is_empty`` signal is the load-bearing one.
        if orphans and self.delete_orphaned_files_on_t8:
            snapshot_is_empty = not snapshot.files
            if snapshot_is_empty and not getattr(
                self, "allow_iter1_delete_orphans", False
            ):
                import logging

                logging.getLogger("ract.loop_controller").warning(
                    "T8 rollback: refusing to delete %d orphaned files on "
                    "iter-1 / empty-snapshot fire (would risk wiping the "
                    "tree). Pass allow_iter1_delete_orphans=True on the "
                    "LoopController to opt in.",
                    len(orphans),
                )
            else:
                for rel_path in orphans:
                    try:
                        (self.project_dir / rel_path).unlink()
                    except OSError:
                        continue

        return orphans

    def _build_missing_digest_iteration(
        self, intent: str, iteration_index: int, state: LoopState
    ) -> LoopIteration:
        """T9 PROMPT_DIGEST_MISSING halt (SP Q4b amendment, strict mode).

        Emits a ``run.completed`` event with reason
        ``"T9_PROMPT_DIGEST_MISSING"`` + returns a synthetic
        regression iteration so the loop halts. Operator must run
        ``ract intent recompile`` to bind a digest before re-running.
        """
        run_id_str = self._resolve_run_id(state)
        try:
            from ract.trace.sink import emit as _emit_event

            _emit_event(
                "run.completed",
                {
                    "reason": "T9_PROMPT_DIGEST_MISSING",
                    "iteration": iteration_index,
                    "run_id": run_id_str,
                },
            )
        except Exception:  # noqa: BLE001
            pass
        reflection = (
            f"T9 PROMPT_DIGEST_MISSING at iteration {iteration_index}: "
            "the AcceptanceSuite has no prompt_digest (pre-v0.5.1 "
            "compile). strict_prompt_digest=True refuses to run without "
            "the binding. Run `ract intent recompile "
            f"{run_id_str} --intent-text ...` to bind a digest, or "
            "start the controller with strict_prompt_digest=False to "
            "revert to permissive-with-warn mode."
        )
        return LoopIteration(
            index=iteration_index,
            intent=intent,
            report=None,
            test_returncode=None,
            test_summary="T9 PROMPT_DIGEST_MISSING",
            test_output=reflection,
            quality_score=0.0,
            reflection=reflection,
            decision="regression",
            error=None,
            assumptions=[],
            metrics={"t9_prompt_digest_missing": True},
            content_snapshot=dict(self._previous_snapshot),
        )

    def _log_prompt_drift_skip(self, state: LoopState) -> None:
        """Log the WARN when T8 is skipped due to a missing prompt_digest.

        Emits ONCE per run to avoid log flooding: subsequent iterations
        do not re-log because ``_prompt_drift_skip_logged`` gates it.
        """
        if getattr(self, "_prompt_drift_skip_logged", False):
            return
        self._prompt_drift_skip_logged = True
        try:
            import logging

            logging.getLogger("ract.loop_controller").warning(
                "T8 PROMPT_DRIFT check skipped: suite.prompt_digest is None "
                "(pre-v0.5.1 AcceptanceSuite). The loop is running without "
                "runtime prompt-drift protection. Recompile the intent under "
                "a v0.5.1 IntentCompiler to enable the check."
            )
        except Exception:  # noqa: BLE001
            pass

    def run(
        self,
        intent: str,
        *,
        done_callback: Callable[[LoopIteration], bool] | None = None,
    ) -> LoopResult:
        """Run the loop and return the final result."""
        self._run_goal = intent
        # v0.5.1 module_06: bind the ambient run_id for the whole run.
        # Every subsystem that would otherwise fabricate a default
        # (WAL entries, WorkspaceDigestChain edges, SuiteChain
        # initial-entry fallback, Rootknot v4 factory) consults
        # :func:`ract.runtime.get_current_run_id` first. Resolution
        # order for THIS scope: (1) ``run_dir/run_id.txt`` marker when
        # present, (2) ``run_dir.name`` basename, (3) freshly-minted
        # hex id when no run_dir is set. The marker is written after
        # resolution so future subprocess-scoped verifiers can read
        # the same id without an active ambient binding.
        from ract.runtime import bind_run_id

        resolved_run_id = self._resolve_or_mint_run_id()
        # V7-11 (ADR-0051 D1): one trace for the whole loop run, its planning step
        # included; each iteration's run_ract writes into it (a nested run keeps
        # the outer writer). TraceUnavailable reaches the caller (D6).
        import uuid  # noqa: PLC0415

        from ract.trace import run_trace  # noqa: PLC0415

        trace_id = (
            run_trace.trace_id_for(resolved_run_id)
            if resolved_run_id
            else uuid.uuid4().hex
        )
        from ract.ract_runner import _configured_keep_prompts  # noqa: PLC0415

        keep = self.keep_prompts or _configured_keep_prompts(self.config_path)
        self._own_turns = []
        # A resumed loop starts with the files a loop made in an earlier process
        # that still hold what it left; any other untracked file stays protected.
        self._loop_added = _files_loops_left(self.project_dir)
        self._tax_notes = []
        self._run_notes = []
        with (
            bind_run_id(resolved_run_id),
            run_trace.run_trace(self.project_dir, trace_id, keep_prompts=keep),
        ):
            result = self._run_bound(intent, done_callback=done_callback)
        applied, turns, in_order = _applied_by(self.project_dir, self._own_turns)
        summary = _without_nothing_applied(result.summary, applied)
        if summary != result.summary and result.iterations:
            which = _unapplied_step(result.iterations[-1].error or "", applied)
            if which:
                summary = f"{summary} ({which})"
        return replace(
            result,
            summary=summary,
            applied=applied,
            applied_turns=turns,
            applied_undo_in_order=in_order,
        )

    def _resolve_or_mint_run_id(self) -> str:
        """Resolve the run_id for this run, minting one if necessary.

        Called once at ``run()`` entry. Resolution order:

        1. ``run_dir/run_id.txt`` marker (persists across invocations
           targeting the same run_dir — matches
           :meth:`_resolve_run_id`).
        2. ``run_dir.name`` when it looks like a fresh identifier
           (kept for backward-compat with pre-module_06 controllers
           that never wrote the marker).
        3. A freshly-minted 32-hex id via
           :func:`ract.core.workspace_digest.run_id_hex` when neither
           of the above applies.

        Whenever a fresh id is minted the marker is also written so
        the next invocation targeting the same run_dir picks up the
        same id (compaction preserves the identifier).

        SP Q4 amendment (external reviewer DEFECT verdict): the
        check-then-mint sequence is atomic under a cross-platform
        exclusive lock on a ``run_id.txt.lock`` sidecar. Without the
        lock, two RACT processes racing on the same fresh run_dir
        could each observe marker-absent, mint different ids, and
        write both into the ledger -- turning a single run_dir into
        a mosaic of two run_ids. The lock closes the window by
        serialising the check + write. Marker writes remain
        best-effort -- a failing write does not break the loop.
        """
        import os as _os

        from ract.core.workspace_digest import run_id_hex

        if self.run_dir is not None:
            marker = self.run_dir / "run_id.txt"
            # First-chance read outside the lock avoids contention on
            # the common resolve-existing path.
            if marker.exists():
                try:
                    existing = marker.read_text(encoding="utf-8").strip()
                except OSError:
                    existing = ""
                if existing:
                    return existing
            try:
                self.run_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                return run_id_hex()
            lock_path = self.run_dir / "run_id.txt.lock"
            base = self.run_dir.name.strip()
            candidate = base if base else run_id_hex()
            try:
                fd = _os.open(
                    lock_path,
                    _os.O_WRONLY | _os.O_CREAT,
                    0o644,
                )
            except OSError as exc:
                print(f"[loop] the run marker lock was not opened: {exc}", flush=True)
                try:
                    marker.write_text(candidate, encoding="utf-8")
                except OSError as write_exc:
                    print(
                        f"[loop] the run marker was not written: {write_exc}",
                        flush=True,
                    )
                return candidate
            try:
                try:
                    self._acquire_marker_lock(fd)
                except (TimeoutError, OSError) as exc:
                    # B-207: another process holds the marker, or the lock
                    # faults; the marker is best effort, so read the id it
                    # holds (or mint one) instead of writing one unlocked.
                    print(f"[loop] {exc}; reading its run id", flush=True)
                    try:
                        held = marker.read_text(encoding="utf-8").strip()
                    except OSError:
                        held = ""
                    return held or run_id_hex()
                try:
                    # Re-check marker under lock (double-checked pattern).
                    if marker.exists():
                        try:
                            existing = marker.read_text(encoding="utf-8").strip()
                        except OSError:
                            existing = ""
                        if existing:
                            return existing
                    try:
                        marker.write_text(candidate, encoding="utf-8")
                    except OSError as exc:
                        print(
                            f"[loop] the run marker was not written: {exc}", flush=True
                        )
                    return candidate
                finally:
                    self._release_marker_lock(fd)
            finally:
                try:
                    _os.close(fd)
                except OSError as exc:
                    print(
                        f"[loop] the marker lock file was not closed: {exc}", flush=True
                    )
        return run_id_hex()

    @staticmethod
    def _acquire_marker_lock(fd: int) -> None:
        """Exclusive lock on the marker lock sidecar, or ``TimeoutError`` (B-207)."""
        from ract import file_lock

        file_lock.lock_exclusive(
            fd,
            contended=lambda _tries: TimeoutError(
                "the run marker lock is held by another process"
            ),
            retries=50,
            backoff_s=0.01,
        )

    @staticmethod
    def _release_marker_lock(fd: int) -> None:
        """Release the lock taken by :meth:`_acquire_marker_lock` (B-207)."""
        from ract import file_lock

        file_lock.unlock(fd, what="the run marker")

    def _run_bound(
        self,
        intent: str,
        *,
        done_callback: Callable[[LoopIteration], bool] | None = None,
    ) -> LoopResult:
        """Body of :meth:`run` executed under the bound ambient run_id."""
        # v0.5.1 wiring module_08 (Lens E MEM-E-04) closure: fire the
        # ProbeScheduler once at run() entry so the capability record
        # persisted at ``memory_root/.ract/probes/capability.json``
        # reflects the current provider's real bounds. Subsequent
        # budget requests via ``budget_registry.get_with_capability_clamp``
        # consult that record and clamp ``input_target`` /
        # ``input_max`` accordingly. No-op when either the scheduler
        # or the provider is None.
        self._run_probe_scheduler_at_start()
        if self.planner is not None and self.backlog is None:
            self.backlog = self._load_or_generate_backlog(intent)

        # Substrate wiring (SUBSTRATE §2, module_01 predicate-based T1):
        # when an ``AcceptanceSuite`` is on the controller, build the
        # ``LoopState`` up-front so the suite is persisted to
        # ``run_dir/suite.json`` before step 1 runs, and wrap
        # ``done_callback`` so termination is decided by the predicate
        # suite rather than by the milestone-oracle path.
        if self.acceptance_suite is not None:
            plan_seed = Plan(assumption=intent, confidence=1.0, steps=[])
            snapshot_seed = WorkspaceSnapshot(
                files=dict(self._take_snapshot()), timestamp=0.0
            )
            self._loop_state = build_loop_state(
                plan=plan_seed,
                workspace=snapshot_seed,
                suite=self.acceptance_suite,
                run_dir=self.run_dir,
                handshake_registry=self.handshake_registry,
                strict_prompt_digest=self.strict_prompt_digest,
            )
            # v0.5.1 wiring module_06 (Lens G G-03) closure: re-seed
            # ``last_known_good_workspace`` on the freshly-built
            # LoopState from the resume snapshot, so a T8 halt in the
            # FIRST iteration after resume still has a rollback target.
            resume_last_known = getattr(self, "_resume_last_known_good", None)
            if resume_last_known is not None and self._loop_state is not None:
                self._loop_state.last_known_good_workspace = resume_last_known
                self._resume_last_known_good = None
            user_done = done_callback
            done_callback = self._make_suite_done_callback(user_done)

        # v0.5.1 wiring module_06 (Lens G G-03, G-04, G-05) closure:
        # loop-resume path. When a prior invocation on this run_dir
        # persisted iteration state via ``on_pause`` (or per-iter
        # auto-persist below), start counting AT the persisted
        # iteration + 1 rather than resetting to 1. Fresh runs (no
        # sidecar) hit ``start_index = 1``. The stashed counters live
        # in ``self._resume_snapshot`` -- populated by
        # :meth:`on_resume` or the public :meth:`resume` entry point.
        resume_snapshot: dict[str, Any] | None = getattr(self, "_resume_snapshot", None)
        if resume_snapshot is not None:
            iterations = list(resume_snapshot.get("iterations", []))
            previous_score = resume_snapshot.get("previous_score")
            stagnation_count = int(resume_snapshot.get("stagnation_count", 0))
            start_index = int(resume_snapshot.get("iterations_count", 0)) + 1
            # Drop the snapshot so a subsequent ``run()`` on the same
            # controller does not re-consume it.
            self._resume_snapshot = None
        else:
            iterations = []
            previous_score = None
            stagnation_count = 0
            start_index = 1

        for index in range(start_index, self.max_iterations + 1):
            current_milestone = self._current_milestone()
            self._start_milestone_budget(current_milestone)
            if current_milestone is None and self.backlog is not None:
                return LoopResult(
                    iterations=iterations,
                    final_decision="done",
                    cause=TerminationCause.COMPLETE,
                    summary="All milestones completed.",
                    handshake_milestones=list(self.handshake_milestones),
                )

            # v0.5.1 wiring module_06 (Lens G G-08) closure: capture
            # snapshot state BEFORE the T8 drift check. The prior
            # ordering (drift-check first, snapshot-init second) meant
            # that on iter-1 a T8 halt would run
            # ``_rollback_to_last_known_good`` with an empty
            # ``last_known_good_workspace`` (or a snapshot whose
            # ``files={}`` from a controller pre-seed), so
            # ``_take_snapshot() - set()`` marked EVERY tracked file in
            # ``project_dir`` as an orphan. With
            # ``delete_orphaned_files_on_t8=True`` and a partially
            # populated snapshot, iter-1 T8 could wipe the tree. This
            # block now runs first so ``last_known_good_workspace`` is
            # populated from the tree-at-entry BEFORE any drift check
            # reads it.
            if not self._snapshot_initialized:
                self._baseline_snapshot = self._take_snapshot()
                self._previous_snapshot = dict(self._baseline_snapshot)
                self._snapshot_initialized = True

            # v0.5.1 module_04: record the last-known-good workspace on
            # the LoopState BEFORE the iteration writes anything. On a
            # T8 halt in a later iteration, the controller rolls the
            # tree back to this snapshot's file contents.
            if self._loop_state is not None:
                self._loop_state.last_known_good_workspace = WorkspaceSnapshot(
                    files=dict(self._previous_snapshot),
                    timestamp=float(index),
                    metadata=dict(
                        self._loop_state.last_known_good_workspace.metadata
                        if self._loop_state.last_known_good_workspace is not None
                        else {}
                    ),
                )

            # v0.5.1 module_04: T8 PROMPT_DRIFT check at the START of
            # each iteration, AFTER snapshot init so
            # ``_rollback_to_last_known_good`` has a real target if a
            # drift halt fires on iter-1 (Lens G G-08 fix). Compare the
            # raw operator ``intent`` (the bytes
            # ``IntentCompiler.compile`` hashed into
            # ``suite.prompt_digest``) against the LATEST suite in the
            # chain (post-operator-recompile awareness). Mismatch =>
            # halt with T8 + rollback + surfaced diagnostic. See
            # ``docs/ADRs/ADR-0040-t8-prompt-drift-termination-cause.md``.
            drift_result = self._check_prompt_drift(intent, index)
            if drift_result is not None:
                iterations.append(drift_result)
                return LoopResult(
                    iterations=iterations,
                    final_decision="regression",
                    cause=(
                        TerminationCause.PROMPT_DIGEST_MISSING
                        if drift_result.metrics.get("t9_prompt_digest_missing")
                        else TerminationCause.PROMPT_DRIFT
                    ),
                    summary=(
                        "T8 PROMPT_DRIFT: current intent hash does not match "
                        "suite.prompt_digest. Loop halted; workspace rolled "
                        "back to last known-good snapshot. Use `ract intent "
                        "recompile <run_id>` (operator key required) to "
                        "authorise intent evolution."
                    ),
                    handshake_milestones=list(self.handshake_milestones),
                )

            self._say_iteration(index, current_milestone)
            iteration_intent = self._augment_intent(
                intent, iterations, current_milestone
            )

            tokens_before = token_budget.tally()
            result = self._run_with_timeout(iteration_intent)
            tokens_used = tuple(
                now - then for now, then in zip(token_budget.tally(), tokens_before)
            )

            report = result.unwrap() if result.is_ok() else None
            novelty_words = (
                self._novelty_words(result.error or "")
                if not result.is_ok() and result.hint == "novelty-budget"
                else ""
            )
            cut_error: str | None = None
            if isinstance(report, ExecutionReport) and cut_answer_steps(
                report.step_results
            ):
                # An answer cut at the output limit is not a result the loop
                # may judge complete: the iteration fails, as a refused step does.
                report = None
                cut_error = CUT_ANSWER_WORDS
            # Cluster 2 finding 4: emit plan.rewritten when the new
            # iteration's plan differs from the previous iteration's
            # plan. First iteration has no prior plan, so nothing to
            # diff against.
            self._maybe_emit_plan_rewritten(report)
            error = result.error if not result.is_ok() else cut_error
            run_hint = result.hint if not result.is_ok() else None
            assumptions: list[str] = []
            if isinstance(report, ExecutionReport):
                assumptions = list(report.assumptions)
            elif isinstance(report, Plan):
                assumptions = [report.assumption]

            preflight_issues = self._preflight_validate_tests(report)
            if preflight_issues:
                if self.repair_attempts_remaining > 0:
                    self.repair_attempts_remaining -= 1
                    self._repair_intent = self._build_preflight_repair_prompt(
                        preflight_issues
                    )
                    iteration = LoopIteration(
                        index=index,
                        intent=iteration_intent,
                        report=report,
                        test_returncode=None,
                        test_summary="preflight validation failed",
                        test_output=self._format_preflight_issues(preflight_issues),
                        quality_score=self._compute_quality_score(report),
                        reflection=self._reflect(
                            index,
                            error,
                            None,
                            self._compute_quality_score(report),
                            previous_score,
                        ),
                        decision="continue",
                        error=error,
                        assumptions=assumptions,
                        repair_attempt=True,
                        metrics=self._with_tokens_used(
                            report.metrics
                            if isinstance(report, ExecutionReport)
                            else {},
                            tokens_used,
                        ),
                        content_snapshot=dict(self._previous_snapshot),
                    )
                    iterations.append(iteration)
                    continue
                return LoopResult(
                    iterations=iterations,
                    final_decision="regression",
                    cause=TerminationCause.REGRESSED,
                    summary=self._format_preflight_issues(preflight_issues),
                    handshake_milestones=list(self.handshake_milestones),
                )

            test_returncode, test_summary, test_output = self._run_tests()
            quality_score = self._compute_quality_score(report)
            if current_milestone is not None:
                self._allow_tax_for_plan()
            self._update_refactor_ledger()
            ledger_message = self._ledger_breach_message() or self._tax_note()
            tests_fewer = self._fewer_tests(test_summary, test_returncode, iterations)
            none_yet = no_tests_yet(test_returncode, self.test_command)
            if none_yet:
                print("tests: none yet", flush=True)
            current_snapshot = dict(self._previous_snapshot)

            reflection = self._reflect(
                index,
                error,
                test_returncode,
                quality_score,
                previous_score,
                ledger_message,
            )

            metrics = report.metrics if isinstance(report, ExecutionReport) else {}
            metrics = self._with_tokens_used(metrics, tokens_used)

            iteration = LoopIteration(
                index=index,
                intent=iteration_intent,
                report=report,
                test_returncode=test_returncode,
                test_summary=test_summary,
                test_output=test_output,
                quality_score=quality_score,
                reflection=reflection,
                decision="pending",
                error=error,
                assumptions=assumptions,
                metrics=metrics,
                content_snapshot=current_snapshot,
                tests_refused=self._tests_refused,
                hint=run_hint,
                tests_fewer=tests_fewer,
            )

            if self._detect_intent_oscillation(current_snapshot, iterations):
                decision = "regression"
            else:
                decision = self._decide(
                    iteration,
                    stagnation_count,
                    done_callback,
                    iterations[-1] if iterations else None,
                )

            # Replace the pending placeholder with the real decision.
            iteration = LoopIteration(
                index=iteration.index,
                intent=iteration.intent,
                report=iteration.report,
                test_returncode=iteration.test_returncode,
                test_summary=iteration.test_summary,
                test_output=iteration.test_output,
                quality_score=iteration.quality_score,
                reflection=iteration.reflection,
                decision=decision,
                error=iteration.error,
                assumptions=iteration.assumptions,
                repair_attempt=iteration.repair_attempt,
                metrics=iteration.metrics,
                content_snapshot=iteration.content_snapshot,
                tests_refused=iteration.tests_refused,
                hint=iteration.hint,
                tests_fewer=iteration.tests_fewer,
                tax_breach=(
                    self._tax_numbers()
                    if decision == "stop" and self._ledger_breach_message()
                    else None
                ),
            )
            iterations.append(iteration)
            self._error_memory.record(iteration)

            if decision == "stagnant":
                self._rollback_streak += 1
            elif decision in {"done", "continue"}:
                self._rollback_streak = 0

            if (
                decision == "stagnant"
                and self._rollback_streak >= self.strategic_clear_threshold
            ):
                self._error_memory.clear()
                self._rollback_streak = 0
                stagnation_count = 0
                self._repair_intent = self._build_strategic_clear_intent(
                    decision, index, intent
                )
                continue

            if novelty_words and decision == "regression":
                # The guard refused the step: the loop did not get worse, it
                # ran out of its novelty allowance (T5), as the words say.
                return LoopResult(
                    iterations=iterations,
                    final_decision="stop",
                    cause=TerminationCause.BUDGET_EXHAUSTED,
                    summary=f"stopped by the novelty guard: {novelty_words}",
                    handshake_milestones=list(self.handshake_milestones),
                )

            if (
                decision in {"done", "stop"}
                and self.backlog is not None
                and current_milestone is not None
                and report is not None
                and not iteration.tests_refused
                and iteration.tests_fewer is None
                and not self._ledger_breach_message()
                and (test_returncode == 0 or none_yet)
            ):
                # The iteration itself succeeded and the loop ends here (the
                # iteration limit, or done): its milestone is still judged
                # and saved, so the work of the last iteration is kept.
                early = self._judge_milestone(
                    current_milestone, report, test_returncode, none_yet, iterations
                )
                if early is not None:
                    return early

            if decision in {"done", "stop", "regression"}:
                cause = self._cause_of(decision, iteration)
                at_limit = (
                    decision == "stop"
                    and iteration.index >= self.max_iterations
                    and cause
                    not in {
                        TerminationCause.PLANNING_FAILED,
                        TerminationCause.REPLY_REFUSED,
                    }
                )
                return LoopResult(
                    iterations=iterations,
                    final_decision=decision,
                    cause=cause,
                    summary=self._stop_words(cause, iteration, iterations),
                    handshake_milestones=list(self.handshake_milestones),
                    limit_question=self._limit_question(iterations)
                    if at_limit
                    else None,
                )

            if decision == "stagnant":
                stagnation_count += 1
                if stagnation_count >= self.stagnation_limit:
                    return LoopResult(
                        iterations=iterations,
                        final_decision="stop",
                        cause=TerminationCause.BUDGET_EXHAUSTED,
                        summary=(
                            f"Stopped after {index} iterations; no meaningful "
                            f"progress for {self.stagnation_limit} iterations."
                        ),
                        handshake_milestones=list(self.handshake_milestones),
                    )
            else:
                stagnation_count = 0
                if self.backlog is not None and current_milestone is not None:
                    early = self._judge_milestone(
                        current_milestone,
                        report,
                        test_returncode,
                        none_yet,
                        iterations,
                    )
                    if early is not None:
                        return early

            previous_score = quality_score

            # v0.5.1 wiring module_06 (Lens G G-04) closure: persist
            # iteration state at each boundary so a compaction /
            # restart can resume from the current iteration count
            # rather than restarting at 1. Best-effort: a failing
            # write does not break the loop -- the resume path
            # tolerates a missing sidecar by starting fresh.
            self._persist_iteration_state(
                iterations=iterations,
                previous_score=previous_score,
                stagnation_count=stagnation_count,
            )

        return LoopResult(
            iterations=iterations,
            final_decision="stop",
            cause=TerminationCause.BUDGET_EXHAUSTED,
            summary=f"Reached max iterations ({self.max_iterations}).",
            handshake_milestones=list(self.handshake_milestones),
            limit_question=self._limit_question(iterations),
        )

    def _judge_milestone(
        self,
        current_milestone: Milestone,
        report: ExecutionReport | Plan | None,
        test_returncode: int | None,
        none_yet: bool,
        iterations: list[LoopIteration],
    ) -> LoopResult | None:
        """Judge the iteration's milestone; mark it done and save the backlog.

        Returns a result only when the oracle itself failed or stopped the
        loop; ``None`` otherwise (a ``retry`` leaves the milestone open).
        """
        if self.backlog is None:
            return None
        oracle_result = self.milestone_oracle.evaluate(
            {
                "milestone_context": MilestoneContext(
                    milestone=current_milestone,
                    report=report,
                    # No tests yet is not a failed run: the milestone is
                    # judged on its own acceptance, and needs tests only
                    # when it asks for them.
                    test_returncode=None if none_yet else test_returncode,
                    project_dir=self.project_dir,
                    tests_refused=self._tests_refused,
                    no_tests_yet=none_yet,
                )
            }
        )
        if not oracle_result.is_ok():
            return LoopResult(
                iterations=iterations,
                final_decision="regression",
                cause=TerminationCause.REGRESSED,
                summary=f"Milestone oracle failed: {oracle_result.error}",
                handshake_milestones=list(self.handshake_milestones),
            )
        verdict = oracle_result.unwrap()
        if verdict.knot is not MILESTONE_KNOT:
            return LoopResult(
                iterations=iterations,
                final_decision="regression",
                cause=TerminationCause.PROVENANCE_FAILURE,
                summary="Milestone verdict missing canonical milestone sentinel.",
                handshake_milestones=list(self.handshake_milestones),
            )
        if verdict.verdict in {"proceed", "handshake"}:
            self.backlog = LoopPlanner.mark_done(self.backlog, current_milestone.id)
            self._completed_families.append(classify_milestone(current_milestone))
            if verdict.verdict == "handshake":
                self.handshake_milestones.append(current_milestone.id)
                if self.handshake_registry is not None:
                    self.handshake_registry.add(
                        current_milestone.id,
                        current_milestone.description,
                        current_milestone.acceptance,
                    )
            self._save_backlog()
        elif verdict.verdict == "stop":
            return LoopResult(
                iterations=iterations,
                final_decision="stop",
                cause=TerminationCause.REGRESSED,
                summary=f"Milestone oracle stopped the loop: {verdict.reason}",
                handshake_milestones=list(self.handshake_milestones),
            )
        # verdict == "retry" leaves the milestone open.
        return None

    def _limit_question(self, iterations: list[LoopIteration]) -> str:
        """The question a limit stop puts to the operator (ADR-0049 D10).

        Names what ran, the last decision and tests, and the files the last round changed (a file
        whose content differs from the round before). It does not raise the limit.
        """
        last = iterations[-1] if iterations else None
        before = iterations[-2].content_snapshot if len(iterations) > 1 else {}
        touched = (
            sorted(
                path
                for path, text in last.content_snapshot.items()
                if before.get(path) != text
            )
            if last is not None
            else []
        )
        shown = (
            ", ".join(touched[:20]) + (" and more" if len(touched) > 20 else "")
            or "none"
        )
        return (
            f"Reached max iterations ({self.max_iterations}): {len(iterations)} rounds ran, "
            f"the last ended with decision {last.decision if last else 'none'}. "
            f"Tests: {last.test_summary if last and last.test_summary else 'not run'}. "
            f"Files changed in the last round: {shown}. "
            "Run one more round of the same size?"
        )

    # ------------------------------------------------------------------
    # v0.5.1 wiring module_06 (Lens G G-03, G-04, G-05) closure --
    # loop-resume path
    # ------------------------------------------------------------------

    _LOOP_STATE_SIDECAR_NAME = "loop_state.json"

    def _loop_state_sidecar_path(self) -> Path | None:
        """Return the sidecar path for persisted loop-resume state.

        Lives at ``<run_dir>/loop_state.json`` when ``run_dir`` is set.
        Returns ``None`` for controllers without a ``run_dir`` (which
        cannot participate in the resume path -- there is nowhere to
        persist).
        """
        if self.run_dir is None:
            return None
        return self.run_dir / self._LOOP_STATE_SIDECAR_NAME

    def _serialize_iteration(self, iteration: LoopIteration) -> dict[str, Any]:
        """Serialize a :class:`LoopIteration` to a JCS-safe dict.

        The report / plan objects are dropped -- they hold live
        provider objects that cannot round-trip. What survives is the
        counter surface the resume path needs (index, decision,
        quality_score, test_returncode, error, metrics, content).
        """
        return {
            "index": iteration.index,
            "intent": iteration.intent,
            "test_returncode": iteration.test_returncode,
            "test_summary": iteration.test_summary,
            "test_output": iteration.test_output,
            "quality_score": iteration.quality_score,
            "reflection": iteration.reflection,
            "decision": iteration.decision,
            "error": iteration.error,
            "assumptions": list(iteration.assumptions),
            "repair_attempt": iteration.repair_attempt,
            "metrics": dict(iteration.metrics),
            "content_snapshot": dict(iteration.content_snapshot),
        }

    def _deserialize_iteration(self, payload: dict[str, Any]) -> LoopIteration:
        """Reconstruct a :class:`LoopIteration` from a persisted dict.

        ``report`` is ``None`` -- the live executor object cannot round
        trip. The resume path only needs the counters + reflection for
        subsequent iterations' heuristics; the report was consumed
        immediately in the original iteration.
        """
        return LoopIteration(
            index=int(payload["index"]),
            intent=str(payload["intent"]),
            report=None,
            test_returncode=payload.get("test_returncode"),
            test_summary=str(payload.get("test_summary", "")),
            test_output=str(payload.get("test_output", "")),
            quality_score=float(payload.get("quality_score", 0.0)),
            reflection=str(payload.get("reflection", "")),
            decision=str(payload.get("decision", "continue")),
            error=payload.get("error"),
            assumptions=list(payload.get("assumptions", [])),
            repair_attempt=bool(payload.get("repair_attempt", False)),
            metrics=dict(payload.get("metrics", {})),
            content_snapshot=dict(payload.get("content_snapshot", {})),
        )

    def _current_persist_payload(
        self,
        *,
        iterations: list[LoopIteration],
        previous_score: float | None,
        stagnation_count: int,
    ) -> dict[str, Any]:
        """Return the JCS-safe snapshot of resumable loop state.

        Fields captured (per Lens G G-04 remediation):
        ``iterations``, ``previous_score``, ``stagnation_count``,
        ``_rollback_streak``, ``_prev_iteration_plan`` (dropped: live
        Plan object), ``_completed_families``, ``repair_attempts_remaining``,
        ``_repair_intent``, ``last_known_good_workspace``.
        """
        last_known: dict[str, Any] | None = None
        state = self._loop_state
        if state is not None and state.last_known_good_workspace is not None:
            snap = state.last_known_good_workspace
            last_known = {
                "files": dict(snap.files),
                "timestamp": float(snap.timestamp),
                "metadata": dict(snap.metadata),
            }
        return {
            "iterations": [self._serialize_iteration(it) for it in iterations],
            "iterations_count": len(iterations),
            "previous_score": previous_score,
            "stagnation_count": int(stagnation_count),
            "rollback_streak": int(self._rollback_streak),
            "completed_families": list(self._completed_families),
            "repair_attempts_remaining": int(self.repair_attempts_remaining),
            "repair_intent": self._repair_intent,
            "last_known_good_workspace": last_known,
            "handshake_milestones": list(self.handshake_milestones),
            # V7-R09: the iterations' intents and feedback can carry
            # external content; a resume holds the flag again.
            "external_content": external_content.held(),
        }

    def _persist_iteration_state(
        self,
        *,
        iterations: list[LoopIteration],
        previous_score: float | None,
        stagnation_count: int,
    ) -> None:
        """Best-effort JCS write of loop state to the sidecar.

        Called at each iteration boundary AND from :meth:`on_pause`.
        Failure to write does not break the loop -- a missing sidecar
        on resume just starts fresh.
        """
        sidecar = self._loop_state_sidecar_path()
        if sidecar is None:
            return
        payload = self._current_persist_payload(
            iterations=iterations,
            previous_score=previous_score,
            stagnation_count=stagnation_count,
        )
        # The sidecar is a self-describing state file, NOT a hash
        # input, so canonical order is convenient (grep-friendly) but
        # not load-bearing. Prefer JCS to keep parity with the rest
        # of the codebase; fall back to plain ``json.dumps`` when the
        # canonical module cannot be imported (deep-dependency edge
        # cases). The fallback deliberately omits ``sort_keys=True``
        # so the architecture grep-gate for
        # ``ract.canonical.dumps_jcs`` migration stays honest.
        # v0.5.2 module_04 (DA-B F-3.2 closure): wrap payload with a
        # sidecar_header carrying schema_version + run_id so a resume
        # cannot silently consume a stale / cross-run sidecar.
        #
        # SP amendment (Ox Alpha B Q7 DEFECT): delegate to
        # :func:`write_json_sidecar_with_header` so the atomicity
        # (tmp + os.replace), canonical serialization (dumps_jcs),
        # and ``sidecar.header.written`` event emission live in ONE
        # place. Previously this method hand-rolled all three,
        # which risked drift with any future change to the helper.
        try:
            from ract.sidecar_header import write_json_sidecar_with_header
            from ract.runtime import get_current_run_id as _get_amb

            _run_id_for_header = _get_amb() or (
                self._resolve_run_id(self._loop_state)
                if self._loop_state is not None
                else None
            )
            if not _run_id_for_header and self.run_dir is not None:
                _run_id_for_header = self.run_dir.name
            if not _run_id_for_header:
                _run_id_for_header = "unknown-run"
            write_json_sidecar_with_header(
                sidecar,
                body=payload,
                sidecar_type="loop_state",
                schema_version=4,
                run_id=_run_id_for_header,
            )
            return
        except OSError:
            # Best-effort: log at INFO, do not raise.
            import logging

            logging.getLogger("ract.loop_controller").info(
                "loop_state.json persist failed for run_dir %s; resume "
                "will start fresh.",
                self.run_dir,
            )
            return
        except Exception:  # noqa: BLE001 -- header helper best-effort
            # Fall through to a headerless legacy write when the
            # helper is unavailable (partial import) OR raises for
            # any other reason. The read side's legacy-fallback
            # path handles headerless payloads.
            try:
                from ract.canonical import dumps_jcs

                raw = dumps_jcs(payload)
                body = (
                    raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
                )
            except Exception:  # noqa: BLE001
                import json as _json

                body = _json.dumps(payload, ensure_ascii=False)
            try:
                sidecar.parent.mkdir(parents=True, exist_ok=True)
                sidecar.write_text(body, encoding="utf-8")
            except OSError:
                pass
            return

    def on_pause(
        self,
        *,
        iterations: list[LoopIteration] | None = None,
        previous_score: float | None = None,
        stagnation_count: int = 0,
    ) -> None:
        """Persist loop state BEFORE an external event (e.g., compaction).

        Callers that know a compaction / checkpoint is imminent invoke
        this to flush the current counters to the sidecar. Passing the
        iteration list explicitly is required from external orchestrators;
        the loop's own per-iter auto-persist writes the same content
        without arguments needed. See Lens G G-05: promotes compaction
        to a first-class event with an explicit persist protocol.
        """
        self._persist_iteration_state(
            iterations=iterations or [],
            previous_score=previous_score,
            stagnation_count=stagnation_count,
        )

    def on_resume(self, state_path: Path | str | None = None) -> bool:
        """Load persisted loop state from the sidecar and stage it for
        the next :meth:`run` call.

        Returns True when a valid sidecar was consumed; False when the
        sidecar is missing / unreadable / semantically invalid. When
        True, the next call to :meth:`run` (or :meth:`resume`) skips
        the counter reset and starts the ``for index`` loop at the
        persisted ``iterations_count + 1``. Also restores
        ``_rollback_streak``, ``_completed_families``,
        ``repair_attempts_remaining``, ``_repair_intent``, and
        ``last_known_good_workspace`` on the controller / LoopState.
        """
        path: Path | None
        if state_path is not None:
            path = Path(state_path)
        else:
            path = self._loop_state_sidecar_path()
        if path is None or not path.exists():
            return False
        try:
            body = path.read_text(encoding="utf-8")
            payload = json.loads(body)
        except (OSError, ValueError):
            return False
        if not isinstance(payload, dict):
            return False

        # v0.5.2 module_04 (DA-B F-3.2 closure): validate the
        # sidecar_header BEFORE consuming any counters. Legacy
        # (headerless) sidecars are accepted with a synthetic
        # RUN-LEGACY-* stamp in non-strict mode (v0.5.2 default per
        # Ox Alpha co-build Fork 3); strict mode is reserved for
        # a future ``--strict-sidecar-headers`` CLI flag. On
        # run_id / schema mismatch: refuse (return False) so the
        # loop starts fresh rather than silently consuming stale
        # state.
        try:
            from ract.sidecar_header import (
                SidecarHeaderError,
                read_sidecar_header,
            )
            from ract.runtime import get_current_run_id

            expected_run_id = get_current_run_id()
            try:
                header = read_sidecar_header(
                    path,
                    sidecar_type="loop_state",
                    expected_run_id=expected_run_id,
                    strict=False,
                )
            except SidecarHeaderError as exc:
                logging.getLogger("ract.loop_controller").warning(
                    "loop_state.json refused on resume: %s. Loop will start fresh.",
                    exc,
                )
                return False
            # Strip the header key from the payload so downstream
            # ``.get()`` calls see the same shape as pre-header
            # sidecars (backward-compat with the legacy field
            # names).
            if "sidecar_header" in payload:
                payload = {k: v for k, v in payload.items() if k != "sidecar_header"}
            # If the header is a synthetic legacy stamp AND the
            # current run has a bound ambient, log an INFO trace so
            # the operator sees the cross-run boundary explicitly.
            if header.synthetic_legacy and expected_run_id:
                logging.getLogger("ract.loop_controller").info(
                    "loop_state.json legacy-fallback consumed under "
                    "current run_id=%s (synthetic_run_id=%s); "
                    "sidecar was written by v0.5.1 or earlier.",
                    expected_run_id,
                    header.run_id,
                )
        except Exception:  # noqa: BLE001 -- header path best-effort
            # If the header module itself failed to import (partial
            # install), fall through to the legacy tolerant read
            # rather than block resume entirely.
            pass

        # Rehydrate the controller-level counters. The iteration list
        # is rehydrated as :class:`LoopIteration` instances so
        # ``_run_bound``'s ``iterations`` variable can carry a
        # coherent history for report-writers.
        try:
            iterations = [
                self._deserialize_iteration(entry)
                for entry in payload.get("iterations", [])
            ]
        except (KeyError, TypeError, ValueError):
            return False
        # V7-R09: the resumed iterations are replayed into the next intent.
        # The flag holds again unless the sidecar says exactly False; an older
        # sidecar without the field holds it when any iteration has an error
        # (an error can quote what a server said).
        if "external_content" in payload:
            held = payload["external_content"] is not False
        else:
            held = any(it.error for it in iterations)
        if held:
            external_content.note(
                "resumed loop", self.run_dir.name if self.run_dir else str(path)
            )
        self._resume_snapshot = {  # type: ignore[assignment]
            "iterations": iterations,
            "iterations_count": int(payload.get("iterations_count", len(iterations))),
            "previous_score": payload.get("previous_score"),
            "stagnation_count": int(payload.get("stagnation_count", 0)),
        }
        self._rollback_streak = int(payload.get("rollback_streak", 0))
        self._completed_families = list(payload.get("completed_families", []))
        self.repair_attempts_remaining = int(
            payload.get("repair_attempts_remaining", 0)
        )
        self._repair_intent = payload.get("repair_intent")
        self.handshake_milestones = list(payload.get("handshake_milestones", []))
        # Rehydrate the last-known-good snapshot on the loop state
        # (needed for T8 rollback to survive resume -- Lens G G-03).
        last_known = payload.get("last_known_good_workspace")
        if last_known is not None:
            snap = WorkspaceSnapshot(
                files=dict(last_known.get("files", {})),
                timestamp=float(last_known.get("timestamp", 0.0)),
                metadata=dict(last_known.get("metadata", {})),
            )
            # Stash on the controller so ``_run_bound`` (which may
            # rebuild ``_loop_state`` from the suite) can seed the
            # loop state's ``last_known_good_workspace`` field after
            # ``build_loop_state`` returns.
            self._resume_last_known_good = snap  # type: ignore[assignment]
        return True

    def resume(
        self,
        intent: str,
        *,
        state_path: Path | str | None = None,
        done_callback: Callable[[LoopIteration], bool] | None = None,
    ) -> LoopResult:
        """Public entry point for restart-with-resume.

        Reads the persisted state via :meth:`on_resume` and enters
        :meth:`run` so the iteration counter continues from the persisted
        count instead of resetting to 1. If no sidecar exists, behaves
        exactly like :meth:`run` (fresh start).
        """
        self.on_resume(state_path=state_path)
        return self.run(intent, done_callback=done_callback)

    def _maybe_emit_plan_rewritten(self, report: Any) -> None:
        """Emit ``plan.rewritten`` when the report carries a mutated plan.

        Cluster 2 finding 4. Diffs the incoming iteration's plan
        against the previous iteration's plan; an empty diff (identical
        step content, position-preserved) emits nothing. When a diff is
        present, publishes to the module-level trace sink so any run
        that registered a writer captures the mutation. First iteration
        has no prior plan, so the emit is skipped there.
        """
        plan_candidate: Any | None = None
        if isinstance(report, ExecutionReport):
            plan_candidate = report.plan
        elif isinstance(report, Plan):
            plan_candidate = report
        if plan_candidate is None:
            return

        prev = self._prev_iteration_plan
        self._prev_iteration_plan = plan_candidate
        if prev is None:
            return

        try:
            from ract.core.plan import diff_manager_plans
            from ract.trace.sink import emit as _emit_event

            diff = diff_manager_plans(prev, plan_candidate)
            if diff.is_empty():
                return
            _emit_event("plan.rewritten", diff.to_payload())
        except Exception:  # noqa: BLE001 — trace failures never break the loop
            pass

    def _make_suite_done_callback(
        self,
        user_done: Callable[[LoopIteration], bool] | None,
    ) -> Callable[[LoopIteration], bool]:
        """Wrap ``done_callback`` so the acceptance suite is T1's authority.

        The wrapped callback refreshes the ``LoopState.workspace`` snapshot
        against the current on-disk project state, calls ``check_t1``, and
        returns ``True`` only when every required predicate is ``ok``. A
        user-supplied ``done_callback`` still fires — it is AND-ed with the
        suite result so callers can add extra done-signals without being
        able to *soften* the environment gate (SUBSTRATE §11 signal 1).

        ALM module_04: after T1 fires, run the completion-path gates
        (G7 companion + G8 effort reconciliation). If either gate blocks
        completion, queue the resume prompt into the next iteration and
        return False (loop does not terminate COMPLETE).
        """

        def _cb(iteration: LoopIteration) -> bool:
            state = self._loop_state
            if state is None:
                return bool(user_done(iteration)) if user_done else False
            # v0.5.1 wiring module_07 (Lens E AL-E-01): fire sycophancy_v2
            # per-iteration against the primary's (intent, response) pair.
            # Emits ``whisperer.contract_violation`` when the response is
            # null-op or sub-floor commitment. Never blocks the loop by
            # itself — the emission is the signal a downstream verifier
            # reads.
            self._run_sycophancy_v2_check(iteration)
            # Refresh the snapshot to reflect the current on-disk state so
            # the predicate evaluators see what the loop just wrote.
            state.workspace = WorkspaceSnapshot(
                files=dict(self._take_snapshot()),
                timestamp=float(iteration.index),
                metadata=dict(state.workspace.metadata),
            )
            cause = check_t1(state.suite, state.workspace)
            suite_done = cause is not None
            user_cb_result = True
            if user_done is not None:
                user_cb_result = bool(user_done(iteration))
            if not suite_done:
                return False
            # ALM module_04: G7 + G8 completion-path gates. Only run
            # when either was configured; otherwise substrate behaviour
            # is preserved.
            if self.companion is not None or self.effort_estimate is not None:
                gate_outcome = self._run_completion_gates(iteration)
                if gate_outcome is not None and gate_outcome.blocks_complete:
                    # Queue the resume prompt for the next iteration —
                    # `_augment_intent` prepends `_repair_intent` verbatim
                    # so the primary sees the gate feedback.
                    if gate_outcome.resume_prompt:
                        self._repair_intent = gate_outcome.resume_prompt
                    return False
            # v0.5.1 wiring module_07 (Lens E AL-E-02): polyglot G5/G6
            # per-file dispatcher. Fires unconditionally at T1 completion
            # so a .ts / .rs / .go patch is analyzed instead of silently
            # skipped. Backward-compat: an all-Python workspace routes
            # through the Python-AST backend via the same dispatcher, so
            # legacy behavior for pure-Python callers is preserved.
            polyglot_block = self._run_polyglot_g5_g6(iteration)
            if polyglot_block:
                self._repair_intent = polyglot_block
                return False
            # v0.5.1 wiring module_07 (Lens E AL-E-03): canonical G1/G7/G8
            # dispatchers with laziness.skipped emission. Runs alongside
            # the completion_gates path so the trace channel carries a
            # skip event when the caller did not provide the gate
            # inputs. Does NOT block completion by itself — the
            # completion_gates path above is the authoritative one for
            # G7/G8's block decision; the enforce_gN wrappers here are
            # the AL-1 evidence-attestation surface.
            self._run_canonical_g1_g7_g8(iteration)
            # ALM module_06: iso-perturbation gate. Fires only when the
            # detector flags the intent as rule-like; skipped otherwise.
            if self.iso_perturb is not None:
                iso_outcome = self._run_iso_perturb_gate(iteration)
                if iso_outcome is not None and iso_outcome.blocks_complete:
                    if iso_outcome.resume_prompt:
                        self._repair_intent = iso_outcome.resume_prompt
                    return False
            return user_cb_result if user_done is not None else True

        return _cb

    # ------------------------------------------------------------------
    # v0.5.1 wiring module_07 — anti-lazy dispatch wire-in
    # ------------------------------------------------------------------

    def _extract_response_text(self, iteration: LoopIteration) -> str:
        """Return the primary's response text for the iteration, or ``""``.

        The sycophancy_v2 classifier reads (request, response) pairs.
        Substrate v0.4's :class:`ExecutionReport` carries the response
        text as :attr:`StepResult.content`; aggregate across steps so
        a multi-step iteration surfaces the full primary output. When
        the report is a plain :class:`Plan` (planning-only iteration)
        or is missing, return the empty string — the classifier
        short-circuits on empty text so it is a safe no-op.
        """
        report = getattr(iteration, "report", None)
        step_results = getattr(report, "step_results", None)
        if not step_results:
            return ""
        parts: list[str] = []
        for sr in step_results:
            content = getattr(sr, "content", None)
            if isinstance(content, str) and content:
                parts.append(content)
        return "\n\n".join(parts)

    def _run_sycophancy_v2_check(self, iteration: LoopIteration) -> None:
        """Fire sycophancy_v2 per iteration; emit on sycophantic verdict.

        Never raises; never blocks the loop. The
        ``whisperer.contract_violation`` emit is best-effort — the
        classifier's own :meth:`SycophancyClassification.emit_event`
        guards the trace-sink import.

        v0.5.1 wiring module_07 (Lens E AL-E-01) closure. Replaces the
        legacy multi-turn sycophancy scanner (which had zero live
        callers) with the two-signal per-request/response classifier
        as the loop's per-iteration sycophancy signal.
        """
        request = iteration.intent or ""
        response = self._extract_response_text(iteration)
        if not request or not response:
            return
        try:
            from ract.antilazy.sycophancy_v2 import (  # noqa: PLC0415
                classify as classify_sycophancy_v2,
            )

            classification = classify_sycophancy_v2(request, response)
            classification.emit_event()
        except Exception as exc:  # noqa: BLE001 — never break the loop on sycophancy check error
            # SP Q6.2 amendment: silent swallow becomes explicit WARN
            # log + best-effort event so a classifier crash is
            # visible in the audit surface instead of invisibly
            # downgrading the iteration's sycophancy signal to
            # "inconclusive".
            import logging  # noqa: PLC0415

            logging.getLogger("ract.loop_controller").warning(
                "sycophancy_v2 check raised %s: %s; treating as inconclusive",
                type(exc).__name__,
                exc,
            )
            try:
                from ract.trace.sink import emit as _emit_event  # noqa: PLC0415

                _emit_event(
                    "whisperer.classifier_error",
                    {
                        "error_type": type(exc).__name__,
                        "message": redaction.body(str(exc), 512),
                    },
                )
            except Exception:  # noqa: BLE001
                pass
            return

    def _collect_changed_polyglot_files(self, iteration: LoopIteration) -> list[Path]:
        """Return the polyglot-scannable paths touched since baseline.

        Walks ``project_dir`` for the polyglot-supported extensions
        (.py, .ts, .tsx, .js, .jsx, .rs, .go, .rb — see
        :data:`ract.antilazy.pre_commit._POLYGLOT_SUPPORTED_EXTS`).
        A file whose contents differ from the baseline snapshot is a
        changed file; new files (present in the tree but not in the
        baseline) count as changed. Deleted files (present in the
        baseline but not on disk) are dropped because the polyglot
        scanners walk actual files.
        """
        from ract.antilazy.pre_commit import (  # noqa: PLC0415
            _POLYGLOT_SUPPORTED_EXTS,
        )

        if not self.project_dir.is_dir():
            return []
        changed: list[Path] = []
        baseline = self._baseline_snapshot or {}
        for path in self.project_dir.rglob("*"):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts:
                continue
            if path.suffix.lower() not in _POLYGLOT_SUPPORTED_EXTS:
                continue
            try:
                rel = str(path.relative_to(self.project_dir))
            except ValueError:
                continue
            try:
                current_text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            baseline_text = baseline.get(rel)
            if baseline_text is None or baseline_text != current_text:
                changed.append(path)
        return changed

    def _run_polyglot_g5_g6(self, iteration: LoopIteration) -> str:
        """Run the polyglot G5 + G6 dispatcher on this iteration's changes.

        Returns a resume prompt string (non-empty when either gate
        blocks) or ``""`` when both pass. On empty changed-file set
        (iteration 1 pre-write, or a planning-only iteration) both
        gates return ``passed=True`` and this method returns ``""``.

        v0.5.1 wiring module_07 (Lens E AL-E-02) closure. Replaces the
        prior Python-AST-only path so a .ts / .rs / .go patch is
        analyzed by the tree-sitter backend and a real dead-code /
        copy-paste verdict lands on the trace channel with language
        attribution.
        """
        try:
            changed = self._collect_changed_polyglot_files(iteration)
            if not changed:
                return ""
            from ract.antilazy.pre_commit import (  # noqa: PLC0415
                dispatch_polyglot_g5_g6,
            )

            dead_code, copy_paste = dispatch_polyglot_g5_g6(changed)
            # AL-1 invariant guard: refuse an outcome carrying an
            # empty signature. Defense-in-depth against a
            # future-refactored enforce_gN that forgets to populate
            # the field.
            self._require_al1_signature(dead_code, gate_id="G5-polyglot")
            self._require_al1_signature(copy_paste, gate_id="G6-polyglot")
            if dead_code.passed and copy_paste.passed:
                return ""
            parts: list[str] = []
            if not dead_code.passed:
                parts.append(
                    "[G5 POLYGLOT] dead-code candidates surfaced in the "
                    "changed files across one or more languages. Remove "
                    "the dead code or wire the callers before completing."
                )
            if not copy_paste.passed:
                parts.append(
                    "[G6 POLYGLOT] copy-pasted test bodies surfaced in "
                    "the changed files. Replace with a shared helper or "
                    "distinguish the assertions."
                )
            return "\n\n".join(parts)
        except Exception:  # noqa: BLE001 — never break the loop on gate error
            return ""

    def _run_canonical_g1_g7_g8(self, iteration: LoopIteration) -> None:
        """Fire the canonical G1/G7/G8 dispatchers for AL-1 evidence.

        Uses :func:`ract.antilazy.pre_commit.enforce_g1` / ``_g7`` /
        ``_g8``. Each call produces an ``*GateOutcome`` carrying a
        non-empty ``rootknot_signature`` (AL-1). ``laziness.skipped``
        emits when a caller did not provide the gate inputs. Does not
        block completion — the block decision remains with
        :func:`_run_completion_gates` for G7/G8 and with the substrate
        ``check_t1`` dual-suite branch for G1; this method's job is
        to surface an AL-1 attestation + a trace-channel skip event
        for the gates that ran (or intentionally did not) this
        iteration.
        """
        try:
            from ract.antilazy.pre_commit import (  # noqa: PLC0415
                enforce_g1,
                enforce_g7,
                enforce_g8,
            )

            state = self._loop_state
            dual_suite = None
            snapshot = None
            visible_suite = None
            if state is not None:
                suite = state.suite
                if hasattr(suite, "visible") and hasattr(suite, "held_out"):
                    dual_suite = suite
                    visible_suite = suite.visible
                else:
                    visible_suite = suite
                snapshot = state.workspace
            g1_outcome = enforce_g1(dual_suite, snapshot)
            self._require_al1_signature(g1_outcome, gate_id="G1")
            final_diff = self._final_diff_for_gates(iteration)
            g7_outcome = enforce_g7(
                intent=iteration.intent,
                final_diff=final_diff,
                visible_suite=visible_suite,
                companion_bundle=self.companion,
                pre_change_workspace=self._pre_change_workspace_for_gates(),
                post_change_workspace=self._post_change_workspace_for_gates(),
            )
            self._require_al1_signature(g7_outcome, gate_id="G7")
            g8_outcome = enforce_g8(
                final_diff=final_diff,
                effort_estimate=self.effort_estimate,
            )
            self._require_al1_signature(g8_outcome, gate_id="G8")
        except ValueError:
            # AL-1 invariant violation is loud — re-raise so the loop
            # halts. Any callsite constructing a GateOutcome by hand
            # without a signature is a substrate bug, not a loop bug.
            raise
        except Exception as exc:  # noqa: BLE001
            # SP Q6.1 amendment: silent swallow narrowed to explicit
            # WARN log + best-effort ``laziness.gate_error`` emit so a
            # crash in one of the canonical enforcers is visible on
            # the trace channel. The loop still continues (the block
            # decision for G7/G8 remains with ``_run_completion_gates``
            # and for G1 with the substrate ``check_t1`` dual-suite
            # branch) — but the audit log carries the fact that a
            # canonical enforce_gN raised.
            import logging  # noqa: PLC0415

            logging.getLogger("ract.loop_controller").warning(
                "_run_canonical_g1_g7_g8 raised %s: %s; continuing loop",
                type(exc).__name__,
                exc,
            )
            try:
                from ract.trace.sink import emit as _emit_event  # noqa: PLC0415

                _emit_event(
                    "laziness.gate_error",
                    {
                        "surface": "_run_canonical_g1_g7_g8",
                        "error_type": type(exc).__name__,
                        "message": redaction.body(str(exc), 512),
                    },
                )
            except Exception:  # noqa: BLE001
                pass
            return

    # ------------------------------------------------------------------
    # v0.5.1 wiring module_08 -- memory-discipline dispatch
    # ------------------------------------------------------------------

    def _run_probe_scheduler_at_start(self) -> None:
        """Fire the ProbeScheduler once at run() entry.

        No-op when either ``self.probe_scheduler`` or
        ``self.probe_provider`` is None (opt-in wire-in). Runs at
        most once per :meth:`run` call (guard: ``_probes_ran_this_run``)
        so a caller who ``run()`` s multiple times still probes each
        run but a single run does not re-probe on every iteration.

        Writes the reduced capability record to
        ``memory_root/.ract/probes/capability.json`` via
        :func:`~ract.memory.probes.scheduler.write_capability_record`
        so :func:`~ract.memory.budget_registry.get_with_capability_clamp`
        reads it on subsequent budget requests. Errors are logged +
        emitted (``memory.probe_scheduler_error``) and never break
        the loop.

        v0.5.1 wiring module_08 (Lens E MEM-E-04) closure.
        """
        if self.probe_scheduler is None or self.probe_provider is None:
            return
        if self._probes_ran_this_run:
            return
        self._probes_ran_this_run = True
        try:
            from ract.memory.probes.scheduler import (  # noqa: PLC0415
                write_capability_record,
            )

            reports = self.probe_scheduler.run_once(self.probe_provider)
            # SP Q6.7 amendment: defensive guard for the case a caller
            # sets ``probe_scheduler`` after construction without also
            # setting ``memory_root`` (constructor auto-fills project_dir
            # only when the scheduler is passed at __init__ time).
            root = self.memory_root or self.project_dir
            if root is None:
                return
            write_capability_record(reports, Path(root))
        except Exception as exc:  # noqa: BLE001 -- probe failure never breaks the loop
            import logging  # noqa: PLC0415

            logging.getLogger("ract.loop_controller").warning(
                "probe scheduler run_once raised %s: %s; continuing without "
                "capability clamp",
                type(exc).__name__,
                exc,
            )
            try:
                from ract.trace.sink import emit as _emit_event  # noqa: PLC0415

                _emit_event(
                    "memory.probe_scheduler_error",
                    {
                        "error_type": type(exc).__name__,
                        "message": redaction.body(str(exc), 512),
                    },
                )
            except Exception:  # noqa: BLE001
                pass

    def _run_composed_retrieval(
        self,
        spec: Any,
        request: str,
        provider: Any,
        *,
        indexes: Any | None = None,
        **kwargs: Any,
    ) -> Any | None:
        """Dispatch a composed retrieval through the attached CompositionRunner.

        Returns the :class:`~ract.memory.composition_runner.PlaybookResult`
        (or the runner's own return type) on success. Returns None
        when no composition runner is attached OR when the required
        ``indexes`` bundle is missing (neither an explicit ``indexes``
        arg nor ``self.memory_indexes`` supplies one).

        The runner may be a callable (``run_playbook``-shaped
        function) or an object with a ``run_playbook`` method; both
        are supported so tests can inject a bare lambda.

        v0.5.1 wiring module_08 (Lens E MEM-E-04) closure.
        """
        if self.composition_runner is None:
            return None
        active_indexes = indexes if indexes is not None else self.memory_indexes
        if active_indexes is None:
            return None
        runner_call = self.composition_runner
        if hasattr(runner_call, "run_playbook") and not callable(runner_call):
            runner_call = runner_call.run_playbook
        elif hasattr(runner_call, "run_playbook") and callable(runner_call):
            # Object exposes both -- prefer explicit method to be safe.
            method = getattr(runner_call, "run_playbook", None)
            if method is not None:
                runner_call = method
        try:
            return runner_call(
                spec,
                request,
                self.memory_root or self.project_dir,
                provider,
                active_indexes,
                **kwargs,
            )
        except Exception as exc:  # noqa: BLE001
            import logging  # noqa: PLC0415

            logging.getLogger("ract.loop_controller").warning(
                "composition_runner raised %s: %s", type(exc).__name__, exc
            )
            try:
                from ract.trace.sink import emit as _emit_event  # noqa: PLC0415

                _emit_event(
                    "memory.composition_runner_error",
                    {
                        "error_type": type(exc).__name__,
                        "message": redaction.body(str(exc), 512),
                    },
                )
            except Exception:  # noqa: BLE001
                pass
            return None

    def _require_al1_signature(self, outcome: Any, *, gate_id: str) -> None:
        """Reject a gate outcome carrying an empty AL-1 signature.

        Delegates to
        :func:`ract.antilazy.pre_commit._require_gate_signature` — the
        loop-controller call site keeps the invariant tight so a
        future refactor that forgets to populate the field on a new
        enforce_gN cannot slip through unnoticed.
        """
        signature = getattr(outcome, "rootknot_signature", None)
        from ract.antilazy.pre_commit import (  # noqa: PLC0415
            _require_gate_signature,
        )

        _require_gate_signature(signature or "", gate_id=gate_id)

    def _run_completion_gates(self, iteration: LoopIteration):
        """Invoke ALM module_04's completion-path gates.

        Kept as a method so tests can monkeypatch it and so the
        substrate loop does not import ALM at module load time. Returns
        a ``CompletionGateOutcome`` or ``None`` when neither G7 nor G8
        was configured.
        """
        if self.companion is None and self.effort_estimate is None:
            return None
        from ract.antilazy.completion_gate import run_completion_gates

        state = self._loop_state
        visible_suite = state.suite if state is not None else None
        # A DualAcceptanceSuite exposes ``.visible``; a plain
        # AcceptanceSuite is its own visible half.
        if visible_suite is not None and hasattr(visible_suite, "visible"):
            visible_suite = visible_suite.visible

        # Extract a Patch from the iteration if one is present. In the
        # substrate v0.4 shape the ExecutionReport does not directly
        # produce a Patch; callers passing an effort_estimate typically
        # inject the diff via the `companion.final_diff_provider`
        # callback (see completion_gate docstring). Tests inject the
        # patch through the `_final_diff_for_gates` hook below.
        final_diff = self._final_diff_for_gates(iteration)
        if final_diff is None or visible_suite is None:
            return None

        return run_completion_gates(
            intent=iteration.intent,
            final_diff=final_diff,
            visible_suite=visible_suite,
            companion_bundle=self.companion,
            effort_estimate=self.effort_estimate,
            pre_change_workspace=self._pre_change_workspace_for_gates(),
            post_change_workspace=self._post_change_workspace_for_gates(),
        )

    def _run_iso_perturb_gate(self, iteration: LoopIteration):
        """Invoke ALM module_06's iso-perturbation gate.

        Kept as a method so tests can monkeypatch it and so the
        substrate loop does not import ALM at module load time.
        Returns an ``IsoPerturbGateOutcome`` or ``None`` when the
        bundle was not configured. The gate itself internally checks
        rule-like detection and returns ``blocks_complete=False`` for
        non-rule-like intents so this method's caller does not need
        to re-check.
        """
        if self.iso_perturb is None:
            return None
        from ract.antilazy.iso_perturb import run_iso_perturb_gate

        state = self._loop_state
        workspace = state.workspace if state is not None else None
        if workspace is None:
            return None
        original_solution = self._iso_perturb_original_solution(iteration)
        # v0.5.1 wiring module_06 (Lens G G-02) closure: use the
        # controller's canonical ambient -> marker -> basename resolver
        # so the iso-perturb telemetry is stamped with the same run_id
        # every other subsystem in this run sees. The prior hand-rolled
        # ``self.run_dir.name`` bypassed the ambient/marker precedence.
        run_id = self._resolve_run_id(state) if state is not None else None
        return run_iso_perturb_gate(
            intent=iteration.intent,
            workspace=workspace,
            original_solution=original_solution,
            bundle=self.iso_perturb,
            run_id=run_id,
        )

    def _iso_perturb_original_solution(self, iteration: LoopIteration) -> str | None:
        """Return the original solution text for the iso-perturbation gate.

        Overridden by tests. Default reads ``iteration.metrics`` for a
        ``"solution_text"`` entry the executor may have stashed there.
        Substrate v0.4 does not emit a canonical solution string; a
        follow-up (module_08 CLI migration) will wire this to the
        executor's diff-and-plan-text emitter. Until then the hook
        makes the gate testable without stubbing the entire executor.
        """
        if isinstance(iteration.metrics, dict):
            candidate = iteration.metrics.get("solution_text")
            if isinstance(candidate, str) and candidate:
                return candidate
        return None

    def _final_diff_for_gates(self, iteration: LoopIteration):
        """Return the final diff (``Patch``) for the completion gates.

        Overridden by tests. Default returns ``None`` (gates skipped).
        The substrate v0.4 executor does not yet produce a ``Patch``
        object; a follow-up module (module_08 CLI migration) will wire
        this to the executor's diff-emitter. Until then the hook makes
        the gates testable without stubbing the entire executor.
        """
        return None

    def _pre_change_workspace_for_gates(self):
        """Return the pre-change workspace for the runner (test hook)."""
        return self._baseline_snapshot

    def _post_change_workspace_for_gates(self):
        """Return the post-change workspace for the runner (test hook)."""
        return self._previous_snapshot

    @property
    def loop_state(self) -> LoopState | None:
        """The ``LoopState`` constructed at ``run()`` when a suite is set.

        Tests read ``controller.loop_state.suite`` to assert T1 is being
        driven by the suite substrate rather than the milestone oracle.
        """
        return self._loop_state

    def _load_or_generate_backlog(self, intent: str) -> list[Milestone] | None:
        """Load an existing backlog or ask the management LM to create one."""
        assert self.planner is not None
        existing = self.planner.load()
        if existing is not None:
            self._show_plan(existing, "resumed")
            self._plan_tax_words("tracked" if self._plan_is_tracked() else "own")
            return existing
        unread = getattr(self.planner, "last_unread", "")
        if isinstance(unread, str) and unread:
            kept = getattr(self.planner, "keep_unread", lambda: "")()
            aside = (
                f"kept as {kept}" if isinstance(kept, str) and kept else "left as is"
            )
            self._say_lines(
                ["backlog not read", f"{unread}; {aside}", "starting without it"]
            )
        try:
            from ract.ract_runner import repository_gate  # noqa: PLC0415

            # The repository's trust is decided before the heartbeat starts, so
            # its question is not printed over; the planner's own gate then
            # reuses the answer.
            with repository_gate(Path(self.config_path)), self._heartbeat():
                rooted = self.planner.generate_backlog(intent)
        except Exception as exc:  # noqa: BLE001
            self._say_no_plan(f"{type(exc).__name__}: {exc}")
            return None
        if not rooted.is_ok():
            self._say_no_plan(rooted.error or "the model gave no milestones")
            return None
        backlog = rooted.unwrap()
        # Saved and shown now, before iteration 1 runs, so a first iteration
        # that fails leaves the plan on disk and on the screen (FT-22).
        try:
            self.planner.save(backlog)
        except OSError as exc:
            print(f"[loop] the plan was not saved: {exc}", flush=True)
        self._show_plan(backlog, "saved")
        self._plan_tax_words("own")
        return backlog

    @staticmethod
    def _say_lines(parts: list[str]) -> None:
        """Print each part escaped and wrapped to at most 40 columns."""
        import textwrap

        from ract.session_events import safe_text

        lines: list[str] = []
        for part in parts:
            lines += textwrap.wrap(safe_text(part), width=40) or [""]
        print(chr(10).join(lines), flush=True)

    @classmethod
    def _say_no_plan(cls, reason: str) -> None:
        """Say that no milestone plan was made, in lines of at most 40 columns."""
        cls._say_lines(["no plan was made", reason, "the loop runs without milestones"])

    @staticmethod
    def _show_plan(backlog: list[Milestone], how: str) -> None:
        """Print the plan, one line per milestone, at most 40 columns each."""
        import textwrap

        from ract.session_events import safe_text

        try:
            count = len(backlog)
            word = "milestone" if count == 1 else "milestones"
            lines = [f"plan: {count} {word} {how}"]
            for number, milestone in enumerate(backlog, start=1):
                mark = "[x]" if milestone.status == "done" else "[ ]"
                text = safe_text(" ".join(str(milestone.description).split()))
                lines.append(
                    textwrap.shorten(
                        f"{mark} {number}. {text}", width=40, placeholder="..."
                    )
                )
            print(chr(10).join(lines), flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[loop] the plan could not be shown: {exc}", flush=True)

    def _say_iteration(self, index: int, milestone: Milestone | None) -> None:
        """Print one line when an iteration starts, at most 40 columns."""
        import textwrap

        from ract.session_events import safe_text

        line = f"iteration {index} of {self.max_iterations}"
        if milestone is not None:
            text = safe_text(" ".join(str(milestone.description).split()))
            line = f"{line}: {text}"
        print(textwrap.shorten(line, width=40, placeholder="..."), flush=True)

    @staticmethod
    def _heartbeat():  # noqa: ANN205
        """The single run's "waiting on model" heartbeat, for a model call here.

        The same ``Heartbeat`` timer and plain renderer a single run uses
        (``session_events``, ``session_render``), on a stream of its own, so a
        long model call in a loop is not silent.
        """
        from ract.session_events import EventStream, Heartbeat
        from ract.session_render import PlainRenderer

        def write(text: str) -> None:
            print(text, end="", flush=True)

        stream = EventStream(session="loop")
        stream.last_activity = float("-inf")
        stream.subscribe(PlainRenderer(write, width=40))
        return Heartbeat(
            stream, turn=None, waiting_on="model", interval=HEARTBEAT_SECONDS
        )

    def _start_milestone_budget(self, milestone: Milestone | None) -> None:
        """Say when the loop moves to a new milestone (FT-16).

        Every loop iteration is its own run, and every run starts with a
        fresh novelty budget (the harness builds it; LOOP_MILESTONE_BUDGET by
        default, a positive budget in ract.yaml wins), so a new milestone, and
        a retry of the same one, starts with nothing spent. Nothing is reset
        or written here; the line only tells the person the milestone
        changed. The iteration cap bounds how many fresh budgets a loop gets.
        """
        if milestone is None:
            return
        previous, self._budget_milestone = self._budget_milestone, milestone.id
        if previous is None or previous == milestone.id:
            return
        print(
            f"[loop] milestone {milestone.id}: novelty budget starts fresh",
            flush=True,
        )

    def _current_milestone(self) -> Milestone | None:
        """Return the next open milestone, if a backlog is active."""
        if self.backlog is None:
            return None
        return LoopPlanner.next_open(self.backlog)

    def _save_backlog(self) -> None:
        """Persist the current backlog, if any."""
        if self.planner is not None and self.backlog is not None:
            try:
                self.planner.save(self.backlog)
            except OSError as exc:  # StateDirRefused is an OSError
                self._say_lines(["backlog not saved", str(exc)])

    def _preflight_validate_tests(
        self, report: ExecutionReport | Plan | None
    ) -> list[PreflightIssue]:
        """Catch mechanical test defects before invoking pytest.

        LR:: A generated test with a syntax error or a missing ``import re``
        should not waste a full pytest call. The validator inspects the content
        the model produced, not the file on disk, so it catches problems even
        if the Executor has not yet written the artifact.
        """
        if not isinstance(report, ExecutionReport):
            return []
        return validate_report_tests(report)

    def _format_preflight_issues(self, issues: list[PreflightIssue]) -> str:
        """Return a concise, machine-readable description of preflight issues."""
        return "\n".join(f"{issue.path}: {issue.message}" for issue in issues)

    def _build_preflight_repair_prompt(self, issues: list[PreflightIssue]) -> str:
        """Construct a repair intent targeting the reported preflight defects."""
        details = self._format_preflight_issues(issues)
        return (
            f"[PREFLIGHT REPAIR - generated test artifact(s) failed mechanical "
            f"validation; {self.repair_attempts_remaining} attempt(s) remaining]\n\n"
            "Fix the following mechanical defects in the generated test file(s) "
            "and return only the corrected file(s). Do not change source files.\n"
            f"{details}"
        )

    def _build_strategic_clear_intent(
        self, last_decision: str, index: int, original_intent: str
    ) -> str:
        """Return a reset intent after a rollback streak.

        LR:: When the loop hits the same wall repeatedly, the cheapest recovery is
        to clear noisy memory (especially failure patterns) and restate the goal
        with an explicit instruction to try a different path.
        """
        return (
            f"[STRATEGIC CONTEXT CLEAR - iteration {index} ended with "
            f"'{last_decision}' for {self.strategic_clear_threshold} consecutive "
            "stagnant iterations. Error memory has been cleared.]\n\n"
            "Return to the original goal and constraints, ignore the previous "
            "stuck approach, and choose a materially different strategy.\n\n"
            f"Original intent: {original_intent}"
        )

    def _run_with_timeout(self, intent: str) -> Rooted[ExecutionReport | Plan]:
        """Call ``run_ract`` in a thread and enforce ``iteration_timeout``.

        LR:: A hung provider call must not stall the loop. Running each iteration
        in its own thread lets us cap wall-clock time and return a Rooted timeout
        failure instead of waiting forever.

        v0.5.1 wiring module_06 (Lens G G-01) closure: the worker call
        is wrapped in :func:`ract.runtime.run_with_ambient` so the
        ambient run_id bound by :meth:`run` at loop entry propagates
        into the :class:`concurrent.futures.ThreadPoolExecutor` worker.
        A bare :meth:`ThreadPoolExecutor.submit` does NOT inherit the
        caller's :class:`contextvars.ContextVar` values -- this is the
        exact hole ``run_with_ambient`` was written to close.
        """
        from ract.runtime import run_with_ambient

        from ract import undo_backup
        from ract.executor.substrate_adapter import remember_loop_files
        from ract.harness import collect_run_notes

        def run_and_note_turn(*args: Any, **kwargs: Any) -> Any:
            with (
                undo_backup.collect_turn_ids(self._own_turns),
                remember_loop_files(self._loop_added),
                collect_run_notes(self._run_notes),
            ):
                return run_ract(*args, **kwargs)

        with self._heartbeat(), ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                run_with_ambient(
                    run_and_note_turn,
                    self.config_path,
                    intent,
                    yolo=True,
                    allow_load_bearing_override=self.allow_load_bearing_override,
                    allow_novelty_overrun=self.allow_novelty_overrun,
                    novelty_default_budget=LOOP_MILESTONE_BUDGET,
                )
            )
            try:
                return future.result(timeout=self.iteration_timeout)
            except TimeoutError:
                return Rooted(
                    value=None,
                    assumption=(
                        "A single loop iteration completes within the configured timeout."
                    ),
                    confidence=0.0,
                    provenance=["loop_controller._run_with_timeout"],
                    error=f"Iteration timed out after {self.iteration_timeout}s.",
                )

    def _format_backlog(self) -> str:
        """Return a human-readable summary of the backlog."""
        if self.backlog is None:
            return ""
        lines: list[str] = ["Current backlog:"]
        for milestone in self.backlog:
            marker = "[x]" if milestone.status == "done" else "[ ]"
            lines.append(f"{marker} {milestone.id}: {milestone.description}")
        return "\n".join(lines)

    def _augment_intent(
        self,
        intent: str,
        iterations: list[LoopIteration],
        current_milestone: Milestone | None,
    ) -> str:
        """Prepend loop memory, backlog, and current milestone to the intent."""
        if self._repair_intent is not None:
            repair = self._repair_intent
            self._repair_intent = None
            return repair

        parts: list[str] = []
        if self.backlog is not None:
            parts.append(self._format_backlog())
        if current_milestone is not None:
            parts.append(
                "Current milestone to complete in this iteration:\n"
                f"  id: {current_milestone.id}\n"
                f"  description: {current_milestone.description}\n"
                f"  acceptance: {current_milestone.acceptance}"
            )
        if iterations:
            last = iterations[-1]
            passed: bool | str = last.test_returncode == 0
            if no_tests_yet(last.test_returncode, self.test_command):
                passed = "none yet"
            memory = (
                f"[Loop memory: iteration {last.index} ended with decision="
                f"'{last.decision}', quality_score={last.quality_score}, "
                f"tests_passed={passed}. "
                f"Reflection: {last.reflection}]"
            )
            parts.append(memory)

            feedback_parts: list[str] = []
            if last.error:
                feedback_parts.append(f"execution error: {last.error}")
            if last.test_summary:
                feedback_parts.append(f"test summary: {last.test_summary}")
            if feedback_parts:
                parts.append(
                    "[Previous iteration feedback]\n"
                    + "\n".join(f"- {part}" for part in feedback_parts)
                )
        signal = detect_tunneling(self._completed_families, self.tunneling_limit)
        if signal is not None:
            parts.append(build_diversity_prompt(signal, self.project_dir))

        error_summary = self._error_memory.summarize()
        if error_summary:
            parts.append(
                "[Error memory: avoid repeating these recent failure patterns]\n"
                f"{error_summary}"
            )

        if not parts:
            return intent
        return "\n\n".join(parts) + f"\n\n{intent}"

    def _run_tests(self) -> tuple[int | None, str, str]:
        """Run the project's test suite and return (returncode, summary, full_output).

        B-201: the tests run with the environment ``run_command`` gives a
        command (no provider key, no ``RACT_*`` name), and their output is
        redacted before it reaches the loop state and ``loop_report.json``.
        """
        from ract.redaction import redact
        from ract.security.command_sandbox import strict_refusal
        from ract.tools.command import command_env

        # V7-R09: the loop asks no question before this command, so once the
        # session holds external content it does not run (as the strict refusal).
        if external_content.asks(external_content.COMMAND):
            self._tests_refused = external_content.LOOP_NOT_RUN
            return None, external_content.LOOP_NOT_RUN, ""
        # V7-R08: this run has no sandboxed path; under strict it never runs.
        strict_why, _hint = strict_refusal(unconfined="the loop's test run")
        self._tests_refused = strict_why
        if strict_why:
            return None, strict_why, ""
        env, _digest = command_env([], "real", None)
        try:
            proc = subprocess.run(
                [self.python_executable, *self.test_command],
                stdin=subprocess.DEVNULL,
                cwd=self.project_dir,
                capture_output=True,
                timeout=300,
                env=env,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return None, "test runner unavailable or timed out", ""
        except OSError as exc:
            # The test command could not start (for example, no usable
            # standard input): not a failed test.
            return None, f"{TEST_RUN_NOT_STARTED} {exc}", ""
        full_output = redact(
            decode_child_output(proc.stdout or b"")
            + decode_child_output(proc.stderr or b"")
        )
        summary = full_output.strip().splitlines()[-1] if full_output else ""
        return proc.returncode, summary, full_output

    def _compute_quality_score(self, report: ExecutionReport | Plan | None) -> float:
        """Return the deterministic quality score for the iteration."""
        scorecard = QualityScorecard()
        if isinstance(report, Plan):
            return scorecard.compute_score(report)
        if isinstance(report, ExecutionReport):
            return scorecard.compute_score(report.plan)
        return 0.0

    def _reflect(
        self,
        index: int,
        error: str | None,
        test_returncode: int | None,
        quality_score: float,
        previous_score: float | None,
        ledger_message: str | None = None,
    ) -> str:
        """Produce a human-readable reflection on the iteration."""
        parts: list[str] = []
        if error:
            parts.append(f"execution failed: {error}")
        elif test_returncode is None:
            parts.append("tests could not be run")
        elif no_tests_yet(test_returncode, self.test_command):
            parts.append("tests: none yet (pytest collected no tests)")
        elif test_returncode != 0:
            parts.append("tests failed")
        else:
            parts.append("tests passed")

        if previous_score is not None:
            delta = round(quality_score - previous_score, 3)
            direction = (
                "improved" if delta > 0 else "regressed" if delta < 0 else "unchanged"
            )
            parts.append(
                f"quality score {direction} ({previous_score} -> {quality_score})"
            )
        else:
            parts.append(f"quality score {quality_score}")

        if ledger_message:
            parts.append(f"refactor ledger: {ledger_message}")

        return f"Iteration {index}: " + "; ".join(parts) + "."

    def _report_fingerprint(
        self, report: ExecutionReport | Plan | None
    ) -> tuple[tuple[str, str], ...] | None:
        """Return a stable, comparable fingerprint of generated artifact content.

        LR:: Two iterations are only truly identical if they produce the same
        artifact content. Comparing scores and filenames alone flags progress as
        stagnant when a model keeps improving the same file but the score hasn't
        moved yet.
        """
        if not isinstance(report, ExecutionReport):
            return None
        pairs: list[tuple[str, str]] = []
        for step_result in report.step_results:
            artifact = step_result.step.expected_artifact
            if artifact:
                pairs.append((artifact, step_result.content))
        return tuple(sorted(pairs))

    @staticmethod
    def _novelty_words(error: str) -> str:
        """The words the novelty guard gave for its refusal, or ""."""
        prefix = "Novelty budget exhausted: "
        if not error.startswith(prefix):
            return ""
        return error[len(prefix) :].partition(". Set `")[0].strip()

    @staticmethod
    def _with_tokens_used(
        metrics: dict[str, Any], used: tuple[int, ...]
    ) -> dict[str, Any]:
        """*metrics* with the tokens the model calls of the iteration used.

        A run that failed while planning has no report, so no step metrics,
        yet its model call was made and counts. The larger of the report's
        count and the counted usage wins; nothing is added twice.
        """
        tin, tout = used
        if tin + tout <= (metrics.get("total_tokens") or 0):
            return metrics
        return {
            **metrics,
            "total_input_tokens": tin,
            "total_output_tokens": tout,
            "total_tokens": tin + tout,
        }

    def _cause_of(self, decision: str, iteration: LoopIteration) -> TerminationCause:
        """The termination cause of a stop that ``_decide`` chose (B-122).

        ``done`` is T1. ``regression`` is T7 when the iteration produced no
        report because the provider call timed out, else T2. ``stop`` is the
        iteration budget (T5), or T2 when the refactor ledger refused the
        completion (the run did not reach a result it may keep). A ``stop``
        after a failed planning step is T10: nothing was changed.
        """
        if decision == "done":
            return TerminationCause.COMPLETE
        if decision == "stop" and self._planning_failed(iteration):
            return TerminationCause.PLANNING_FAILED
        if decision == "stop" and self._reply_refused(iteration):
            return TerminationCause.REPLY_REFUSED
        if decision == "stop" and self._planning_code(iteration) == 4:
            return TerminationCause.BUDGET_EXHAUSTED
        if decision == "regression":
            error = (iteration.error or "").lower()
            if iteration.report is None and (
                "timed out" in error
                or "timeout" in error
                or _waited(iteration.error) is not None
                or self._planning_code(iteration) == 6
            ):
                return TerminationCause.PROVIDER_TIMEOUT
            return TerminationCause.REGRESSED
        if self._ledger_breach_message() or iteration.tests_refused:
            return TerminationCause.REGRESSED
        return TerminationCause.BUDGET_EXHAUSTED

    @staticmethod
    def _planning_error(iteration: LoopIteration) -> bool:
        """True when the iteration has no report and the harness reports planning."""
        error = iteration.error or ""
        return iteration.report is None and error.startswith(PLANNING_FAILED_PREFIX)

    @classmethod
    def _planning_code(cls, iteration: LoopIteration) -> int | None:
        """The exit code the turn path gives a planning error, else None.

        The harness puts "Planning failed:" before every planning error, a
        token budget stop and a provider fault among them, so the prefix says
        nothing about the cause. A plan RACT refused as unusable carries
        ``PLAN_UNUSABLE_HINTS`` and is never classified by its words (they may
        quote the model). Any other planning error is classified by the turn
        path's own rules (4 budget, 5 interrupted, 6 provider, ...) on the
        words before any quoted model output; the rest is None.
        """
        from ract.session_turn import exit_code_for

        if not cls._planning_error(iteration) or cls._planning_failed(iteration):
            return None
        code = exit_code_for((iteration.error or "").split("It began:")[0])
        return code if code != 1 else None

    @classmethod
    def _planning_failed(cls, iteration: LoopIteration) -> bool:
        """True when RACT refused the model's plan as unusable (a structured hint)."""
        return cls._planning_error(iteration) and iteration.hint in PLAN_UNUSABLE_HINTS

    @staticmethod
    def _reply_refused(iteration: LoopIteration) -> bool:
        """True when RACT's own checks refused the model's reply (no report)."""
        return iteration.report is None and iteration.hint in REPLY_REFUSED_HINTS

    def _stop_words(
        self,
        cause: TerminationCause,
        iteration: LoopIteration,
        iterations: list[LoopIteration],
    ) -> str:
        """The loop summary of a stop; the two refusals say nothing was changed."""
        from ract.session_events import safe_text

        error = safe_text(iteration.error or "")
        if cause is TerminationCause.PLANNING_FAILED:
            reason = error[len(PLANNING_FAILED_PREFIX) :].strip()
            return f"planning failed: {reason}; nothing was changed"
        if cause is TerminationCause.REPLY_REFUSED and iteration.hint == HINT_PLAN_HELD:
            held = _plan_held_words(error)
            return f"plan guard held {held}; none of that plan ran"
        if (
            cause is TerminationCause.REPLY_REFUSED
            and iteration.hint == HINT_STEP_NO_CHANGE
        ):
            return f"{_no_change_words(error)}; nothing was applied"
        if cause is TerminationCause.REPLY_REFUSED:
            reason = error.replace(" Nothing was written.", "").strip().rstrip(".")
            by = _REFUSED_BY.get(iteration.hint or "")
            who = f" by {by}" if by else ""
            return (
                f"reply refused{who}: {reason}; nothing that step proposed was applied"
            )
        return self._summarize(iterations)

    def _decide(
        self,
        iteration: LoopIteration,
        stagnation_count: int,
        done_callback: Callable[[LoopIteration], bool] | None,
        last_iteration: LoopIteration | None,
    ) -> str:
        """Return the next decision: continue, done, stop, regression, or stagnant."""
        if iteration.report is None:
            if (
                self._planning_failed(iteration)
                or self._planning_code(iteration) == 4
                or self._reply_refused(iteration)
            ):
                # Planning failed, or RACT refused the reply, before anything
                # was written: not a worse result, so the loop stops here
                # (T10, T11) and says so.
                return "stop"
            return "regression"
        if iteration.tests_refused:
            # The refusal (the strict sandbox setting, or external content in
            # the session) holds for every later iteration too, so none of
            # them could be verified: stop here; the summary says why.
            return "stop"
        if (
            iteration.test_returncode is not None
            and iteration.test_returncode != 0
            and not no_tests_yet(iteration.test_returncode, self.test_command)
        ):
            if self._attempt_repair(iteration):
                return "continue"
            return "regression"
        if iteration.tests_fewer is not None:
            # Fewer passing tests than the iteration before: the work got worse.
            return "regression"
        # A quality score under the floor, or lower than the last one, is
        # shown in the reflection but never ends the loop by itself.

        if self._attempt_lint_repair():
            return "continue"

        if last_iteration is not None:
            previous_score = last_iteration.quality_score
            same_score = iteration.quality_score == previous_score
            same_content = self._report_fingerprint(
                iteration.report
            ) == self._report_fingerprint(last_iteration.report)
            if same_score and same_content:
                return "stagnant"

        # A goal or milestone that asks for tests is not complete while the
        # last run collected none: the loop goes on, or ends at the limit.
        if (
            done_callback is not None
            and done_callback(iteration)
            and not self._tests_wanted_but_none(iteration)
        ):
            ledger_message = self._ledger_breach_message()
            if ledger_message:
                return "stop"
            if iteration.tests_refused:
                # V7-R08: tests that never ran do not make a finished loop.
                return "stop"
            return "done"

        if iteration.index >= self.max_iterations:
            return "stop"

        return "continue"

    def _tests_wanted_but_none(self, iteration: LoopIteration) -> bool:
        """True when the run's last test run collected none (no tests yet) and
        the goal or any milestone of the plan asks for tests."""
        if not no_tests_yet(iteration.test_returncode, self.test_command):
            return False
        texts = [self._run_goal]
        for milestone in self.backlog or []:
            texts += [milestone.description, milestone.acceptance]
        return mentions_tests(*texts)

    def _attempt_repair(self, iteration: LoopIteration) -> bool:
        """Diagnose test failures and queue a repair intent if attempts remain."""
        if self.repair_attempts_remaining <= 0:
            return False
        if not iteration.test_output:
            return False

        rooted = self._failure_diagnoser.diagnose(iteration.test_output)
        if not rooted.is_ok():
            return False

        intent = rooted.unwrap()
        self.repair_attempts_remaining -= 1
        self._repair_intent = (
            f"[REPAIR ITERATION - {intent.summary}; "
            f"{self.repair_attempts_remaining} attempt(s) remaining]\n\n"
            f"{intent.prompt}"
        )
        return True

    def _attempt_lint_repair(self) -> bool:
        """Run lint/format checks and queue a repair intent if issues remain."""
        if self.repair_attempts_remaining <= 0:
            return False
        report = self._lint_repair.check()
        if report.passed or report.not_run:
            return False

        rooted = self._lint_repair.build_repair_prompt(report)
        if not rooted.is_ok():
            return False

        intent = rooted.unwrap()
        self.repair_attempts_remaining -= 1
        self._repair_intent = (
            f"[LINT/FIX ITERATION - {intent['summary']}; "
            f"{self.repair_attempts_remaining} attempt(s) remaining]\n\n"
            f"{intent['prompt']}"
        )
        return True

    def _summarize(self, iterations: list[LoopIteration]) -> str:
        """Produce a final summary of the loop run."""
        if not iterations:
            return "No iterations completed."
        last = iterations[-1]
        passed = sum(1 for it in iterations if it.test_returncode == 0)
        base = (
            f"Completed {len(iterations)} iterations; "
            f"{passed} with passing tests; "
            f"final quality score {last.quality_score}; "
            f"final decision '{last.decision}'."
        )
        ledger_message = self._ledger_breach_message()
        if ledger_message and last.decision == "stop":
            base += f" {ledger_message}"
        refused = next((it.tests_refused for it in iterations if it.tests_refused), "")
        if refused:
            cause = (
                "while the session holds external content (the loop asks no "
                "question before a command)"
                if refused == external_content.LOOP_NOT_RUN
                else "under the strict sandbox setting"
            )
            base += f" The tests did not run {cause}, so nothing was verified."
        return base

    def write_report(self, result: LoopResult, path: Path | str | None = None) -> Path:
        """Serialize the loop result to JSON for later review."""
        target = Path(path) if path else self.project_dir / ".ract" / "loop_report.json"
        check_state_path(target)  # B-213: never through a link
        target.parent.mkdir(parents=True, exist_ok=True)
        # An error or reflection can carry a config problem's words; they are
        # redacted before they are kept in the project folder.
        from ract.redaction import redact

        def kept(text: str | None) -> str | None:
            return redact(text) if isinstance(text, str) else text

        iterations_data = [
            {
                "index": it.index,
                "intent": it.intent,
                "test_returncode": it.test_returncode,
                "test_summary": it.test_summary,
                "test_output": it.test_output,
                "quality_score": it.quality_score,
                "reflection": kept(it.reflection),
                "decision": it.decision,
                "error": kept(it.error),
                "assumptions": it.assumptions,
                "repair_attempt": it.repair_attempt,
                "metrics": it.metrics,
                **(
                    {"no_tests_yet": True}
                    if no_tests_yet(it.test_returncode, self.test_command)
                    else {}
                ),
            }
            for it in result.iterations
        ]
        rollup: dict[str, Any] = {
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_tokens": 0,
            "total_cost": 0.0,
            "total_latency_ms": 0,
        }
        for it in result.iterations:
            m = it.metrics
            if not m:
                continue
            rollup["total_input_tokens"] += m.get("total_input_tokens", 0)
            rollup["total_output_tokens"] += m.get("total_output_tokens", 0)
            rollup["total_tokens"] += m.get("total_tokens", 0)
            rollup["total_cost"] += m.get("total_cost", 0.0)
            rollup["total_latency_ms"] += m.get("total_latency_ms", 0)
        rollup["total_cost"] = round(rollup["total_cost"], 6)
        data = {
            "final_decision": result.final_decision,
            "summary": kept(result.summary),
            "handshake_milestones": result.handshake_milestones,
            "metrics": rollup,
            "iterations": iterations_data,
        }
        notes = [*self._tax_notes, *self._run_notes]
        if notes:
            data["notes"] = notes
        # One writer for .ract/loop_report.json: the run_reporter export helper
        # (which re-checks the state path) writes the same JSON the old
        # write_text produced, so the two writers cannot disagree (B-213).
        from ract import run_reporter

        run_reporter.export_report(data, target)
        return target


# RACT v0.7.2 - Evidence and Replay
