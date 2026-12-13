"""The trace screens measure width in terminal columns, not characters.

A wide (East Asian) character takes two columns. Wrapping and column padding
that counted characters let a line of such text run past 80, 60 or 40
columns; they now measure with ``cell_len``, the way ``ract eval compare``
does.
"""

from __future__ import annotations

import pytest
from rich.cells import cell_len

from ract.trace import cli_trace
from ract.trace.inspect import _columns, _row, _wrap

WIDE_WORDS = " ".join(["中文字" * 3] * 12)  # 12 words of 9 wide characters


@pytest.mark.parametrize("width", [80, 60, 40])
def test_wrapped_wide_text_fits_the_screen(width: int) -> None:
    lines = _wrap(WIDE_WORDS, width, first="  ", rest="    ")
    assert lines
    assert all(cell_len(line) <= width for line in lines), lines
    # Nothing is cut: every character comes back.
    assert "".join(line.strip().replace(" ", "") for line in lines) == (
        WIDE_WORDS.replace(" ", "")
    )


@pytest.mark.parametrize("width", [80, 60, 40])
def test_one_long_wide_word_is_split_to_fit(width: int) -> None:
    word = "中" * 100
    lines = _wrap(word, width, first="  ", rest="  ")
    assert all(cell_len(line) <= width for line in lines), lines
    assert "".join(line.strip() for line in lines) == word


def test_columns_line_up_by_screen_width() -> None:
    rows = [["中文", "a"], ["ab", "b"]]
    widths = _columns(rows)
    lines = [_row(row, widths) for row in rows]
    # The second column starts at the same screen column on both lines.
    starts = [cell_len(line[: line.rindex(row[1])]) for line, row in zip(lines, rows)]
    assert starts[0] == starts[1]


@pytest.mark.parametrize("width", [80, 60, 40])
def test_a_long_reason_line_is_folded(
    width: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COLUMNS", str(width))
    reason = "the chain breaks at an event whose hash " + "中" * 60
    cli_trace._say(f"reason: {reason}", first="  ", rest="    ")
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) > 1
    assert all(cell_len(line) <= width for line in lines), lines
