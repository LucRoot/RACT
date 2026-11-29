"""ract ship check: run the manifest's gates in phase order (v0.7 WP6, ADR-0052 D2, D3, V7-22).

Each gate ends in one word: ``pass``, ``fail``, ``warn`` or ``not_run``. A pass is never inferred:
a gate that could not run (it raised, a tool was missing, the network was refused) is ``not_run``.
A blocking gate passes only with ``pass``: a blocking ``fail``, ``not_run`` or ``warn`` fails the
check (ADR-0052: ``warn`` is never counted as a pass of a blocking gate). Exit codes (D3): 0 when
every blocking gate passed, 1 when a blocking gate failed or did not run, 2 when the manifest is
invalid or untrusted or the usage is wrong.
"""

from __future__ import annotations

import contextvars
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ract.security.command_sandbox import StrictRefused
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
    # An adapter gate's network use: "used", "none" or "refused"; empty for the others.
    network: str = ""


@dataclass(frozen=True)
class GateResult:
    gate: Gate
    word: str
    duration_ms: int
    findings: tuple[Any, ...] = ()
    note: str = ""
    network: str = ""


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
# Whether the running check may start a command the repository's configuration names
# (a command gate, the coverage and mutation commands in ract.yaml): the operator's
# --allow-commands for this invocation, set by run_check for its own context. A new
# thread or a call outside a check sees the default, no.
_COMMANDS_ALLOWED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ract_ship_commands_allowed", default=False
)


class CommandNotAllowed(Exception):
    """A command from the repository's configuration may not start in this check."""


def commands_note(gate_id: str) -> str:
    """The plain reason a gate that runs the project's own command is not run."""
    return (
        f"the gate {gate_id!r} runs the project's own command; pass "
        "--allow-commands to run it"
    )


def network_off_note(off_because: str) -> str:
    """The plain reason a command gate is not run while the network is off."""
    return f"the network is off ({off_because}), so this gate's command does not run"


def repository_command_refusal(gate_id: str) -> str | None:
    """Why a command from the repository's configuration may not start, or None.

    A repository's ract.yaml and ract.ship.yaml are outside input: a command
    either names runs only with --allow-commands for this check, and never
    while the network is off by policy. Outside a check nothing is allowed.
    """
    if _COMMANDS_ALLOWED.get() is not True:
        return commands_note(gate_id)
    from ract.egress_ledger import network_off

    off_because = network_off()
    if off_because:
        return network_off_note(off_because)
    return None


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
    *,
    allow_commands: bool = False,
    adapters: Any = None,
    allow_network: Iterable[str] = (),
) -> CheckResult:
    """Run every gate of *manifest* in run order and record each one's word.

    A command gate, the coverage and mutation commands and a repository
    adapter run only when *allow_commands* is exactly True: the operator typed
    the ship command, and a command gate runs the project's own program, so it
    needs that second, explicit yes (ADR-0052 D6).

    An adapter gate runs the verifier adapter of its id from *adapters* (a
    ``ract.verifier_adapters.AdapterSet`` whose repository definitions the
    caller has trusted); without one, only the built-in adapters are known.
    *allow_network* names the adapters the operator let use the network.
    """
    registry = BUILTINS if gates is None else gates
    allowed_network = frozenset(allow_network)
    result = CheckResult()
    with commands_allowed(allow_commands):
        _run_each(
            root, manifest, registry, result, allow_commands, adapters, allowed_network
        )
    return result


@contextmanager
def commands_allowed(allow: bool) -> Iterator[None]:
    """Inside the block, a command from the repository's configuration may start
    only when *allow* is exactly True (the operator's --allow-commands)."""
    token = _COMMANDS_ALLOWED.set(allow is True)
    try:
        yield
    finally:
        _COMMANDS_ALLOWED.reset(token)


def _run_each(
    root: Path | str,
    manifest: Manifest,
    registry: Mapping[str, BuiltinGate],
    result: CheckResult,
    allow_commands: bool,
    adapters: Any,
    allowed_network: frozenset[str],
) -> None:
    for gate in manifest.ordered():
        started = time.monotonic()
        if gate.kind == "command" and allow_commands is not True:
            outcome = GateOutcome("not_run", note=commands_note(gate.id))
        elif (
            gate.kind == "adapter"
            and allow_commands is not True
            and _from_repository(gate, adapters)
        ):
            outcome = GateOutcome(
                "not_run",
                note=(
                    f"the gate {gate.id!r} runs a tool the repository's adapter "
                    "definition names; pass --allow-commands to run it"
                ),
            )
        elif gate.kind == "adapter":
            outcome = _run_adapter(Path(root), gate, adapters, allowed_network)
        else:
            outcome = _run_gate(Path(root), gate, registry)
        result.results.append(
            GateResult(
                gate=gate,
                word=outcome.word,
                duration_ms=int((time.monotonic() - started) * 1000),
                findings=outcome.findings,
                note=outcome.note,
                network=outcome.network,
            )
        )


