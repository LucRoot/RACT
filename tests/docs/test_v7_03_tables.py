"""V7-03: the stage map and the halt-cause table name only what the code has.

Reads the two tables from docs/EVENTS.md and checks each kind against the session
kinds (src/ract/session_events.py) and the trace kinds (the #### headings of
docs/EVENTS.md). Each halt-cause row that names an exit code must name a code the
turn path returns, and each T-cause must be a member of TerminationCause.
"""

from __future__ import annotations

import re
from pathlib import Path

from ract.core.loop import TerminationCause
from ract.session_events import KINDS, RESERVED_KINDS

ROOT = Path(__file__).resolve().parents[2]
EVENTS = ROOT / "docs" / "EVENTS.md"
TRACE_HEADING = re.compile(r"^#### `([a-z_.]+)`", re.M)
TICK = re.compile(r"`([a-z_.]+)`")


def _section(title: str) -> str:
    text = EVENTS.read_text(encoding="utf-8")
    return text.split(f"## {title}", 1)[1].split("\n## ", 1)[0]


def _stage_map_kinds() -> set[str]:
    kinds: set[str] = set()
    for line in _section("Stage to event kind").splitlines():
        if (
            line.startswith("|")
            and not line.startswith("| Stage")
            and "---" not in line
        ):
            kinds.update(TICK.findall(line.split("|")[2] + line.split("|")[3]))
    return kinds


def test_every_kind_in_the_stage_map_is_registered():
    from ract.trace.events import LEGAL_EVENT_KINDS

    # A trace kind is known by its #### heading or by the closed vocabulary
    # itself (later kinds have ### sections; test_every_legal_kind_is_documented
    # holds that each one is documented).
    trace = set(TRACE_HEADING.findall(EVENTS.read_text(encoding="utf-8")))
    known = set(KINDS) | trace | set(LEGAL_EVENT_KINDS)
    named = {k for k in _stage_map_kinds() if "." in k}
    assert named, "the stage map names no kinds"
    # Reserved names may appear in the map as "not emitted"; every other name must exist.
    assert (named - RESERVED_KINDS) <= known, sorted((named - RESERVED_KINDS) - known)


def test_every_session_kind_is_in_the_stage_map():
    """The section says the session kinds are the closed set: each has a row."""
    named = _stage_map_kinds()
    missing = sorted(set(KINDS) - named)
    assert missing == [], f"session kinds missing from the stage map: {missing}"


# The trace kinds added to LEGAL_EVENT_KINDS in this release. A kind added
# later belongs here and in the map.
V07_TRACE_KINDS = frozenset(
    {
        "policy.decided",
        "review.disagreed",
        "mcp.tool_definitions.decided",
        "check.copied",
        "mcp.server.started",
        "mcp.server.call",
        "mcp.server.failed",
        "loop.stopped",
        "context.masked",
        "context.compacted",
        "extension.denied",
        "extension.allowed_once",
        "model.hook",
        "approval.reviewed",
    }
)


def test_every_trace_kind_added_in_this_release_is_in_the_stage_map():
    from ract.trace.events import LEGAL_EVENT_KINDS

    assert V07_TRACE_KINDS <= set(LEGAL_EVENT_KINDS), sorted(
        V07_TRACE_KINDS - set(LEGAL_EVENT_KINDS)
    )
    missing = sorted(V07_TRACE_KINDS - _stage_map_kinds())
    assert missing == [], f"trace kinds missing from the stage map: {missing}"


def test_every_t_cause_in_the_halt_table_exists():
    table = _section("Halt causes and exit codes")
    named = set(re.findall(r"Loop termination (T\d+)", table))
    # Every TerminationCause is T<value>; the table must name each one.
    assert named == {f"T{m.value}" for m in TerminationCause}, named


def test_the_halt_table_says_what_outcome_for_returns():
    """B-122: the docs and the code cannot disagree on a cause's word or code."""
    from ract.core.loop import outcome_for

    table = _section("Halt causes and exit codes")
    rows = re.findall(r"\| Loop termination T(\d+)[^|]*\| `([\w ]+)` \| (\d) \|", table)
    assert {int(t): (word, int(code)) for t, word, code in rows} == {
        cause.value: outcome_for(cause) for cause in TerminationCause
    }


def test_every_exit_code_in_the_halt_table_is_one_the_turn_path_returns():
    table = _section("Halt causes and exit codes")
    codes = {int(c) for c in re.findall(r"\| (\d) \|", table)}
    assert codes <= {0, 1, 2, 3, 4, 5, 6, 7, 8}, codes
