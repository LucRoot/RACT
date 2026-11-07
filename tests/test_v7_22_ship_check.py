"""V7-22 (ADR-0052 D2, D3): the phase runner, the four words and the check's exit code."""

from __future__ import annotations

from pathlib import Path

from ract.ship_check import EXIT_FAILED, EXIT_PASSED, GateOutcome, run_check
from ract.ship_manifest import parse_manifest


def _manifest(*gates: tuple[str, str, bool]):
    text = "gates:\n" + "".join(
        f"  - id: {g}\n    phase: {p}\n    kind: builtin\n    blocking: {str(b).lower()}\n"
        for g, p, b in gates
    )
    known = frozenset(g for g, _, _ in gates)
    return parse_manifest(text.encode("utf-8"), Path("ract.ship.yaml"), known)


def test_gates_run_in_phase_order_and_each_ends_in_a_word(tmp_path: Path) -> None:
    ran: list[str] = []

    def gate(word: str, name: str):
        def run(root: Path) -> GateOutcome:
            ran.append(name)
            return GateOutcome(word)

        return run

    manifest = _manifest(("late", "artifact", True), ("early", "static", True))
    result = run_check(
        tmp_path,
        manifest,
        {"late": gate("pass", "late"), "early": gate("pass", "early")},
    )
    assert ran == ["early", "late"]
    assert [r.word for r in result.results] == ["pass", "pass"]
    assert result.exit_code == EXIT_PASSED and result.passed


def test_a_blocking_failure_fails_and_a_non_blocking_one_does_not(
    tmp_path: Path,
) -> None:
    manifest = _manifest(("a", "static", True), ("b", "test", False))
    fails_b = run_check(
        tmp_path,
        manifest,
        {"a": lambda r: GateOutcome("pass"), "b": lambda r: GateOutcome("fail")},
    )
    assert fails_b.exit_code == EXIT_PASSED
    fails_a = run_check(
        tmp_path,
        manifest,
        {"a": lambda r: GateOutcome("fail"), "b": lambda r: GateOutcome("pass")},
    )
    assert fails_a.exit_code == EXIT_FAILED


def test_a_pass_is_never_inferred(tmp_path: Path) -> None:
    """A gate that raises, is missing, or gives no word is not_run; blocking not_run fails."""

    def broken(root: Path) -> GateOutcome:
        raise FileNotFoundError("the tool is not installed")

    manifest = _manifest(
        ("raises", "static", True),
        ("missing", "test", True),
        ("wordless", "build", True),
    )
    result = run_check(
        tmp_path, manifest, {"raises": broken, "wordless": lambda r: None}
    )
    assert [(r.gate.id, r.word) for r in result.results] == [
        ("raises", "not_run"),
        ("wordless", "not_run"),
        ("missing", "not_run"),
    ]
    assert "FileNotFoundError" in result.results[0].note
    assert result.exit_code == EXIT_FAILED


def test_an_advisory_warning_never_fails_the_check(tmp_path: Path) -> None:
    manifest = _manifest(("a", "static", False))
    assert (
        run_check(tmp_path, manifest, {"a": lambda r: GateOutcome("warn")}).exit_code
        == EXIT_PASSED
    )


def test_a_blocking_warning_is_not_a_pass(tmp_path: Path) -> None:
    """Fresh reader (V7-22) P1: D-205 Q2, warn is never counted as a pass of a blocking gate."""
    blocking = _manifest(("a", "static", True))
    advisory = _manifest(("a", "static", False))
    warn = {"a": lambda r: GateOutcome("warn")}
    assert run_check(tmp_path, blocking, warn).exit_code == EXIT_FAILED
    assert run_check(tmp_path, advisory, warn).exit_code == EXIT_PASSED


def test_a_gate_that_exits_the_process_is_not_run(tmp_path: Path) -> None:
    """Fresh reader (V7-22) P3: SystemExit from a gate is not_run, never an inferred pass."""
    import sys

    manifest = _manifest(("a", "static", True))
    result = run_check(tmp_path, manifest, {"a": lambda r: sys.exit(0)})
    assert result.results[0].word == "not_run" and result.exit_code == EXIT_FAILED
