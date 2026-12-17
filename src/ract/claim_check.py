"""Claims of passing checks, held against the harness's own receipts (V7-R11).

LR:: A model's "the tests pass" is a sentence, not a run. The harness keeps
a receipt for every command it runs (kind, command, exit code, start time,
test counts, and how many changes the turn had made when it ran). A claim
that tests pass, lint is clean or a build works is backed only by a passing
receipt of the same kind recorded after the last change; anything else is
"not verified", with the reason in plain words, and the session records it
as a ``claim.unverified`` event. A claim in a step summary sends the harness
to run the check itself, through the same tier-3 path as any command: the
grant must hold, the operator is asked in ``ask`` mode, and with nobody to
ask nothing runs. The run is the receipt; the model's sentence never is.

Only the harness's own run in the read-only copy of the step's result
(``check_copy``, ``checked_copy`` on the record) is a receipt. A run the
model asked for, even a passing one after the last change, is progress
information and backs nothing. At the end of every step that worked with
the tools the harness runs the grant's test rule in the copy, held-out
checks included, whether or not the summary claims anything: that run is
the step's acceptance check.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ract import turn_context, turn_summary

# Kinds the harness can run again itself; "any" names no check to run.
RERUN_KINDS = ("tests", "lint", "build")

_NOUN = {"tests": "test", "lint": "lint", "build": "build", "any": "check"}

Reason = str  # "no_receipt", "stale" or "failed"

# A check never runs in place: without a copy the tools cannot write, it is not run.
NO_COPY = "not run: no copy the tools cannot write could be made: "
# What ``rerun`` says when tier 3 is off: no tier-3 context for the step, or a
# grant that exists and does not hold (then followed by the grant's reason).
TIER3_NO_CONTEXT = "tier 3 is off for this step"
TIER3_OFF_PREFIX = "tier 3 is off: "


@dataclass(frozen=True)
class ClaimCheck:
    """One claim, where it was made, and what the harness's receipts say of it."""

    claim: str
    kind: str
    text: str
    source: str
    backed: bool
    reason: Reason | None = None
    why: str = ""
    receipt: str | None = None
    # True when no run of the harness's could change the answer here.
    final: bool = False

    def to_event(self) -> dict[str, Any]:
        """The ``claim.unverified`` data, or an item of ``claim_checks``."""
        from ract.redaction import redact
        from ract.session_events import safe_text

        cap = turn_summary.CLAIM_TEXT_CAP
        # Redacted first, then cut: a key cut in half no longer looks like one.
        text = safe_text(redact(self.text))
        if len(text) > cap:
            text = text[: cap - 3].rstrip() + "..."
        return {
            "claim": self.claim,
            "kind": self.kind,
            "text": text,
            "source": safe_text(redact(self.source)),
            "backed": self.backed,
            "reason": self.reason,
            "why": safe_text(redact(self.why)),
            "receipt": (
                None if self.receipt is None else safe_text(redact(self.receipt))
            ),
        }


def _command(result: Any) -> str:
    return " ".join(str(part) for part in getattr(result, "argv", []) or [])


def _real(result: Any) -> bool:
    """A run by a real runner that the harness made in its check copy."""
    return getattr(result, "runner", "fake") != "fake" and bool(
        getattr(result, "checked_copy", False)
    )


def _passed(result: Any) -> bool:
    return bool(getattr(result, "passed", False))


