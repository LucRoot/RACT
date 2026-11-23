"""Hidden characters: one set of rules for what a person sees and what a model reads.

LR:: A line can hold characters a terminal draws as nothing, or that reorder
the line on screen: direction controls, zero-width characters, the tag block
(U+E0000 to U+E007F, which spells hidden ASCII), variation selectors with
nothing to select, private-use and unassigned code points, lone surrogates
and other format or blank characters. If such text reaches a model or an
approval screen raw, the operator approves one thing and the model reads
another. This module is the one place that says which characters are
hidden; the hidden-text ship gate, the trust prompt, the approval screens
and the trace printer all use it.

Legitimate sequences are allowed by rule, not by a list of exemptions, and
each rule needs a visible character that takes the sequence:

- a variation selector U+FE0E or U+FE0F right after an emoji (an
  Extended_Pictographic character), U+E0100 to U+E010F right after a CJK
  ideograph, a Mongolian free variation selector (U+180B to U+180D,
  U+180F) right after a Mongolian letter, and U+FE0E or U+FE0F in a keycap
  (a digit, ``#`` or ``*``, the selector, then U+20E3); one selector,
  never two;
- a zero-width joiner between two emoji: after an emoji, after a skin tone
  that follows one, or after U+FE0F that follows one, and before an emoji;
- a zero-width joiner or non-joiner right after a virama (a mark of
  combining class 9, as in Devanagari, Bengali, Tamil, Malayalam and
  Sinhala), and a joiner between a letter and a virama of the same block
  (Bengali ya-phala);
- a zero-width joiner after an Arabic-script letter that is not followed
  by another Arabic-script letter (Urdu and Persian joining forms);
- a script mark that draws as nothing alone (the Duployan thick letter
  selector, the Tifinagh consonant joiner, the Brahmi number joiner, the
  Zanabazar Square and Soyombo subjoiners, the Kawi conjoiner) once,
  right after a character of its own script;
- a zero-width non-joiner between two letters of the Arabic script (as in
  Persian), a combining mark after the first letter allowed;
- tag characters only as one of the recommended subdivision flags
  (England, Scotland, Wales): U+1F3F4, the tag letters, the cancel tag.

Combining marks that draw, skin-tone modifiers, country flags and the
letters of every script are visible characters and are never hidden.
"""

from __future__ import annotations

import bisect
import re
import unicodedata
from collections.abc import Iterator

# Direction marks, embeddings, overrides and isolates.
BIDI = frozenset(
    {0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)}
)
# Characters that draw as nothing although their category is a letter, a mark
# or a symbol: Hangul fillers, the combining grapheme joiner, the Khmer
# inherent vowels and the blank braille pattern.
FILLERS = frozenset({0x115F, 0x1160, 0x3164, 0xFFA0})
INVISIBLE = frozenset({*FILLERS, 0x034F, 0x17B4, 0x17B5, 0x2800, 0x16FE4})
# Mongolian free variation selectors: legitimate once, after a Mongolian letter.
MONGOLIAN_SELECTORS = frozenset({0x180B, 0x180C, 0x180D, 0x180F})
# Marks of one script that draw as nothing alone: each is kept once, right
# after a character of the range it belongs to (Duployan letters, Tifinagh
# letters, Brahmi numbers, Zanabazar Square, Soyombo and Kawi letters).
DUPLOYAN_SELECTOR = 0x1BC9D
SCRIPT_MARKS: dict[int, tuple[int, int]] = {
    DUPLOYAN_SELECTOR: (0x1BC00, 0x1BC9C),
    0x2D7F: (0x2D30, 0x2D6F),
    0x1107F: (0x11052, 0x11065),
    0x11A47: (0x11A00, 0x11A3F),
    0x11A99: (0x11A50, 0x11A97),
    0x11F42: (0x11F04, 0x11F33),
}
_MONGOLIAN_LETTERS = range(0x1820, 0x18AB)
# Ideographic variation selectors used after a CJK ideograph: the first sixteen.
_IDEOGRAPHIC_SELECTORS = range(0xE0100, 0xE0110)
# Variation selectors: legitimate only after a character that takes one.
SELECTORS = frozenset(
    {
        *range(0xFE00, 0xFE10),
        *range(0xE0100, 0xE01F0),
        *MONGOLIAN_SELECTORS,
        DUPLOYAN_SELECTOR,
    }
)
_EMOJI_SELECTORS = frozenset({0xFE0E, 0xFE0F})
ZWNJ = 0x200C
ZWJ = 0x200D
# Joiners and selectors: legitimate inside an emoji or a script sequence.
JOINERS = frozenset({ZWNJ, ZWJ, *SELECTORS, *SCRIPT_MARKS})
# The tag block: invisible copies of ASCII.
TAGS = frozenset(range(0xE0000, 0xE0080))
TAG_BASE = 0x1F3F4
CANCEL_TAG = 0xE007F
_KEYCAP_BASES = "0123456789#*"
_KEYCAP = chr(0x20E3)
_SKIN_TONES = range(0x1F3FB, 0x1F400)


