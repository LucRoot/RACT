"""J4: a request that names a failing test ends with that test run (B-112, B-023).

LR:: After a turn that changed files for a request naming a test (a test
file or node id, or "the test fails"), the session runs the named tests
through ``run_tests``: under the project's grant, asked at the terminal,
with the grant's test rule and the node ids the request names (the whole
rule when it names none), in a read-only copy of the project that the
model's tools cannot write (``ract.check_copy``). The runs become the turn's verification. When
nothing can run (no grant that holds, nobody to answer, a no), the reason
is kept for the summary's "not verified" line. A run by the scripted
runner never verifies a turn.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

_NODE = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*test[\w.-]*\.py(?:::[\w\[\]-]+)*)")


def named_selectors(intent: str) -> list[str]:
    """The test paths and node ids *intent* names, in order, once each."""
    return list(dict.fromkeys(m.group(1) for m in _NODE.finditer(intent or "")))


def run_named_tests(
    project: Path | str,
    intent: str,
    approve: Callable[[dict[str, Any]], bool] | None,
    runner: Any = None,
    expected_pin: str | None = None,
    *,
    mode: str = "ask",
    session_approvals: Any = None,
) -> tuple[list[Any], str]:
    """Run the tests *intent* names; the results, and why nothing ran when nothing did."""
    from ract import check_copy, claim_check
    from ract.policy import tier3
    from ract.tools import run_tool
    from ract.tools.tests_tool import RUN_TESTS

    project = Path(project)
    ctx = tier3.for_project(
        project,
        approve,
        runner,
        expected_pin=expected_pin,
        mode=mode,
        session_approvals=session_approvals,
    )
    if not ctx.grant.holds:
        return [], f"tier 3 is off: {ctx.grant.reason}"
    if approve is None:
        return [], "nobody can answer the tier-3 question here"
    # The run is in a read-only copy the tools cannot write; never in place.
    with tier3.bound(ctx), check_copy.snapshot(project, "named tests") as copy:
        if not copy.made:
            return [], claim_check.NO_COPY + copy.reason
        rooted = run_tool(
            project,
            RUN_TESTS.name,
            {
                "selectors": named_selectors(intent),
                "reason": "the request names this test; RACT runs it to check the turn",
            },
        )
    if not rooted.is_ok():
        return list(ctx.runs), (rooted.error or "the test did not run").removeprefix(
            "run_tests refused: "
        )
    return list(ctx.runs), ""


def rerun_claimed_check(
    project: Path | str,
    kind: str,
    approve: Callable[[dict[str, Any]], bool] | None,
    runner: Any = None,
    expected_pin: str | None = None,
    *,
    mode: str = "ask",
    session_approvals: Any = None,
) -> tuple[list[Any], str]:
    """V7-R11: run the grant's *kind* rule because the turn's answer claims it passes.

    The same tier-3 path as every command (``claim_check.rerun``): the grant
    must hold, the operator is asked in ``ask`` mode, and with nobody to ask
    nothing runs. The runs, and why nothing ran when nothing did.
    """
    from ract import claim_check
    from ract.policy import tier3

    project = Path(project)
    ctx = tier3.for_project(
        project,
        approve,
        runner,
        expected_pin=expected_pin,
        mode=mode,
        session_approvals=session_approvals,
    )
    with tier3.bound(ctx):
        why = claim_check.rerun(project, kind)
    return list(ctx.runs), why


__all__ = ["named_selectors", "rerun_claimed_check", "run_named_tests"]