def evaluate(
    claim: str,
    text: str,
    receipts: Iterable[tuple[str, Any, int]],
    changes_now: int,
    source: str,
) -> ClaimCheck:
    """The claim against *receipts*, as (kind, result, changes seen), now.

    Backed only when the last real run of the claim's kind that saw every
    change (``changes seen == changes_now``) passed. A claim of kind
    ``any`` ("verified", "all checks pass") counts test, lint and build runs
    only, never another command such as a push. A run by the scripted runner
    is never a receipt, and neither is a run the model asked for: only the
    harness's own run in the check copy is.
    """
    kind = turn_summary.CLAIM_KINDS.get(claim, "any")
    noun = _NOUN.get(kind, "check")
    real = [
        (seen, result)
        for run_kind, result, seen in receipts
        if _real(result)
        and (run_kind == kind or (kind == "any" and run_kind in RERUN_KINDS))
    ]
    current = [result for seen, result in real if seen == changes_now]
    unknown = str(getattr(current[-1], "changes_unknown", "") or "") if current else ""
    if current and _passed(current[-1]) and unknown:
        why = (
            f"RACT could not tell which files the {noun} run changed ({unknown}), "
            "so no run is a receipt here"
        )
        return ClaimCheck(
            claim, kind, text, source, False, "no_receipt", why, final=True
        )
    if current and _passed(current[-1]):
        return ClaimCheck(
            claim, kind, text, source, True, receipt=_command(current[-1])
        )
    if current:
        why = f"the {noun} run after the last change failed"
        return ClaimCheck(claim, kind, text, source, False, "failed", why)
    if any(_passed(result) for _seen, result in real):
        why = f"the last passing {noun} run came before a later change"
        return ClaimCheck(claim, kind, text, source, False, "stale", why)
    why = "nothing in this turn checked that"
    return ClaimCheck(claim, kind, text, source, False, "no_receipt", why)


def check(
    found: Iterable[tuple[str, str]],
    receipts: Iterable[tuple[str, Any, int]],
    changes_now: int,
    source: str,
) -> list[ClaimCheck]:
    """Each (claim, sentence) in *found*, evaluated against *receipts*."""
    kept = list(receipts)
    return [evaluate(claim, text, kept, changes_now, source) for claim, text in found]


def with_note(checks: list[ClaimCheck], notes: dict[str, str]) -> list[ClaimCheck]:
    """Unbacked checks with why the harness could not run their kind."""
    out: list[ClaimCheck] = []
    for item in checks:
        note = notes.get(item.kind, "")
        if item.backed or not note:
            out.append(item)
            continue
        noun = _NOUN.get(item.kind, "check")
        out.append(
            replace(item, why=f"{item.why}; the harness did not run the {noun}: {note}")
        )
    return out


def rerun(root: Path, kind: str, *, acceptance: bool = False) -> str:
    """Run the *kind* check under the step's tier-3 context; "" when it ran.

    The same path as the model's own ``run_tests`` or ``run_lint`` call
    (``tests_tool.run_under_rule``): the grant must hold, the matcher
    decides, the operator is asked in ``ask`` mode, and the grant is checked
    again before the run. Otherwise nothing runs and the plain reason is
    returned. It never raises. The run is in a read-only copy of *root* that
    the tools cannot write (``check_copy``); without one nothing runs.
    """
    from ract import check_copy
    from ract.policy import tier3
    from ract.tools import ToolRefused
    from ract.tools.tests_tool import _test_rule, run_under_rule
    from ract.tools.verifier_tools import rule_for

    if turn_context.cancelled() or turn_context.stop_requested():
        return "the turn was stopped"
    ctx = tier3.current()
    if ctx is None:
        return TIER3_NO_CONTEXT
    try:
        ctx.check_pin()
        if not ctx.grant.holds or ctx.grant.policy is None:
            return f"{TIER3_OFF_PREFIX}{ctx.grant.reason}"
        policy = ctx.grant.policy
        rule = _test_rule(policy) if kind == "tests" else rule_for(policy, kind)
        if rule is None:
            return f"the grant has no {_NOUN.get(kind, kind)} rule"
        if ctx.approve is None:
            return "nobody can answer the tier-3 question here"
        # Held-out checks are not in a step's worktree; the copy takes them
        # from the project itself.
        project = getattr(ctx, "project", None)
        with check_copy.snapshot(
            Path(root),
            "step acceptance" if acceptance else f"claim: {kind}",
            held_from=project,
        ) as copy:
            if not copy.made:
                return NO_COPY + copy.reason
            run_under_rule(
                Path(root),
                ctx,
                rule,
                list(rule.argv),
                (
                    "RACT runs the project's tests itself to accept the step"
                    if acceptance
                    else "the model's summary claims this passes; RACT runs it to check"
                ),
                kind=kind,
                refused_hint="the harness runs the grant's rule as written",
                notes=[
                    "RACT runs this itself: the step's acceptance check"
                    if acceptance
                    else "RACT runs this itself to check a claim in the model's "
                    "summary",
                    "it runs in a read-only copy of the folder that the model's "
                    "tools cannot write",
                ],
            )
    except ToolRefused as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 - a check that cannot run is not a pass
        print(f"[claim_check] the {kind} check did not run: {exc}", flush=True)
        return f"the {_NOUN.get(kind, kind)} run could not start ({type(exc).__name__})"
    return ""