def _tag_run(letters: str) -> str:
    return "".join(chr(0xE0000 + ord(ch)) for ch in letters) + chr(CANCEL_TAG)


# The recommended subdivision flags: the only tag runs allowed.
SUBDIVISION_FLAGS = tuple(_tag_run(code) for code in ("gbeng", "gbsct", "gbwls"))

# Extended_Pictographic (Unicode emoji data), as inclusive ranges.
_PICTOGRAPHIC = (
    (0x00A9, 0x00A9), (0x00AE, 0x00AE), (0x203C, 0x203C), (0x2049, 0x2049),
    (0x2122, 0x2122), (0x2139, 0x2139), (0x2194, 0x2199), (0x21A9, 0x21AA),
    (0x231A, 0x231B), (0x2328, 0x2328), (0x2388, 0x2388), (0x23CF, 0x23CF),
    (0x23E9, 0x23F3), (0x23F8, 0x23FA), (0x24C2, 0x24C2), (0x25AA, 0x25AB),
    (0x25B6, 0x25B6), (0x25C0, 0x25C0), (0x25FB, 0x25FE), (0x2600, 0x2605),
    (0x2607, 0x2612), (0x2614, 0x2685), (0x2690, 0x2705), (0x2708, 0x2712),
    (0x2714, 0x2714), (0x2716, 0x2716), (0x271D, 0x271D), (0x2721, 0x2721),
    (0x2728, 0x2728), (0x2733, 0x2734), (0x2744, 0x2744), (0x2747, 0x2747),
    (0x274C, 0x274C), (0x274E, 0x274E), (0x2753, 0x2755), (0x2757, 0x2757),
    (0x2763, 0x2767), (0x2795, 0x2797), (0x27A1, 0x27A1), (0x27B0, 0x27B0),
    (0x27BF, 0x27BF), (0x2934, 0x2935), (0x2B05, 0x2B07), (0x2B1B, 0x2B1C),
    (0x2B50, 0x2B50), (0x2B55, 0x2B55), (0x3030, 0x3030), (0x303D, 0x303D),
    (0x3297, 0x3297), (0x3299, 0x3299), (0x1F000, 0x1F0FF), (0x1F10D, 0x1F10F),
    (0x1F12F, 0x1F12F), (0x1F16C, 0x1F171), (0x1F17E, 0x1F17F), (0x1F18E, 0x1F18E),
    (0x1F191, 0x1F19A), (0x1F1AD, 0x1F1E5), (0x1F201, 0x1F20F), (0x1F21A, 0x1F21A),
    (0x1F22F, 0x1F22F), (0x1F232, 0x1F23A), (0x1F23C, 0x1F23F), (0x1F249, 0x1F3FA),
    (0x1F400, 0x1F53D), (0x1F546, 0x1F64F), (0x1F680, 0x1F6FF), (0x1F774, 0x1F77F),
    (0x1F7D5, 0x1F7FF), (0x1F80C, 0x1F80F), (0x1F848, 0x1F84F), (0x1F85A, 0x1F85F),
    (0x1F888, 0x1F88F), (0x1F8AE, 0x1F8FF), (0x1F90C, 0x1F93A), (0x1F93C, 0x1F945),
    (0x1F947, 0x1FAFF), (0x1FC00, 0x1FFFD),
)  # fmt: skip
_PICTOGRAPHIC_STARTS = tuple(start for start, _end in _PICTOGRAPHIC)

# CJK ideographs: the unified blocks and extensions, and the compatibility blocks.
_CJK = (
    (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0x20000, 0x2A6DF),
    (0x2A700, 0x2EE5F), (0x2F800, 0x2FA1F), (0x30000, 0x323AF),
)  # fmt: skip
# The Arabic script blocks.
_ARABIC = (
    (0x0600, 0x06FF), (0x0750, 0x077F), (0x0870, 0x08FF), (0xFB50, 0xFDFF),
    (0xFE70, 0xFEFF),
)  # fmt: skip

BIDI_KIND = "a bidirectional control"
JOINER_KIND = "an invisible joiner or selector"
ZERO_WIDTH_KIND = "a zero-width character"
FORMAT_KIND = "an invisible format character"
CONTROL_KIND = "a control character"
PRIVATE_KIND = "a private-use character"
UNASSIGNED_KIND = "an unassigned code point"
SURROGATE_KIND = "a lone surrogate"
TAG_KIND = "a tag character"

_NAMED = {0x09: "\\t", 0x0A: "\\n", 0x0D: "\\r"}


