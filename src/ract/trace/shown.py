"""The one printer for anything derived from a trace (V7-11).

Text taken from a trace file, a kept body or a hostile report is shown to
a person through :func:`shown_line`, and the same module writes the
machine form through :func:`machine_json`. One printer, one place:

- control characters (C0 and the C1 range 0x7F to 0x9F), direction marks
  and zero-width characters (U+200B, U+FEFF, U+2060, U+00AD, and the
  joiners U+200C and U+200D outside an emoji or script sequence) are
  escaped, so a line cannot move the cursor, reorder itself or disappear;
- newlines, carriage returns and the Unicode line and paragraph
  separators (U+2028, U+2029) fold to spaces, so one event stays one
  line and cannot forge a status line of its own;
- lone surrogates are replaced, so printing never raises
  ``UnicodeEncodeError``;
- the length is capped and the cut is counted;
- the number of escaped characters is shown when anything was escaped.

- the other hidden characters of ``ract.hidden_text`` (the tag block,
  private use, U+2061 to U+2064, U+180E and the other format characters,
  and a variation selector with nothing to select) are escaped by the
  same rules the trust prompt and the hidden-text gate use (V7-R05).

The checks above run at C speed (one compiled scan and one
``str.translate``). The shared rules then read only the part that is
shown, at most the cap plus one character, and only when that part is
not plain ASCII, so a hostile value of any length costs a bounded loop.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from ract.hidden_text import ESCAPE_SHAPED, escape_counted

# The cap on one shown line. A longer value is cut and the cut is counted.
SHOWN_LIMIT = 300

# The cap on one string value inside a machine (``--json``) document.
# Hostile text is shortened inside the data, never by cutting the
# document itself, so the output stays one valid JSON document.
MACHINE_STRING_LIMIT = 2000

# The deepest nesting a machine report walks. Well below the
# interpreter's recursion limit, so a deep payload is refused in words
# here instead of surfacing as a RecursionError (V7-11).
MACHINE_MAX_DEPTH = 200

# Zero-width and invisible formatting characters: shown as escapes.
# The joiners U+200C and U+200D are not here: the shared rules escape them
# outside an emoji or script sequence and keep them inside one (V7-R05).
_ZERO_WIDTH = (0x200B, 0xFEFF, 0x2060, 0x00AD)
# Direction marks and overrides (see ``ract.session_events`` L-141).
_DIRECTION = (0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A))
# Line structure folds to a space instead of an escape: one event is one line.
_FOLDED = (0x0A, 0x0D, 0x2028, 0x2029)


def _escape(code: int) -> str:
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"


def _build_map() -> dict[int, str]:
    table: dict[int, str] = {}
    for code in (*range(0x00, 0x20), *range(0x7F, 0xA0), *_ZERO_WIDTH, *_DIRECTION):
        if code in _FOLDED:
            continue
        table[code] = _escape(code)
    for code in _FOLDED:
        table[code] = " "
    return table


_SHOW_MAP = _build_map()

# Every character the printer changes, for the count (C-speed scan).
_CHANGED = re.compile(
    "[\x00-\x1f\x7f-\x9f\u00ad\u061c\u200b\u200e\u200f\u2028\u2029\u202a-\u202e"
    "\u2060\u2066-\u2069\ufeff\ud800-\udfff]"
)
_SURROGATE = re.compile("[\ud800-\udfff]")


def shown_line(text: object, limit: int = SHOWN_LIMIT) -> str:
    """Return *text* as one safe, capped line for a person to read."""
    value = _SURROGATE.sub("\ufffd", str(text))
    changed = len(_CHANGED.findall(value))
    # V7-R05: a typed backslash that reads like an escape is doubled first, so
    # it cannot pass for one of the escapes written below.
    value, doubled = ESCAPE_SHAPED.subn(r"\\\\", value)
    changed += doubled
    value = value.translate(_SHOW_MAP)
    head = value[: limit + 1]
    if not head.isascii():
        head, more = escape_counted(head, controls=False)
        changed += more
        value = head + value[limit + 1 :]
    cut = 0
    if len(value) > limit:
        cut = len(value) - limit
        value = value[:limit]
    if changed:
        value = f"{value} ({changed} escaped)"
    if cut:
        value = f"{value} (+{cut} cut)"
    return value


class MachineJSONRefused(ValueError):
    """A machine (``--json``) report cannot be written as one JSON document.

    Raised by :func:`machine_json` before anything is printed: a number
    that is not finite, a structure that nests too deep, or a circular
    reference. The caller prints the message in words and exits non-zero,
    so ``--json`` output is always exactly one document ``json.loads``
    can parse, never a document with a note appended to it.
    """


def _shorten(value: Any, limit: int, depth: int = 0) -> Any:
    """A copy of *value* with string values shortened to *limit* characters.

    Hostile text is shortened inside the data, so the document keeps its
    shape and stays parseable. Numbers that are not finite and structures
    nested deeper than :data:`MACHINE_MAX_DEPTH` are refused in words.
    """
    if depth > MACHINE_MAX_DEPTH:
        raise MachineJSONRefused(
            f"the report nests more than {MACHINE_MAX_DEPTH} levels deep; "
            "the report is refused"
        )
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "..."
    if isinstance(value, float):
        if not math.isfinite(value):
            raise MachineJSONRefused(
                "the report holds a number that is not finite (NaN or "
                "Infinity); the report is refused"
            )
        return value
    if isinstance(value, dict):
        return {key: _shorten(item, limit, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_shorten(item, limit, depth + 1) for item in value]
    return value


def machine_json(data: Any, *, indent: int | None = 2) -> str:
    """One JSON document from *data*, safe to print and always parseable.

    String values inside the data are shortened
    (:data:`MACHINE_STRING_LIMIT`) instead of cutting the document; a
    number that is not finite, a too-deep structure or a circular
    reference is refused in words (:class:`MachineJSONRefused`) rather
    than emitted as an invalid ``NaN``/``Infinity`` literal
    (``allow_nan=False``).
    """
    try:
        return json.dumps(
            _shorten(data, MACHINE_STRING_LIMIT), indent=indent, allow_nan=False
        )
    except ValueError as exc:
        if isinstance(exc, MachineJSONRefused):
            raise
        raise MachineJSONRefused(
            f"the report cannot be written as JSON: {exc}"
        ) from exc


__all__ = [
    "MACHINE_MAX_DEPTH",
    "MACHINE_STRING_LIMIT",
    "SHOWN_LIMIT",
    "MachineJSONRefused",
    "machine_json",
    "shown_line",
]
