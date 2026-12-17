"""FT-05: a turn whose test claim is unverified because tier 3 is off says how to turn it on.

The claim check names the reason in the claim's ``why`` ("the harness did not run
the tests: tier 3 is off: ..."). The turn then records ``grant_line`` and the
verdict prints the one command that lets RACT run the tests. No test here lets a
model create or approve a grant: the line only names the command a person runs.
"""

from __future__ import annotations

from ract import session_turn
from ract.claim_check import ClaimCheck
from ract.session_render import PlainRenderer


def _check(why: str, *, backed: bool = False, kind: str = "tests") -> ClaimCheck:
    return ClaimCheck(
        claim="the tests pass",
        kind=kind,
        text="3 passed",
        source="reply",
        backed=backed,
        why=why,
    )


def test_a_tier3_off_test_claim_makes_the_grant_line_due() -> None:
    due = session_turn._grant_line_due(
        [_check("the harness did not run the tests: tier 3 is off: no grant")]
    )
    assert due is True


def test_a_backed_claim_or_another_reason_does_not() -> None:
    assert not session_turn._grant_line_due([_check("", backed=True)])
    assert not session_turn._grant_line_due(
        [_check("the harness did not run the tests: no copy could be made")]
    )
    assert not session_turn._grant_line_due([])


def test_the_verdict_prints_the_grant_command_only_when_flagged() -> None:
    base = {
        "outcome": "done",
        "verdict": "Done.",
        "changed": [],
        "verification": {"status": "not-run"},
    }
    with_flag = {**base, "verification": {"status": "not-run", "grant_line": True}}

    lines: list[str] = []
    PlainRenderer(lines.append)._on_turn_finished(with_flag)
    assert any("ract policy init --guided" in line for line in lines), lines

    plain: list[str] = []
    PlainRenderer(plain.append)._on_turn_finished(base)
    assert not any("ract policy init --guided" in line for line in plain), plain
