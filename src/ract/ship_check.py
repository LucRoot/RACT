"""ract ship check: run the manifest's gates in phase order (v0.7 WP6, ADR-0052 D2, D3, V7-22).

Each gate ends in one word: ``pass``, ``fail``, ``warn`` or ``not_run``. A pass is never inferred:
a gate that could not run (it raised, a tool was missing, the network was refused) is ``not_run``.
A blocking gate passes only with ``pass``: a blocking ``fail``, ``not_run`` or ``warn`` fails the
check (ADR-0052: ``warn`` is never counted as a pass of a blocking gate). Exit codes (D3): 0 when
every blocking gate passed, 1 when a blocking gate failed or did not run, 2 when the manifest is
invalid or untrusted or the usage is wrong.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ract.ship_manifest import Gate, Manifest

WORDS: tuple[str, ...] = ("pass", "fail", "warn", "not_run")
EXIT_PASSED = 0
EXIT_FAILED = 1
EXIT_INVALID = 2


@dataclass(frozen=True)
class GateOutcome:
    """What a built-in gate returns: its word, its findings (``ract.finding/1``) and a note."""

    word: str
    findings: tuple[Any, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class GateResult:
    gate: Gate
    word: str
    duration_ms: int
    findings: tuple[Any, ...] = ()
    note: str = ""


@dataclass
class CheckResult:
    results: list[GateResult] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        # A blocking gate passes only with pass; warn is never a pass of one (ADR-0052).
        blocked = any(r.gate.blocking and r.word != "pass" for r in self.results)
        return EXIT_FAILED if blocked else EXIT_PASSED

    @property
    def passed(self) -> bool:
        return self.exit_code == EXIT_PASSED


BuiltinGate = Callable[[Path], GateOutcome]

# The built-in gates this build has, by id (ADR-0052, "Built-in gate ids"); filled at the end of
# this module from ract.ship_gates, which needs GateOutcome from here.
BUILTINS: dict[str, BuiltinGate] = {}
# Each gate's wall-clock budget: a gate past it is not_run ("ran out of time"), never pass.
GATE_SECONDS = 300.0
_DEADLINE: list[float] = []


class GateOutOfTime(BaseException):
    """A gate passed its time budget.

    A BaseException, like KeyboardInterrupt: a gate's own ``except Exception`` (an unreadable
    file counted as unread) must never catch it, so a budget that passes inside a try still
    ends the gate as ``not_run``.
    """


def check_deadline() -> None:
    """Called in each gate's loops: raises GateOutOfTime once the running gate's budget is spent."""
    if _DEADLINE and time.monotonic() >= _DEADLINE[-1]:
        raise GateOutOfTime("the gate ran out of time")


def seconds_left(cap: float) -> float:
    """The running gate's remaining budget, no more than ``cap`` (``cap`` when no gate runs)."""
    if not _DEADLINE:
        return cap
    return min(cap, _DEADLINE[-1] - time.monotonic())


def builtin_ids() -> frozenset[str]:
    return frozenset(BUILTINS)


def run_check(
    root: Path | str,
    manifest: Manifest,
    gates: Mapping[str, BuiltinGate] | None = None,
) -> CheckResult:
    """Run every gate of *manifest* in run order and record each one's word."""
    registry = BUILTINS if gates is None else gates
    result = CheckResult()
    for gate in manifest.ordered():
        started = time.monotonic()
        outcome = _run_gate(Path(root), gate, registry)
        result.results.append(
            GateResult(
                gate=gate,
                word=outcome.word,
                duration_ms=int((time.monotonic() - started) * 1000),
                findings=outcome.findings,
                note=outcome.note,
            )
        )
    return result


def _run_gate(
    root: Path, gate: Gate, registry: Mapping[str, BuiltinGate]
) -> GateOutcome:
    run = registry.get(gate.id)
    if run is None:
        return GateOutcome(
            "not_run", note=f"no built-in gate {gate.id!r} in this build"
        )
    _DEADLINE.append(time.monotonic() + GATE_SECONDS)
    try:
        outcome = run(root)
    except KeyboardInterrupt:
        raise
    except GateOutOfTime:
        return GateOutcome("not_run", note=f"ran out of time ({GATE_SECONDS:.0f} s)")
    except BaseException as exc:  # noqa: BLE001 -- a gate that could not run is not_run, never pass
        return GateOutcome(
            "not_run", note=f"the gate could not run: {type(exc).__name__}: {exc}"
        )
    finally:
        _DEADLINE.pop()
    if not isinstance(outcome, GateOutcome) or outcome.word not in WORDS:
        return GateOutcome("not_run", note="the gate gave no result word")
    return outcome


__all__ = [
    "BUILTINS",
    "BuiltinGate",
    "CheckResult",
    "EXIT_FAILED",
    "EXIT_INVALID",
    "EXIT_PASSED",
    "GateOutcome",
    "GateResult",
    "WORDS",
    "builtin_ids",
    "run_check",
]


from ract.ship_gates import GATES as _GATES  # noqa: E402 -- the gates need GateOutcome above

BUILTINS.update(_GATES)
