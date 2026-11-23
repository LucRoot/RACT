"""V7-R21: conformance of the tool-call repair through the fake model server.

Malformed tool calls are sent through the scripted fake server exactly as a
client receives them (the server's chat completion reply, the arguments decoded
from the JSON text of each call), then checked by the weak-model tool contract.
One reply is a plain text answer with no tool call, which must still be possible:
the choice list always offers the explicit "no tool, I am finished" option.
"""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from ract.executor.tool_args import FINISHED, choice_options, repair_call
from ract.executor.tool_gate import ToolArgSchema, ToolArgSpec
from tests.fixtures.fake_model_server import Scenario

READ = ToolArgSchema(
    args=(
        ToolArgSpec("path", str),
        ToolArgSpec("limit", int, optional=True),
        ToolArgSpec("ratio", float, optional=True),
    )
)
HUGE = "9" * 5000
MALFORMED: list[tuple[dict[str, Any], bool]] = [
    ({"path": "src/calc.py", "colour": "red"}, True),
    ({"path": "src/calc.py", "limit": "20"}, True),
    ({"path": "src/calc.py", "limit": HUGE}, False),
    ({"path": "src/calc.py", "ratio": "1e999"}, False),
    ({"limit": "3"}, False),
]


def _scenario() -> Scenario:
    turns: list[dict[str, Any]] = [
        {
            "reply": {
                "kind": "tool_calls",
                "calls": [{"name": "read_file", "arguments": args}],
            }
        }
        for args, _ in MALFORMED
    ]
    turns.append(
        {"reply": {"kind": "text", "content": "No tool is needed; I am finished."}}
    )
    return Scenario.from_dict(
        {"name": "v7_r21_conformance", "model": "fake-coder", "turns": turns},
        name="v7_r21_conformance",
    )


def _ask(base_url: str, model: str) -> dict[str, Any]:
    body = json.dumps(
        {"model": model, "messages": [{"role": "user", "content": "read the file"}]}
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def test_malformed_calls_through_the_fake_server_are_repaired_or_refused(
    fake_model_server: Any,
) -> None:
    server = fake_model_server(_scenario())
    for sent, expected_ok in MALFORMED:
        message = _ask(server.base_url, "fake-coder")["choices"][0]["message"]
        call = message["tool_calls"][0]
        decoded = json.loads(call["function"]["arguments"])
        assert decoded == sent, "the server must send the call as scripted"
        outcome = repair_call(READ, decoded, risky=False)
        assert outcome.ok is expected_ok, (sent, outcome.reason)
        if not expected_ok:
            assert outcome.args == decoded, "a refused call is never changed"


def test_the_finish_option_is_offered_and_a_text_answer_needs_no_tool(
    fake_model_server: Any,
) -> None:
    server = fake_model_server(_scenario())
    for _ in MALFORMED:
        _ask(server.base_url, "fake-coder")
    message = _ask(server.base_url, "fake-coder")["choices"][0]["message"]
    assert not message.get("tool_calls")
    assert "finished" in (message.get("content") or "").lower()
    offered = choice_options(["read_file"])
    assert offered[-1] == FINISHED
    assert offered.count(FINISHED) == 1
