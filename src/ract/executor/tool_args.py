"""The weak-model tool contract (V7-R21).

A model's tool call is checked against its strict schema. Only deterministic
repairs are applied: a simple value is coerced when its text says exactly one
thing (a whole number, a decimal, true or false). ``repair_call`` can also
strip a key the schema does not know, but in the agent loops such a call is
refused in words before it gets here (the reply reader checks every key), so
nothing is ever dropped there. Each repair is recorded. The repaired call is then
validated again by the same schema check the tool gate uses, read-only.

A call to a risky tool (a write, a delete, anything that changes the world) is
never repaired: it passes only if it is already valid, and otherwise it is
refused unchanged.

Every list of choices offered to a model ends with the explicit option that
says there is no tool to call and the model is finished, so a grammar or an
enum can never force a tool call where none is wanted.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ract.executor.tool_gate import ToolArgSchema

FINISHED = "finished"
FINISHED_TEXT = "no tool, I am finished"

_INT = re.compile(r"[+-]?[0-9]{1,18}")
# A coercion is only for short, exact text: a longer number stays as given (and
# the schema check refuses it), so no coercion can raise or become infinite.
_MAX_NUMBER_TEXT = 40
_FLOAT = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")


@dataclass(frozen=True)
class RepairOutcome:
    """The result of checking one call: whether it passes, the args to run, and the repairs made."""

    ok: bool
    args: dict[str, Any]
    repairs: tuple[str, ...]
    reason: str


def _coerce(value: Any, want: type) -> tuple[bool, Any]:
    """Return (changed, value) for one simple coercion; unchanged when the text is not exact."""
    if isinstance(value, str):
        text = value.strip()
        if len(text) > _MAX_NUMBER_TEXT:
            return False, value
        if want is int and _INT.fullmatch(text):
            return True, int(text)
        if want is float and _FLOAT.fullmatch(text):
            number = float(text)
            if math.isfinite(number):
                return True, number
            return False, value
        if want is bool and text.lower() in ("true", "false"):
            return True, text.lower() == "true"
    if want is float and isinstance(value, int) and not isinstance(value, bool):
        if abs(value) > 2**53:
            # Not exact as a float (and 10**400 would overflow): left as given.
            return False, value
        return True, float(value)
    return False, value


def repair_call(
    schema: ToolArgSchema, args: Mapping[str, Any], *, risky: bool
) -> RepairOutcome:
    """Check one call; repair it only when the tool is not risky, then validate again."""
    original = dict(args)
    if risky:
        ok, reason, _ = schema.validate(original)
        return RepairOutcome(ok, original, (), "" if ok else reason)

    fixed = dict(original)
    repairs: list[str] = []
    known = {spec.name: spec for spec in schema.args}
    for key in sorted(set(fixed) - set(known)):
        del fixed[key]
        repairs.append(f"stripped unknown key: {key}")
    for name, spec in known.items():
        if name not in fixed:
            continue
        changed, value = _coerce(fixed[name], spec.type_)
        if changed:
            fixed[name] = value
            repairs.append(f"coerced {name} to {spec.type_.__name__}")

    ok, reason, _ = schema.validate(fixed)
    if not ok:
        return RepairOutcome(False, original, (), reason)
    return RepairOutcome(True, fixed, tuple(repairs), "")


def choice_options(tool_ids: Iterable[str]) -> tuple[str, ...]:
    """The choices offered to a model: the tools, then the finish option, once."""
    options = [tool for tool in tool_ids if tool != FINISHED]
    return (*options, FINISHED)
