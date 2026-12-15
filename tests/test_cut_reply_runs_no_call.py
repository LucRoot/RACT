"""A reply cut at the output limit never runs a tool call.

A server that repairs cut arguments can turn a cut write_file into a valid,
shorter one. Whatever the arguments look like, a reply the provider reports as
cut (finish length or max_tokens, in any case) is void: nothing runs.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ract import turn_context
from ract.rooted import Rooted
from ract.tool_calls import ToolSignature, extract
from ract.tools.loop import LoopBudgets, answer_with_tools

TOOLS = [ToolSignature("write_file", frozenset({"file_path", "content"}))]
CALL = {
    "id": "c1",
    "type": "function",
    "function": {
        "name": "write_file",
        "arguments": json.dumps({"file_path": "a.txt", "content": "short"}),
    },
}


def _reply(finish: str) -> dict[str, Any]:
    return {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "", "tool_calls": [CALL]},
                "finish_reason": finish,
            }
        ]
    }


@pytest.mark.parametrize("finish", ["length", "max_tokens", "MAX_TOKENS", "Length"])
def test_a_cut_reply_with_valid_native_arguments_runs_nothing(finish: str) -> None:
    result = extract(_reply(finish), TOOLS, max_tokens=1024)
    assert result.value is not None
    assert result.value.outcome == "truncated"
    assert result.value.calls == ()
    assert "output limit" in (result.error or "")
    assert not result.is_ok()


@pytest.mark.parametrize("finish", ["stop", "tool_calls", "STOP"])
def test_the_same_call_with_a_complete_finish_still_runs(finish: str) -> None:
    result = extract(_reply(finish), TOOLS)
    assert result.is_ok()
    assert result.value is not None
    assert result.value.outcome == "tool_calls"
    assert [c.name for c in result.value.calls] == ["write_file"]


@pytest.mark.parametrize("finish", ["length", "MAX_TOKENS"])
def test_a_cut_reply_with_partial_markup_is_void_not_reformatted(
    finish: str,
) -> None:
    reply = {
        "choices": [
            {
                "message": {"content": '<tool_call>{"name": "write_file", "arg'},
                "finish_reason": finish,
            }
        ]
    }
    result = extract(reply, TOOLS)
    assert result.value is not None and result.value.outcome == "truncated"


@pytest.mark.parametrize("finish", ["length", "max_tokens", "MAX_TOKENS", "Length"])
def test_the_loop_runs_no_call_from_a_cut_reply_and_says_so(
    finish: str, tmp_path: Path
) -> None:
    requests: list[Any] = []

    def model(messages: list[dict[str, Any]]) -> Rooted[dict[str, Any]]:
        requests.append(messages)
        return Rooted(
            value=_reply(finish), assumption="scripted", confidence=1.0
        )

    events: list[tuple[str, dict]] = []
    turn_context.bind(None, lambda kind, data: events.append((kind, data)))
    try:
        result = answer_with_tools(
            model, "write it", tmp_path, budgets=LoopBudgets()
        )
    finally:
        turn_context.bind(None)
    assert not result.is_ok()
    assert "output limit" in (result.error or "")
    assert len(requests) == 1
    assert not [d for k, d in events if k == "tool.call.started"]
    assert list(tmp_path.iterdir()) == []