def private_use(code: int) -> bool:
    """True for a private-use code point (U+E000 to U+F8FF and planes 15 and 16)."""
    return 0xE000 <= code <= 0xF8FF or 0xF0000 <= code <= 0x10FFFD


def pictographic(ch: str) -> bool:
    """True for an Extended_Pictographic character (an emoji or a symbol that can be one)."""
    if not ch:
        return False
    code = ord(ch)
    at = bisect.bisect_right(_PICTOGRAPHIC_STARTS, code) - 1
    return at >= 0 and code <= _PICTOGRAPHIC[at][1]


def _within(ch: str, ranges: tuple[tuple[int, int], ...]) -> bool:
    if not ch:
        return False
    code = ord(ch)
    return any(start <= code <= end for start, end in ranges)


def cjk(ch: str) -> bool:
    """True for a CJK ideograph."""
    return _within(ch, _CJK)


def _arabic_letter(ch: str) -> bool:
    return _within(ch, _ARABIC) and unicodedata.category(ch).startswith("L")


def _arabic_mark(ch: str) -> bool:
    return _within(ch, _ARABIC) and unicodedata.category(ch).startswith("M")


def _virama(ch: str) -> bool:
    return bool(ch) and unicodedata.combining(ch) == 9


def base(ch: str) -> bool:
    """A visible character: a letter, number, symbol or punctuation that draws."""
    if not ch:
        return False
    code = ord(ch)
    if code in INVISIBLE or code in JOINERS or code in TAGS or private_use(code):
        return False
    return unicodedata.category(ch)[0] in "LNSP"


def _same_block_letter(letter: str, mark: str) -> bool:
    # A letter of the same 128-character block as the virama after the joiner.
    if not letter or not mark or not unicodedata.category(letter).startswith("L"):
        return False
    return ord(letter) >> 7 == ord(mark) >> 7


def _selector_allowed(code: int, previous: str, following: str) -> bool:
    if not previous:
        return False
    if code in _EMOJI_SELECTORS:
        if pictographic(previous):
            return True
        if previous in _KEYCAP_BASES and following == _KEYCAP:
            return True
    if code in MONGOLIAN_SELECTORS:
        return ord(previous) in _MONGOLIAN_LETTERS
    # After an ideograph only U+E0100 to U+E010F: up to sixteen values per
    # ideograph, the range real ideographic variation sequences use. No
    # standardized variant with U+FE00 to U+FE0F after an ideograph is kept.
    return code in _IDEOGRAPHIC_SELECTORS and cjk(previous)