def _from_repository(gate: Gate, adapters: Any) -> bool:
    """True unless the adapter gate's id is a built-in definition (package data).

    A repository's definition runs a tool the repository chose, with
    arguments it chose, so it needs --allow-commands like a command gate.
    A gate whose adapter is not found at all is treated as the repository's.
    """
    if adapters is None:
        from ract import verifier_adapters

        return gate.id not in verifier_adapters.builtin_definitions()
    return gate.id not in adapters.builtin


def _run_adapter(
    root: Path, gate: Gate, adapters: Any, allow_network: frozenset[str]
) -> GateOutcome:
    """An adapter gate, under the same budget and the same not_run rules as a built-in."""
    from ract import verifier_adapters

    _DEADLINE.append(time.monotonic() + GATE_SECONDS)
    try:
        chosen = adapters if adapters is not None else verifier_adapters.load_adapters()
        outcome = verifier_adapters.run_adapter_gate(
            root, gate.id, chosen, allow_network
        )
    except KeyboardInterrupt:
        raise
    except GateOutOfTime:
        return GateOutcome("not_run", note=f"ran out of time ({GATE_SECONDS:.0f} s)")
    except StrictRefused as exc:
        return GateOutcome("not_run", note=str(exc))
    except BaseException as exc:  # noqa: BLE001 -- a gate that could not run is not_run, never pass
        return GateOutcome(
            "not_run", note=f"the adapter could not run: {type(exc).__name__}"
        )
    finally:
        _DEADLINE.pop()
    if not isinstance(outcome, GateOutcome) or outcome.word not in WORDS:
        return GateOutcome("not_run", note="the adapter gave no result word")
    return outcome


def _run_gate(
    root: Path, gate: Gate, registry: Mapping[str, BuiltinGate]
) -> GateOutcome:
    if gate.kind == "command":
        # A command gate is not_run when the process is offline by policy: a
        # program the project ships may not reach the network when the
        # operator switched the network off.
        from ract.egress_ledger import network_off

        off_because = network_off()
        if off_because:
            return GateOutcome("not_run", note=network_off_note(off_because))
        # V7-R08: a command gate has no sandboxed path; under strict it never runs.
        from ract.security.command_sandbox import strict_refusal

        strict_why, _hint = strict_refusal(unconfined="a ship command gate")
        if strict_why:
            return GateOutcome("not_run", note=strict_why)
        try:
            return _run_command_gate(root, gate)
        except KeyboardInterrupt:
            raise
        except GateOutOfTime:
            raise
        except (StrictRefused, CommandNotAllowed) as exc:
            return GateOutcome("not_run", note=str(exc))
        except BaseException as exc:  # noqa: BLE001 -- a gate that could not run is not_run, never pass
            return GateOutcome(
                "not_run", note=f"the gate could not run: {type(exc).__name__}"
            )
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
    except (StrictRefused, CommandNotAllowed) as exc:
        return GateOutcome("not_run", note=str(exc))
    except BaseException as exc:  # noqa: BLE001 -- a gate that could not run is not_run, never pass
        return GateOutcome(
            "not_run", note=f"the gate could not run: {type(exc).__name__}: {exc}"
        )
    finally:
        _DEADLINE.pop()
    if not isinstance(outcome, GateOutcome) or outcome.word not in WORDS:
        return GateOutcome("not_run", note="the gate gave no result word")
    return outcome


def _run_command_gate(root: Path, gate: Gate) -> GateOutcome:
    """Run a command gate's argv inside the project, bounded and scrubbed.

    The command is the argv the manifest declared (a shell string is refused
    at load time). The environment is the scrubbed sandbox environment, the
    working directory is the project, the run has a five-minute limit and a
    1 MiB output cap, and a non-zero exit fails the gate with the exit code
    in the note. Nothing from the output is trusted or shown raw.
    """
    from ract.ship_gates_more import _run_bounded_command
    from ract.ship_finding import Finding

    code, out, err = _run_bounded_command(root, list(gate.command), gate_id=gate.id)
    if code == 0:
        from ract.session_events import safe_text

        excerpt = safe_text((out or err).strip().replace("\n", " "))[:160]
        note = "the command exited 0" + (f": {excerpt}" if excerpt else "")
        return GateOutcome("pass", (), note)
    from ract.session_events import safe_text

    note = f"the command exited {code}: {safe_text((err or out).strip().replace(chr(10), ' '))[:160]}"
    finding = Finding(
        id=f"{gate.id}:command:{code}",
        source=f"command:{gate.id}",
        severity="high",
        category="command gate failed",
        file="(command output)",
        line=0,
        evidence_ref="path:(command output):1",
        remediation="run the command yourself to see why it failed",
        confidence="high",
        tool="command",
        tool_version="argv",
        config_hash="",
        offline=True,
        network_used=False,
    )
    return GateOutcome("fail", (finding,), note)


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
