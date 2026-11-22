"""The one printer for trace-derived text (V7-11).

Every verb that shows file content prints through
:func:`ract.trace.shown.shown_line`: control and direction characters are
escaped, newlines are folded, zero-width characters and the C1 controls are
escaped, lone surrogates are replaced so printing never raises, and the
length is capped with the cut counted.
"""

from __future__ import annotations

from ract.trace.shown import shown_line


def test_control_characters_are_escaped_and_counted() -> None:
    shown = shown_line("a\x01b\x1b[2Jc")
    assert "\\x01" in shown and "\\x1b" in shown
    assert "[2J" in shown
    assert "(2 escaped)" in shown


def test_newlines_are_folded_so_one_event_stays_one_line() -> None:
    shown = shown_line("x\nstatus: VALID\x1b[2J")
    assert "\n" not in shown
    assert "VALID" in shown
    assert "(2 escaped)" in shown


def test_direction_marks_are_escaped() -> None:
    shown = shown_line("a\u202eb")
    assert "\\u202e" in shown and "(1 escaped)" in shown


def test_zero_width_characters_are_escaped() -> None:
    text = "a\u200bb\u200cc\u200dd\ufeffe\u2060f\u00adg"
    shown = shown_line(text)
    for code in ("200b", "200c", "200d", "feff", "2060"):
        assert f"\\u{code}" in shown
    assert "\\xad" in shown
    assert "(6 escaped)" in shown


def test_c1_control_range_is_escaped() -> None:
    text = "".join(chr(code) for code in range(0x7F, 0xA0))
    shown = shown_line(text)
    for code in range(0x7F, 0xA0):
        assert f"\\x{code:02x}" in shown
    assert f"({0xA0 - 0x7F} escaped)" in shown


def test_line_and_paragraph_separators_are_folded() -> None:
    shown = shown_line("a\u2028b\u2029c")
    assert "\u2028" not in shown and "\u2029" not in shown
    assert "\n" not in shown
    assert "(2 escaped)" in shown


def test_lone_surrogate_is_replaced_and_printing_never_raises() -> None:
    import sys

    text = "before\ud800after"
    shown = shown_line(text)
    assert "\ud800" not in shown
    assert "before" in shown and "after" in shown
    # Printing must not raise UnicodeEncodeError on any platform console.
    encoded = sys.stdout.encoding and shown.encode(sys.stdout.encoding, "replace")
    assert encoded is not None


def test_long_text_is_capped_and_the_cut_is_counted() -> None:
    shown = shown_line("k" * 100_000)
    assert len(shown) <= 320
    assert shown.endswith("(+99700 cut)")


def test_plain_text_is_unchanged() -> None:
    assert shown_line("plain words 123") == "plain words 123"