def _joiner_allowed(code: int, previous: str, before: str, following: str) -> bool:
    if not previous:
        return False
    if _virama(previous):
        return True
    if code == ZWJ and _virama(following) and _same_block_letter(previous, following):
        # A joiner before a virama (Bengali ya-phala and other Indic forms).
        return True
    if code == ZWJ and _arabic_letter(previous) and not _arabic_letter(following):
        # A joiner after an Arabic-script letter at the end of a word or before a
        # character that does not join (Urdu and Persian joining forms).
        return True
    if code == ZWJ:
        emoji_before = (
            pictographic(previous)
            or (ord(previous) in _SKIN_TONES and pictographic(before))
            or (ord(previous) == 0xFE0F and pictographic(before))
        )
        return emoji_before and pictographic(following)
    # A non-joiner between two Arabic-script letters.
    after_letter = _arabic_letter(previous) or (
        _arabic_mark(previous) and _arabic_letter(before)
    )
    return after_letter and _arabic_letter(following)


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
    is never the start of a sequence, so an escape cannot carry a joiner or
    a selector through.
    """
    previous = ""
    before = ""
    tag_end = -1
    for index, ch in enumerate(text):
        code = ord(ch)
        kind: str | None = None
        following = text[index + 1 : index + 2]
        if code in BIDI:
            kind = BIDI_KIND
        elif code in TAGS:
            if index > tag_end:
                kind = FORMAT_KIND
        elif code in SCRIPT_MARKS:
            start, end = SCRIPT_MARKS[code]
            if not (previous and start <= ord(previous) <= end):
                kind = JOINER_KIND
        elif code in SELECTORS:
            if not _selector_allowed(code, previous, following):
                kind = JOINER_KIND
        elif code in JOINERS:
            if not _joiner_allowed(code, previous, before, following):
                kind = JOINER_KIND
        elif code == 0xFEFF:
            if not (first_line and index == 0):
                kind = ZERO_WIDTH_KIND
        elif code in INVISIBLE:
            kind = FORMAT_KIND
        else:
            category = unicodedata.category(ch)
            if category in ("Cf", "Zl", "Zp"):
                kind = FORMAT_KIND
            elif (code < 0x20 and not (tabs and ch == "\t")) or 0x7F <= code <= 0x9F:
                kind = CONTROL_KIND
            elif category == "Cs":
                kind = SURROGATE_KIND
            elif category == "Cn":
                kind = UNASSIGNED_KIND
            elif private and private_use(code):
                kind = PRIVATE_KIND
            elif code == TAG_BASE:
                for flag in SUBDIVISION_FLAGS:
                    if text.startswith(flag, index + 1):
                        tag_end = index + len(flag)
                        break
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


def _continues(previous: str, ch: str) -> bool:
    """True when *ch* may belong to the same sequence as *previous*."""
    code = ord(ch)
    if code in JOINERS or code in TAGS or code in _SKIN_TONES or ch == _KEYCAP:
        return True
    if unicodedata.category(ch).startswith("M"):
        return True
    return ord(previous) in (ZWJ, ZWNJ, TAG_BASE)


def sequence_cut(text: str, end: int, window: int = 32) -> int:
    """The latest index at most *end* where *text* can be cut without splitting a sequence.

    A streamed reply is cleaned piece by piece; cutting only here keeps an
    emoji or a script sequence in one piece, so its joiner is judged with
    the characters around it. Looks back at most *window* characters and
    returns *end* when no such place is found there.
    """
    end = max(0, min(end, len(text)))
    if end in (0, len(text)):
        return end
    for at in range(end, max(0, end - window), -1):
        if not _continues(text[at - 1], text[at]):
            return at
    return end


def escape_code(code: int) -> str:
    """One character as an escape: ``\\t``, ``\\xHH``, ``\\uXXXX`` or ``\\UXXXXXXXX``."""
    if code in _NAMED:
        return _NAMED[code]
    if code < 0x100:
        return f"\\x{code:02x}"
    if code <= 0xFFFF:
        return f"\\u{code:04x}"
    return f"\\U{code:08x}"


# A literal backslash that, followed by these, reads like an escape this module writes.
ESCAPE_SHAPED = re.compile(r"\\(?=x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8})")


def escape_counted(
    text: str,
    *,
    controls: bool = True,
    bidi: bool = True,
    keep: str = "",
    backslashes: bool = False,
) -> tuple[str, int]:
    """*text* with every hidden character escaped, and how many were escaped.

    Allowed sequences stay as they are. With *controls* False, C0 and C1
    control characters are left for the caller, which replaces or folds
    them its own way; *keep* names controls left as they are (a newline, a
    tab); with *bidi* False direction controls are left for the caller. A
    character left for the caller is still hidden: nothing after it starts
    a sequence. With *backslashes*, a literal backslash that reads like an
    escape (``\\u202e`` typed as text) is written ``\\\\``, so it cannot
    pass for a real escape; for a printer that is applied once.
    """
    if text.isascii() and not backslashes:
        if not controls:
            return text, 0
        table = {k: v for k, v in _ASCII_MAP.items() if chr(k) not in keep}
        count = sum(1 for ch in text if ord(ch) in table)
        return (text.translate(table), count) if count else (text, 0)
    marks: dict[int, str] = {}
    for index, code, kind in scan(text, tabs=False):
        if kind == CONTROL_KIND and (not controls or text[index] in keep):
            continue
        if kind == BIDI_KIND and not bidi:
            continue
        marks[index] = escape_code(code)
    if backslashes:
        for found in ESCAPE_SHAPED.finditer(text):
            marks[found.start()] = "\\\\"
    if not marks:
        return text, 0
    out: list[str] = []
    last = 0
    for index in sorted(marks):
        out.append(text[last:index])
        out.append(marks[index])
        last = index + 1
    out.append(text[last:])
    return "".join(out), len(marks)


def _ascii_controls() -> dict[int, str]:
    return {code: escape_code(code) for code in (*range(0x00, 0x20), 0x7F)}


_ASCII_MAP = _ascii_controls()


def escape(
    text: str,
    *,
    controls: bool = True,
    bidi: bool = True,
    keep: str = "",
    backslashes: bool = False,
) -> str:
    """*text* with every hidden character escaped; allowed sequences kept."""
    return escape_counted(
        text, controls=controls, bidi=bidi, keep=keep, backslashes=backslashes
    )[0]


def refusal(text: str) -> str | None:
    """Why repository text must not reach a model, or None.

    A direction control, or a tag character outside a recommended
    subdivision flag, refuses the text: it can make what a model reads
    differ from what the operator approved. Other hidden characters are
    escaped, not refused.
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

    One byte order mark at the start is dropped and CRLF line ends become
    LF. A direction control or a tag character outside a recommended
    subdivision flag refuses the whole text; every other hidden character,
    controls other than newline and tab included, is escaped, so the model
    reads what a screen shows.
    """
    if text.startswith(chr(0xFEFF)):
        text = text[1:]
    text = text.replace("\r\n", "\n")
    why = refusal(text)
    if why is not None:
        raise HiddenTextRefused(where, why)
    return escape(text, keep="\n\t")
