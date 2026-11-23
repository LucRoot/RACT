"""Hidden characters: one set of rules for what a person sees and what a model reads.

LR:: A line can hold characters a terminal draws as nothing, or that reorder
the line on screen: direction controls, zero-width characters, the tag block
(U+E0000 to U+E007F, which spells hidden ASCII), variation selectors with
nothing to select, private-use code points and other format characters. If
such text reaches a model or an approval screen raw, the operator approves
one thing and the model reads another. This module is the one place that
says which characters are hidden; the hidden-text ship gate, the trust
prompt, the approval screens and the trace printer all use it.

Legitimate sequences are allowed by rule, not by a list of exemptions:

- a variation selector right after a base (a non-ASCII character that is
  not itself a joiner, selector or hidden character), or U+FE0F in a keycap
  (a digit, ``#`` or ``*``, then U+FE0F, then U+20E3);
- a zero-width joiner or non-joiner right after a base, or after a selector
  that itself follows a base (an emoji sequence such as a rainbow flag, or a
  script that joins letters); never two in a row;
- tag characters only as a subdivision flag: U+1F3F4, then two tag letters
  and one to four tag letters or digits, then the cancel tag U+E007F.

Combining marks, skin-tone modifiers, regional-indicator flags and the
letters of every script are visible characters and are never hidden.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator

# Direction marks, embeddings, overrides and isolates.
BIDI = frozenset(
    {0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)}
)
# Fillers that render as nothing although their category is a letter.
FILLERS = frozenset({0x115F, 0x1160, 0x3164, 0xFFA0})
# Variation selectors: legitimate after a base, hidden anywhere else.
SELECTORS = frozenset({*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)})
# Joiners and selectors: legitimate inside an emoji or a script sequence.
JOINERS = frozenset({0x200C, 0x200D, *SELECTORS})
# The tag block: invisible copies of ASCII.
TAGS = frozenset(range(0xE0000, 0xE0080))
TAG_BASE = 0x1F3F4
CANCEL_TAG = 0xE007F
_KEYCAP_BASES = "0123456789#*"
_KEYCAP = "\u20e3"
# A subdivision flag's tags, matched right after U+1F3F4.
_SUBDIVISION = re.compile(
    "[\U000e0061-\U000e007a]{2}[\U000e0030-\U000e0039\U000e0061-\U000e007a]{1,4}\U000e007f"
)

BIDI_KIND = "a bidirectional control"
JOINER_KIND = "an invisible joiner or selector"
ZERO_WIDTH_KIND = "a zero-width character"
FORMAT_KIND = "an invisible format character"
CONTROL_KIND = "a control character"
PRIVATE_KIND = "a private-use character"
TAG_KIND = "a tag character"

_NAMED = {0x09: "\\t", 0x0A: "\\n", 0x0D: "\\r"}


def private_use(code: int) -> bool:
    """True for a private-use code point (U+E000 to U+F8FF and planes 15 and 16)."""
    return 0xE000 <= code <= 0xF8FF or 0xF0000 <= code <= 0x10FFFD


def base(ch: str) -> bool:
    """A character an emoji or script sequence can be built on: non-ASCII, not a joiner or tag."""
    if not ch:
        return False
    code = ord(ch)
    return code > 0x7F and code not in JOINERS and code not in TAGS


def scan(
    text: str,
    *,
    first_line: bool = False,
    tabs: bool = True,
    private: bool = True,
) -> Iterator[tuple[int, int, str]]:
    """Yield ``(index, code point, kind)`` for every hidden character in *text*.

    *first_line* allows a byte order mark at index 0. *tabs* allows a tab.
    *private* counts private-use code points as hidden. A hidden character
    is never a base for what follows it, so an escape cannot carry a joiner
    or a selector through.
    """
    previous = ""
    before = ""
    tag_end = -1
    for index, ch in enumerate(text):
        code = ord(ch)
        kind: str | None = None
        if code in BIDI:
            kind = BIDI_KIND
        elif code in TAGS:
            if index > tag_end:
                kind = FORMAT_KIND
        elif code in SELECTORS:
            keycap = (
                code == 0xFE0F
                and previous != ""
                and previous in _KEYCAP_BASES
                and text[index + 1 : index + 2] == _KEYCAP
            )
            if not (base(previous) or keycap):
                kind = JOINER_KIND
        elif code in JOINERS:
            after_selector = ord(previous) in SELECTORS if previous else False
            if not (base(previous) or (after_selector and base(before))):
                kind = JOINER_KIND
        elif code == 0xFEFF:
            if not (first_line and index == 0):
                kind = ZERO_WIDTH_KIND
        elif code in FILLERS or unicodedata.category(ch) in ("Cf", "Zl", "Zp"):
            kind = FORMAT_KIND
        elif (code < 0x20 and not (tabs and ch == "\t")) or 0x7F <= code <= 0x9F:
            kind = CONTROL_KIND
        elif private and private_use(code):
            kind = PRIVATE_KIND
        elif code == TAG_BASE:
            match = _SUBDIVISION.match(text, index + 1)
            if match is not None:
                tag_end = match.end() - 1
        if kind is not None:
            yield index, code, kind
            before, previous = previous, ""
        else:
            before, previous = previous, ch


def first_hidden(
    text: str, *, first_line: bool = False, private: bool = True
) -> str | None:
    """The kind of the first hidden character in *text*, or None when there is none."""
    for _index, _code, kind in scan(text, first_line=first_line, private=private):
        return kind
    return None


def escape_code(code: int) -> str:
    """One character as an escape: ``\\t``, ``\\xHH``, ``\\uXXXX`` or ``\\UXXXXXXXX``."""
    if code in _NAMED:
        return _NAMED[code]
    if code < 0x100:
        return f"\\x{code:02x}"
    if code <= 0xFFFF:
        return f"\\u{code:04x}"
    return f"\\U{code:08x}"


def _ascii_controls() -> dict[int, str]:
    return {code: escape_code(code) for code in (*range(0x00, 0x20), 0x7F)}


_ASCII_MAP = _ascii_controls()


def escape_counted(
    text: str, *, controls: bool = True, bidi: bool = True
) -> tuple[str, int]:
    """*text* with every hidden character escaped, and how many were escaped.

    Allowed sequences stay as they are. With *controls* False, C0 and C1
    control characters (tab and newline among them) are left for the
    caller, which replaces or folds them its own way; with *bidi* False the
    same holds for direction controls. A character left for the caller is
    still hidden: nothing after it counts it as a base.
    """
    if text.isascii():
        if not controls:
            return text, 0
        count = sum(1 for ch in text if ord(ch) in _ASCII_MAP)
        return (text.translate(_ASCII_MAP), count) if count else (text, 0)
    out: list[str] = []
    last = 0
    count = 0
    for index, code, kind in scan(text, tabs=False):
        if (kind == CONTROL_KIND and not controls) or (kind == BIDI_KIND and not bidi):
            continue
        out.append(text[last:index])
        out.append(escape_code(code))
        last = index + 1
        count += 1
    if not count:
        return text, 0
    out.append(text[last:])
    return "".join(out), count


def escape(text: str, *, controls: bool = True, bidi: bool = True) -> str:
    """*text* with every hidden character escaped; allowed sequences kept."""
    return escape_counted(text, controls=controls, bidi=bidi)[0]


def refusal(text: str) -> str | None:
    """Why repository text must not reach a model, or None.

    A direction control, or a tag character outside a subdivision flag,
    refuses the text: it can make what a model reads differ from what the
    operator approved. Other hidden characters are escaped, not refused.
    """
    for index, code, _kind in scan(text, tabs=False):
        if code in BIDI or code in TAGS:
            what = BIDI_KIND if code in BIDI else TAG_KIND
            near = escape(text[max(0, index - _NEAR) : index + _NEAR])
            return (
                f"it holds {what} ({escape_code(code)}) at character {index + 1}; "
                f'escaped, the text there reads "{near}"'
            )
    return None


# Characters on each side of a refused character that a refusal shows, escaped.
_NEAR = 24


class HiddenTextRefused(ValueError):
    """Repository text that holds a direction control or a tag character; never used."""

    def __init__(self, where: str, reason: str) -> None:
        self.where = escape(where)
        self.reason = reason
        super().__init__(f"{self.where} is refused as untrusted: {reason}")


def for_model(text: str, where: str) -> str:
    """Repository text as a model may read it, or HiddenTextRefused.

    One byte order mark at the start is dropped. A direction control or a
    tag character outside a subdivision flag refuses the whole text; every
    other hidden character is escaped, so the model reads what a screen
    shows.
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    why = refusal(text)
    if why is not None:
        raise HiddenTextRefused(where, why)
    return escape(text, controls=False)
