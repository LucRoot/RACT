"""V7-R14 and V7-R21 at work in the agent loops (not only as pure helpers).

Loop detection judges a repeat on the call and its result: three identical
calls with the same result stop the step agent loop and hand the decision to
the operator (the answer loop, which only reads, gets one turn without tools to
answer); a repeat whose result changes is polling and goes on. The tool
contract repairs a read tool's arguments deterministically and never repairs a
writing tool's. The model is scripted, one reply per turn.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from ract import turn_context
from ract.executor.tool_args import repair_call
from ract.executor.tool_gate import ToolArgSchema, ToolArgSpec
from ract.rooted import Rooted
from ract.tools.loop import LoopBudgets, StepWork, answer_with_tools, work_with_tools

CALC = b"def add(a, b):\n    return a - b\n"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "src").mkdir(parents=True)
    (root / "src" / "calc.py").write_bytes(CALC)
    return root


class Model:
    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.requests: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]]) -> Rooted[dict[str, Any]]:
        self.requests.append([dict(m) for m in messages])
        content = self.replies.pop(0) if self.replies else json.dumps({"final": "done"})
        return Rooted(
            value={
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}]
            },
            assumption="scripted",
            confidence=1.0,
        )


def _call(tool: str, **arguments: Any) -> str:
    return json.dumps({"tool": tool, "arguments": arguments})


def _work(ws: Path, model: Model) -> tuple[Rooted[StepWork], list[tuple[str, dict]]]:
    events: list[tuple[str, dict]] = []
    turn_context.bind(None, lambda kind, data: events.append((kind, data)))
    try:
        result = work_with_tools(
            model, "Make add() add.", ws, budgets=LoopBudgets(), work=StepWork()
        )
    finally:
        turn_context.bind(None)
    return result, events


def test_identical_call_and_result_three_times_stops_the_step_and_asks(
    ws: Path,
) -> None:
    same = _call("read_file", path="src/calc.py")
    model = Model(same, same, same, same, same)
    result, events = _work(ws, model)
    assert not result.is_ok()
    assert "same result 3 times" in (result.error or "")
    assert "ask again" in (result.error or "")
    # The step stopped at the third call: no fourth request was made.
    assert len(model.requests) == 3
    assert any(
        kind == "notice" and data.get("reason") == "identical_repeat"
        for kind, data in events
    )


def test_polling_with_changing_output_is_not_a_loop(ws: Path) -> None:
    """The same read three times, the file changing between reads, goes on."""
    calc = ws / "src" / "calc.py"
    read = _call("read_file", path="src/calc.py")

    class Changing(Model):
        def __call__(self, messages):
            calc.write_bytes(CALC + f"# poll {len(self.requests)}\n".encode())
            return super().__call__(messages)

    model = Changing(
        read, read, read, read, json.dumps({"final": "it changed each time"})
    )
    result, _ = _work(ws, model)
    assert result.is_ok(), result.error
    assert len(model.requests) == 5


def test_the_answer_loop_ends_a_repeat_with_one_turn_without_tools(ws: Path) -> None:
    same = _call("read_file", path="src/calc.py")
    model = Model(same, same, same, json.dumps({"final": "answered from what I read"}))
    turn_context.bind(None, lambda kind, data: None)
    try:
        result = answer_with_tools(model, "Is add() right?", ws, budgets=LoopBudgets())
    finally:
        turn_context.bind(None)
    assert result.unwrap() == "answered from what I read"
    assert "same result 3 times" in model.requests[-1][-1]["content"]


def test_a_file_edited_past_the_limit_stops_the_step(ws: Path) -> None:
    """Edits that each change the file still stop at the per-file limit (eight)."""
    calc = ws / "src" / "calc.py"
    replies = []
    content = CALC
    for n in range(10):
        new = content + f"# {n}\n".encode()
        replies.append(
            _call(
                "write_file",
                path="src/calc.py",
                content=new.decode(),
                expected_digest=hashlib.sha256(content).hexdigest(),
            )
        )
        content = new
    model = Model(*replies)
    result, events = _work(ws, model)
    assert not result.is_ok()
    assert "edited more than 8 times" in (result.error or ""), result.error
    assert calc.read_bytes().count(b"\n# ") == 9


def test_a_read_tools_string_number_is_repaired_and_recorded(ws: Path) -> None:
    model = Model(
        _call("read_file", path="src/calc.py", limit="1"), json.dumps({"final": "ok"})
    )
    result, events = _work(ws, model)
    assert result.is_ok(), result.error
    started = [data for kind, data in events if kind == "tool.call.started"]
    assert "coerced limit to int" in started[0]["repairs"]
    finished = [data for kind, data in events if kind == "tool.call.finished"]
    assert finished[0]["ok"] is True


def test_a_writing_tools_arguments_are_never_repaired(ws: Path) -> None:
    model = Model(
        _call(
            "edit_file",
            path="src/calc.py",
            old="a - b",
            new="a + b",
            expected_digest=hashlib.sha256(CALC).hexdigest(),
            replace_all="false",
        ),
        json.dumps({"final": "tried"}),
    )
    result, events = _work(ws, model)
    started = [data for kind, data in events if kind == "tool.call.started"]
    assert not any("coerced" in r for r in started[0]["repairs"])
    finished = [data for kind, data in events if kind == "tool.call.finished"]
    assert finished[0]["ok"] is False
    assert (ws / "src" / "calc.py").read_bytes() == CALC


@pytest.mark.parametrize(
    "text", ["9" * 5000, "1e999", "-1e999", "nan", "inf", " 1" + "0" * 50]
)
def test_a_hostile_number_text_is_never_coerced(text: str) -> None:
    schema = ToolArgSchema(
        args=(ToolArgSpec(name="n", type_=int), ToolArgSpec(name="x", type_=float))
    )
    for key in ("n", "x"):
        args = {"n": 1, "x": 1.0, key: text}
        outcome = repair_call(schema, args, risky=False)
        assert outcome.ok is False
        assert outcome.args == args


# ---------------------------------------------------------------------------
# Round two: the paths a fresh reader found open
# ---------------------------------------------------------------------------


def test_the_same_call_and_result_three_times_apart_stops_the_step(ws: Path) -> None:
    """A, B, A, C, A: the repeat need not be back to back."""
    (ws / "src" / "b.py").write_bytes(b"b\n")
    (ws / "src" / "c.py").write_bytes(b"c\n")
    a = _call("read_file", path="src/calc.py")
    model = Model(
        a,
        _call("read_file", path="src/b.py"),
        a,
        _call("read_file", path="src/c.py"),
        a,
    )
    result, _ = _work(ws, model)
    assert not result.is_ok()
    assert "same result 3 times" in (result.error or "")
    assert len(model.requests) == 5


def test_a_null_argument_is_the_same_call(ws: Path) -> None:
    """``{"path": p}`` and ``{"path": p, "limit": null}`` run the same read."""
    plain = _call("read_file", path="src/calc.py")
    nulled = _call("read_file", path="src/calc.py", limit=None)
    model = Model(plain, nulled, plain)
    result, _ = _work(ws, model)
    assert not result.is_ok()
    assert "same result 3 times" in (result.error or "")


def test_two_calls_alternating_with_unchanged_results_stop_the_step(ws: Path) -> None:
    (ws / "src" / "b.py").write_bytes(b"b\n")
    a, b = _call("read_file", path="src/calc.py"), _call("read_file", path="src/b.py")
    model = Model(a, b, a, b, a)
    result, events = _work(ws, model)
    assert not result.is_ok()
    reasons = [d.get("reason") for k, d in events if k == "notice"]
    assert reasons == ["alternation"]
    assert len(model.requests) == 4


def _patch(n: int, old: str, new: str, path: str = "src/calc.py") -> str:
    return _call(
        "apply_patch",
        patch=f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-{old}\n+{new}\n",
    )


def test_patches_and_path_spellings_count_toward_one_files_edit_limit(ws: Path) -> None:
    calc = ws / "src" / "calc.py"
    calc.write_bytes(b"v0\n")
    spellings = ["src/calc.py", "./src/calc.py"]
    replies = [_patch(n, f"v{n}", f"v{n + 1}", spellings[n % 2]) for n in range(10)]
    model = Model(*replies)
    result, _ = _work(ws, model)
    assert not result.is_ok()
    assert "edited more than 8 times" in (result.error or ""), result.error
    assert calc.read_bytes() == b"v9\n"


def test_an_unknown_key_on_a_read_tool_is_refused_strictly(ws: Path) -> None:
    """The schemas are strict: a key the tool does not take is refused in words
    before anything runs (the model hears why), never silently dropped."""
    model = Model(
        _call("read_file", path="src/calc.py", colour="blue"),
        json.dumps({"final": "ok"}),
    )
    result, events = _work(ws, model)
    assert not [d for k, d in events if k == "tool.call.finished" and d.get("ok")]
    assert "colour" in model.requests[1][-1]["content"]


def test_an_unknown_key_on_a_writing_tool_is_refused_not_stripped(ws: Path) -> None:
    model = Model(
        _call(
            "edit_file",
            path="src/calc.py",
            old="a - b",
            new="a + b",
            expected_digest=hashlib.sha256(CALC).hexdigest(),
            colour="blue",
        ),
        json.dumps({"final": "tried"}),
    )
    _, events = _work(ws, model)
    assert (ws / "src" / "calc.py").read_bytes() == CALC
    assert not [d for k, d in events if k == "tool.call.started"]
    assert "colour" in model.requests[1][-1]["content"]


def test_a_near_miss_key_on_a_writing_tool_is_refused_not_renamed(ws: Path) -> None:
    """``target_path`` is not renamed to ``path`` for a tool that writes."""
    model = Model(
        _call("write_file", target_path="src/new.py", content="x = 1" + chr(10)),
        json.dumps({"final": "tried"}),
    )
    _, events = _work(ws, model)
    assert not (ws / "src" / "new.py").exists()
    assert not [d for k, d in events if k == "tool.call.started"]
    assert "exact names" in model.requests[1][-1]["content"]


def test_a_near_miss_key_on_a_read_tool_is_still_repaired_and_recorded(
    ws: Path,
) -> None:
    model = Model(
        _call("read_file", file_path="src/calc.py"), json.dumps({"final": "ok"})
    )
    result, events = _work(ws, model)
    assert result.is_ok(), result.error
    started = [d for k, d in events if k == "tool.call.started"]
    assert started and started[0]["repairs"]


def test_the_answer_loop_tells_the_operator_and_labels_the_stop_as_its_own(
    ws: Path,
) -> None:
    same = _call("read_file", path="src/calc.py")
    model = Model(same, same, same, json.dumps({"final": "answered"}))
    events: list[tuple[str, dict]] = []
    turn_context.bind(None, lambda kind, data: events.append((kind, data)))
    try:
        answer_with_tools(model, "Is add() right?", ws, budgets=LoopBudgets())
    finally:
        turn_context.bind(None)
    assert any(
        k == "notice" and d.get("reason") == "identical_repeat" for k, d in events
    )
    last = model.requests[-1][-1]["content"]
    assert "[RACT's own message]\nTool use has stopped:" in last
    assert "ask again" not in last.split("[RACT's own message]")[-1]


def test_every_tool_list_ends_with_the_option_to_call_no_tool() -> None:
    from ract.tools.loop import answer_tools, tool_lines, work_tools

    for tools in (answer_tools(), work_tools()):
        lines = tool_lines(tools).splitlines()
        assert lines[-1].startswith("- no tool, I am finished")
        assert sum("I am finished" in line for line in lines) == 1
