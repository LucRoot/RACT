"""FT-05: a turn whose test claim is unverified because tier 3 is off says what to do.

The claim check's ``why`` carries the producer's own words (claim_check.rerun):
"tier 3 is off for this step" when the step has no tier-3 context, and
"tier 3 is off: <reason>" when a grant exists but does not hold. Which command the
verdict names is decided from the project's grant itself: no grant file means
``ract policy init --guided``; a grant that exists means ``ract doctor --tier3``.
Both lines say a person at a terminal does it. No test here lets a model create or
approve a grant.
"""

from __future__ import annotations

from pathlib import Path

from ract import claim_check, session_turn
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


NO_CONTEXT = (
    f"nothing; the harness did not run the tests: {claim_check.TIER3_NO_CONTEXT}"
)
NOT_HOLDING = f"nothing; the harness did not run the tests: {claim_check.TIER3_OFF_PREFIX}the grant was revoked"


def test_the_producer_strings_are_the_ones_the_check_matches(tmp_path: Path) -> None:
    assert claim_check.rerun(tmp_path, "tests") == claim_check.TIER3_NO_CONTEXT


def test_no_grant_file_means_the_init_line(tmp_path: Path) -> None:
    for why in (NO_CONTEXT, f"x: {claim_check.TIER3_OFF_PREFIX}no grant"):
        assert session_turn._grant_line([_check(why)], tmp_path) == "init"


def test_a_grant_that_exists_but_does_not_hold_means_the_doctor_line(
    tmp_path: Path,
) -> None:
    (tmp_path / ".ract").mkdir()
    (tmp_path / ".ract" / "policy.yaml").write_text("x: 1\n", encoding="utf-8")
    for why in (NO_CONTEXT, NOT_HOLDING):
        assert session_turn._grant_line([_check(why)], tmp_path) == "doctor"


def test_a_backed_claim_or_another_reason_has_no_line(tmp_path: Path) -> None:
    assert session_turn._grant_line([_check("", backed=True)], tmp_path) is None
    other = "the harness did not run the tests: no copy could be made"
    assert session_turn._grant_line([_check(other)], tmp_path) is None
    assert session_turn._grant_line([], tmp_path) is None


def _render(grant_line: object, width: int | None = None) -> list[str]:
    data = {
        "outcome": "done",
        "verdict": "Done.",
        "changed": [],
        "verification": {"status": "not-run", "grant_line": grant_line},
    }
    lines: list[str] = []
    PlainRenderer(lines.append)._on_turn_finished(data)
    return [line.rstrip(chr(10)) for line in lines if line.strip()]


def test_the_init_line_says_a_person_at_a_terminal_does_it() -> None:
    lines = _render("init")
    text = "\n".join(lines)
    assert "person at a terminal" in text, text
    assert "    ract policy init --guided" in lines, lines
    assert "doctor" not in text, text


def test_the_doctor_line_names_the_doctor_not_init() -> None:
    lines = _render("doctor")
    text = "\n".join(lines)
    assert "does not hold" in text, text
    assert "person at a terminal" in text, text
    assert "    ract doctor --tier3" in lines, lines
    assert "ract policy init" not in text, text


def test_the_line_fits_forty_columns_and_is_absent_when_not_flagged() -> None:
    for kind in ("init", "doctor"):
        assert all(len(line) <= 40 for line in _render(kind)), _render(kind)
    plain = "\n".join(_render(None))
    assert "ract policy init" not in plain and "ract doctor" not in plain, plain
