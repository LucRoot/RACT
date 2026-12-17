"""A step that ends on tool-call markup RACT could not read shows how it began.

The model is scripted, one reply per turn (no network). Both replies hold a
tool call whose JSON has a raw newline inside a string, so neither reads. The
error carries the first 200 characters of the last reply, escaped, cut with
dots and redacted, so a field test leaves a real sample to look at.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ract.rooted import Rooted
from ract.tools.loop import StepWork, work_with_tools
from tests.test_step_agent_loop import CALC, Model

BROKEN = 'Sure thing. {"tool": "read_file", "arguments": {"path": "src/\ncalc.py"}}'
KEY = "sk-throwaway-" + "R" * 32


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "src").mkdir(parents=True)
    (root / "src" / "calc.py").write_bytes(CALC)
    return root


def _error(ws: Path, second: str) -> str:
    model = Model(BROKEN, second)
    work = StepWork()
    done = work_with_tools(model, "fix add", ws, work=work)
    assert not done.is_ok()
    assert len(model.requests) == 2
    assert work.reformat_sent
    return str(done.error)


def test_the_error_shows_the_start_of_the_second_reply(ws: Path) -> None:
    second = 'Here is the call. {"tool": "read_file", "arguments": {"path": "a\nb"}}'
    message = _error(ws, second)
    assert "The reply contains tool-call markup RACT could not read" in message
    assert "(after one reformat request); the reply began: " in message
    assert "Here is the call. " in message
    assert "Sure thing" not in message
    assert "\n" not in message


def test_a_long_reply_is_cut_at_two_hundred_characters(ws: Path) -> None:
    second = 'x {"tool": "read_file", "arguments": {"path": "a\nb"}} ' + "w" * 600
    message = _error(ws, second)
    began = message.split("the reply began: ", 1)[1]
    shown = began.split(" It was not used")[0]
    assert shown.endswith("...")
    assert len(shown) <= 200
    assert "w" * 300 not in message


def test_a_control_character_and_an_ansi_escape_are_shown_escaped(ws: Path) -> None:
    second = '\x1b[31mred\x07 {"tool": "read_file", "arguments": {"path": "a\nb"}}'
    message = _error(ws, second)
    assert "\x1b" not in message and "\x07" not in message
    assert "the reply began: " in message


def test_something_shaped_like_a_key_is_redacted(ws: Path) -> None:
    second = f'key {KEY} {{"tool": "read_file", "arguments": {{"path": "a\nb"}}}}'
    message = _error(ws, second)
    assert KEY not in message
    assert "R" * 20 not in message
    assert "the reply began: key " in message


def test_an_unreadable_reply_with_no_text_says_so(ws: Path) -> None:
    # A nameless tool_calls block with no text is not an empty reply.
    nameless: dict[str, Any] = {
        "choices": [
            {
                "message": {"content": "", "tool_calls": [{"function": {}}]},
                "finish_reason": "stop",
            }
        ]
    }
    asked: list[Any] = []

    def model(messages: list[dict[str, Any]]) -> Rooted[dict[str, Any]]:
        asked.append(messages)
        return Rooted(value=nameless, assumption="scripted", confidence=1.0)

    done = work_with_tools(model, "fix add", ws, work=StepWork())
    assert not done.is_ok()
    assert len(asked) == 2
    assert "(after one reformat request); the reply had no text" in str(done.error)
    assert "the reply was empty" not in str(done.error)
