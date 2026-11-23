"""V7-R21: the weak-model tool contract.

A call is validated against its strict schema. Only deterministic repairs are
applied (strip unknown keys, coerce simple types), each one recorded, and the
result is validated again. A risky write is never repaired. Every list of tool
choices offered to a model includes the explicit "no tool, I am finished"
option. Specification: the release spec item V7-R21.
"""

from __future__ import annotations

import pytest

from ract.executor.tool_args import FINISHED, choice_options, repair_call
from ract.executor.tool_gate import ToolArgSchema, ToolArgSpec

READ = ToolArgSchema(
    args=(
        ToolArgSpec("path", str),
        ToolArgSpec("limit", int, optional=True),
        ToolArgSpec("ratio", float, optional=True),
        ToolArgSpec("verbose", bool, optional=True),
    )
)
WRITE = ToolArgSchema(args=(ToolArgSpec("path", str), ToolArgSpec("text", str)))


def test_unknown_keys_are_stripped_then_the_call_is_validated() -> None:
    outcome = repair_call(READ, {"path": "a.txt", "colour": "red"}, risky=False)
    assert outcome.ok
    assert outcome.args == {"path": "a.txt"}
    assert outcome.repairs == ("stripped unknown key: colour",)


def test_simple_types_are_coerced_and_each_coercion_is_recorded() -> None:
    outcome = repair_call(
        READ,
        {"path": "a.txt", "limit": "3", "ratio": "2.5", "verbose": "true"},
        risky=False,
    )
    assert outcome.ok
    assert outcome.args == {"path": "a.txt", "limit": 3, "ratio": 2.5, "verbose": True}
    assert len(outcome.repairs) == 3


def test_a_value_that_cannot_be_coerced_is_refused_and_not_changed() -> None:
    outcome = repair_call(READ, {"path": "a.txt", "limit": "many"}, risky=False)
    assert not outcome.ok
    assert outcome.args == {"path": "a.txt", "limit": "many"}
    assert "limit" in outcome.reason


def test_a_risky_write_is_never_repaired() -> None:
    outcome = repair_call(
        WRITE, {"path": "a.txt", "text": "x", "mode": "w"}, risky=True
    )
    assert not outcome.ok
    assert outcome.repairs == ()
    assert outcome.args == {"path": "a.txt", "text": "x", "mode": "w"}


def test_a_risky_write_with_correct_args_still_passes_unchanged() -> None:
    outcome = repair_call(WRITE, {"path": "a.txt", "text": "x"}, risky=True)
    assert outcome.ok and outcome.repairs == ()


def test_a_bool_string_is_not_turned_into_an_int() -> None:
    outcome = repair_call(READ, {"path": "a.txt", "limit": "true"}, risky=False)
    assert not outcome.ok


def test_every_choice_list_includes_the_finish_option() -> None:
    assert FINISHED in choice_options(["fs.read", "fs.write"])
    assert FINISHED in choice_options([])
    assert choice_options(["fs.read"]).count(FINISHED) == 1


@pytest.mark.parametrize(
    ("args", "ok"),
    [
        ({"path": "a.txt"}, True),
        ({"path": "a.txt", "limit": "12"}, True),
        ({"path": "a.txt", "extra": 1, "limit": "2"}, True),
        ({"limit": 3}, False),
        ({"path": 7}, False),
        ({"path": "a.txt", "limit": None}, False),
        ({"path": "a.txt", "ratio": "x"}, False),
    ],
)
def test_malformed_call_table(args: dict[str, object], ok: bool) -> None:
    assert repair_call(READ, args, risky=False).ok is ok