@dataclass(frozen=True)
class Acceptance:
    """The step's acceptance check: ``passed``, ``failed`` or ``not_run``, and why."""

    status: str
    why: str = ""


def accept_step(root: Path | None) -> Acceptance:
    """Run the step's acceptance check: the grant's test rule, in the check copy.

    Called by the executor at the end of every step that worked with the
    tools, with the step's tier-3 context bound. The harness runs it itself,
    asked like any tier-3 command (``rerun``), in the read-only copy with
    the project's held-out checks. The result decides the step: ``failed``
    fails it and nothing is applied; ``not_run`` (tier 3 off, no test rule,
    declined, nobody to ask, no copy, the scripted runner, or a pytest run
    that collected no tests) leaves it unverified, with the reason. It never
    raises.
    """
    if root is None:
        return Acceptance("not_run", "the step has no folder")
    try:
        from ract.policy import tier3

        ctx = tier3.current()
        before = len(ctx.runs) if ctx is not None else 0
        why = rerun(root, "tests", acceptance=True)
        if why:
            return Acceptance("not_run", why)
        run = ctx.runs[-1] if ctx is not None and len(ctx.runs) > before else None
        if run is None:
            return Acceptance("not_run", "the check recorded no run")
        if not _real(run):
            return Acceptance("not_run", "the scripted runner answered; no command ran")
        if _passed(run):
            return Acceptance("passed")
        if getattr(run, "exit_code", None) == 5 and "no tests ran" in str(
            getattr(run, "stdout", "") or ""
        ):
            # pytest's "no tests ran": nothing was checked, so nothing failed.
            return Acceptance("not_run", "the test rule ran and collected no tests")
        killed = getattr(run, "killed_by", None)
        ended = (
            f"was stopped ({killed})"
            if killed
            else f"ended with exit {getattr(run, 'exit_code', None)}"
        )
        return Acceptance("failed", f"{_command(run)} {ended}")
    except Exception as exc:  # noqa: BLE001 - a check that cannot run is not a pass
        print(f"[claim_check] the acceptance check did not run: {exc}", flush=True)
        return Acceptance(
            "not_run", f"the check could not start ({type(exc).__name__})"
        )


def check_step(
    root: Path | None, text: str, source: str, *, acceptance_note: str = ""
) -> list[ClaimCheck]:
    """Check the claims in a step's summary, running the check where it can.

    Called by the executor when a step's tool loop ends, with the step's
    tier-3 context bound, for every step (the summary of a step that writes
    one file is not shown, and is checked all the same), after
    ``accept_step`` ran the tests; *acceptance_note* is why that run did not
    happen, if it did not. Each claimed lint or build kind without a
    receipt is run the same way once; a kind whose run after the last
    change already failed is not run again. The checks are kept on the turn
    for its summary. Without a turn that keeps runs nothing is checked. It
    never raises.
    """
    try:
        if not turn_context.recording_runs():
            return []
        notes: dict[str, str] = {}
        if acceptance_note:
            notes["tests"] = acceptance_note
        found = turn_summary.claim_sentences(text)
        if not found:
            return []
        checks = check(
            found, turn_context.runs_so_far(), turn_context.changes_made(), source
        )
        for kind in dict.fromkeys(
            item.kind
            for item in checks
            if not item.backed
            and not item.final
            and item.reason != "failed"
            and item.kind in RERUN_KINDS
            and item.kind != "tests"
            and item.kind not in notes
        ):
            notes[kind] = rerun(root, kind) if root is not None else "no folder"
        if notes:
            checks = with_note(
                check(
                    found,
                    turn_context.runs_so_far(),
                    turn_context.changes_made(),
                    source,
                ),
                notes,
            )
        turn_context.note_claims(checks)
        return checks
    except Exception as exc:  # noqa: BLE001 - a claim check never stops the step
        print(f"[claim_check] the step's claims were not checked: {exc}", flush=True)
        return []


__all__ = [
    "RERUN_KINDS",
    "Acceptance",
    "ClaimCheck",
    "accept_step",
    "check",
    "check_step",
    "evaluate",
    "rerun",
    "with_note",
]
