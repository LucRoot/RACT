"""A cut-off finish word is sticky in a stream, and every provider's cut word reads as a cut.

A server that sends a cut-off finish reason (`length`, `max_tokens`) and then
a later chunk with `stop` must not turn a cut reply into a complete one: the
reply stays cut. The words providers use for "the output limit was hit" all
read as `length` wherever a cut reply is judged.
"""

from __future__ import annotations

import pytest

from ract.providers.model_reply import alias_finish
from ract.tool_calls import accumulate_stream


def _chunk(text: str = "", finish: str | None = None) -> dict:
    return {
        "choices": [
            {"delta": {"content": text} if text else {}, "finish_reason": finish}
        ]
    }


def _finish_of(chunks: list[dict]) -> object:
    return accumulate_stream(chunks)["choices"][0]["finish_reason"]


@pytest.mark.parametrize("cut", ["length", "max_tokens", "MAX_TOKENS", "Length"])
def test_a_cut_finish_is_not_replaced_by_a_later_stop(cut: str) -> None:
    chunks = [_chunk("part", cut), _chunk("", "stop")]
    assert alias_finish(_finish_of(chunks)) == "length"


@pytest.mark.parametrize("cut", ["length", "max_tokens"])
def test_a_cut_finish_after_a_stop_still_counts_as_a_cut(cut: str) -> None:
    chunks = [_chunk("part", "stop"), _chunk("", cut)]
    assert alias_finish(_finish_of(chunks)) == "length"


@pytest.mark.parametrize("word", ["stop", "tool_calls", "end_turn"])
def test_a_plain_finish_is_kept_as_it_is(word: str) -> None:
    assert _finish_of([_chunk("done"), _chunk("", word)]) == word


def test_no_finish_at_all_stays_none() -> None:
    assert _finish_of([_chunk("a"), _chunk("b")]) is None


def test_the_last_non_cut_word_is_kept_when_there_is_no_cut() -> None:
    assert _finish_of([_chunk("a", "tool_calls"), _chunk("", "stop")]) == "stop"


@pytest.mark.parametrize(
    "word",
    [
        "length",
        "LENGTH",
        " Length\n",
        "max_tokens",
        "MAX_TOKENS",
        "max_output_tokens",
        "MAX_OUTPUT_TOKENS",
    ],
)
def test_every_cut_word_reads_as_length(word: str) -> None:
    assert alias_finish(word) == "length"


@pytest.mark.parametrize(
    "word",
    [
        "stop",
        "tool_calls",
        "function_call",
        "end_turn",
        "content_filter",
        "",
        None,
        0,
        ["length"],
    ],
)
def test_other_words_are_not_read_as_a_cut(word: object) -> None:
    assert alias_finish(word) != "length"
