"""The hostile edges of trace inspect and of the agent-loop wiring (V7-12, V7-R14, V7-R21).

Each test here failed against the code an independent reader probed: a null
argument hid writes from the edit counter, inspect took quadratic time on a
large trace and printed without bound, a matching body was called OK on a
trace whose chain was broken, a linked body store was followed, repairs and
loop stops were missing from the trace, and a model that kept calling tools
after a stop was asked again until the turn budget ran out.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ract import turn_context
from ract.rooted import Rooted
from ract.tools.loop import LoopBudgets, StepWork, answer_with_tools, work_with_tools

RUN_ID = "cd" * 16
CALC = b"def add(a, b):\n    return a - b\n"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "src").mkdir(parents=True)
    (root / "src" / "calc.py").write_bytes(CALC)
    return root


class Model:
    def __init__(self, *replies: str, forever: str | None = None) -> None:
        self.replies = list(replies)
        self.forever = forever
        self.requests: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]]) -> Rooted[dict[str, Any]]:
        self.requests.append([dict(m) for m in messages])
        if self.replies:
            content = self.replies.pop(0)
        else:
            content = self.forever or json.dumps({"final": "done"})
        return Rooted(
            value={
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}]
            },
            assumption="scripted",
            confidence=1.0,
        )


def _call(tool: str, **arguments: Any) -> str:
    return json.dumps({"tool": tool, "arguments": arguments})


# ---------------------------------------------------------------------------
# The wiring
# ---------------------------------------------------------------------------


def test_a_null_argument_does_not_hide_writes_from_the_edit_counter(ws: Path) -> None:
    calc = ws / "src" / "calc.py"
    replies = []
    content = CALC
    for n in range(12):
        new = content + f"# {n}\n".encode()
        replies.append(
            _call(
                "write_file",
                path="src/calc.py",
                content=new.decode(),
                expected_digest=hashlib.sha256(content).hexdigest(),
                create=None,
            )
        )
        content = new
    turn_context.bind(None, lambda kind, data: None)
    try:
        result = work_with_tools(
            Model(*replies), "edit", ws, budgets=LoopBudgets(), work=StepWork()
        )
    finally:
        turn_context.bind(None)
    assert not result.is_ok()
    assert "edited more than 8 times" in (result.error or "")
    assert calc.read_bytes().count(b"\n# ") == 9


def test_after_a_stop_the_answer_loop_gives_one_turn_and_no_more(ws: Path) -> None:
    same = _call("read_file", path="src/calc.py")
    model = Model(same, same, same, forever=same)
    turn_context.bind(None, lambda kind, data: None)
    try:
        result = answer_with_tools(model, "Is add() right?", ws, budgets=LoopBudgets())
    finally:
        turn_context.bind(None)
    assert not result.is_ok()
    assert "kept calling tools after tool use stopped" in (result.error or "")
    # Three calls, the summary turn, and nothing after it.
    assert len(model.requests) == 4


def _traced(folder: Path, fn) -> list[Any]:
    """Run *fn* inside a real run trace and return the trace's events."""
    from ract.trace.run_trace import run_trace, trace_path
    from ract.trace.writer import read_trace_document

    turn_context.bind(None, lambda kind, data: None)
    try:
        with run_trace(folder, RUN_ID):
            fn()
    finally:
        turn_context.bind(None)
    return list(read_trace_document(trace_path(folder, RUN_ID)).events)


def test_a_repair_is_recorded_in_the_trace_on_the_call(ws: Path) -> None:
    model = Model(
        _call("read_file", path="src/calc.py", limit="1"), json.dumps({"final": "ok"})
    )
    events = _traced(
        ws.parent,
        lambda: work_with_tools(
            model, "read", ws, budgets=LoopBudgets(), work=StepWork()
        ),
    )
    pre = [e.payload for e in events if e.kind == "tool.invocation.pre"]
    assert pre and pre[0]["repairs"] == ["coerced limit to int"]


def test_a_loop_stop_is_recorded_in_the_trace(ws: Path) -> None:
    same = _call("read_file", path="src/calc.py")
    model = Model(same, same, same)
    events = _traced(
        ws.parent,
        lambda: work_with_tools(
            model, "read", ws, budgets=LoopBudgets(), work=StepWork()
        ),
    )
    stops = [e.payload for e in events if e.kind == "loop.stopped"]
    assert stops == [
        {
            "reason": "identical_repeat",
            "tool_id": "read_file",
            "text": stops[0]["text"],
            "action": "step_stopped",
        }
    ]


@pytest.mark.parametrize("text", ["١٢", "１２", "10" * 30])
def test_only_short_ascii_number_text_is_coerced(text: str) -> None:
    from ract.executor.tool_args import repair_call
    from ract.executor.tool_gate import ToolArgSchema, ToolArgSpec

    schema = ToolArgSchema(args=(ToolArgSpec(name="n", type_=int),))
    assert repair_call(schema, {"n": text}, risky=False).ok is False


def test_a_huge_integer_is_not_coerced_to_a_float() -> None:
    from ract.executor.tool_args import repair_call
    from ract.executor.tool_gate import ToolArgSchema, ToolArgSpec

    schema = ToolArgSchema(args=(ToolArgSpec(name="x", type_=float),))
    outcome = repair_call(schema, {"x": 10**400}, risky=False)
    assert outcome.ok is False and outcome.args == {"x": 10**400}


# ---------------------------------------------------------------------------
# trace inspect
# ---------------------------------------------------------------------------


def _event(kind: str, payload: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        kind=kind, payload=payload, run_id=bytes.fromhex(RUN_ID), step_id=None
    )


def test_a_large_trace_is_assembled_and_drawn_in_linear_time() -> None:
    from ract.trace.inspect import MAX_SCREEN_ROWS, render_timeline, view_from_events

    n = 40_000
    events = []
    digests = ["\x1b[2J" + "a" * 5000, 123, ["x"], None, "", "f" * 64, "e" * 64]
    for i in range(n):
        events.append(_event("step.started", {}))
        # V7-R18: a prefix digest of every shape, and many models.
        events.append(
            _event("context.assembled", {"prefix_digest": digests[i % len(digests)]})
        )
        events.append(
            _event(
                "model.request",
                {
                    "purpose": f"p{i % 500}",
                    "request_digest": "0" * 64,
                    "provider": ["a"] * 100 if i % 7 == 0 else "p",
                    "model": f"m{i % 30}",
                },
            )
        )
        events.append(
            _event("model.response", {"usage": {"input_tokens": 1, "output_tokens": 1}})
        )
        events.append(_event("model.response", {"usage": {"input_tokens": 1}}))
        events.append(_event("tool.invocation.pre", {"tool_id": "read_file"}))
        events.append(_event("step.committed", {}))
    started = time.monotonic()
    view = view_from_events(events)
    screens = {width: render_timeline(view, width) for width in (80, 60, 40)}
    elapsed = time.monotonic() - started
    assert elapsed < 20, elapsed
    assert len(view.steps) == n
    headings = [
        "steps",
        "requests by purpose",
        "prompt prefix",
        "gate decisions",
        "halt cause",
    ]
    # The lines one row of each section takes at 80, 60 and 40 columns, from
    # its layout (V7-R18): a step is one line, then two (tokens below), then
    # three labelled lines; a purpose is one line; a prompt prefix row is one,
    # then two (state below), then three; a gate is one, then two. Every value
    # shown is capped, so the bound never grows with n. The slack covers the
    # heading, the blank line, the "more ... not shown" line and the note.
    per_row = {
        "steps": {80: 1, 60: 2, 40: 3},
        "requests by purpose": {80: 1, 60: 1, 40: 1},
        "prompt prefix": {80: 1, 60: 2, 40: 3},
        "gate decisions": {80: 1, 60: 2, 40: 2},
        "halt cause": {80: 0, 60: 0, 40: 0},
    }
    slack = 15
    for width, lines in screens.items():
        starts = [lines.index(h) for h in headings]
        for name, start, end in zip(headings, starts, starts[1:] + [len(lines)]):
            size = end - start
            bound = per_row[name][width] * MAX_SCREEN_ROWS + slack
            assert size <= bound, (width, name, size, bound)
        # Capped: every section says how many rows it left out.
        assert any(f"{n - MAX_SCREEN_ROWS:,} more steps" in line for line in lines)
        assert any(f"{n - MAX_SCREEN_ROWS:,} more requests" in line for line in lines)
        assert any("more gate decisions" in line for line in lines)
        assert all(len(line) <= width for line in lines)
        assert not any("\x1b" in line for line in lines)
        flat = " ".join(" ".join(lines).split())
        assert "system and tools changed" in flat


def test_json_lists_are_capped_and_the_omitted_counts_said() -> None:
    from ract.trace.inspect import MAX_JSON_ROWS, run_inspect, view_from_events

    events = [_event("step.started", {}) for _ in range(MAX_JSON_ROWS + 7)]
    import ract.trace.inspect as ti

    view = view_from_events(events)
    view.label = "big"
    original = ti.load_run
    ti.load_run = lambda path, label="": view  # type: ignore[assignment]
    try:
        out = io.StringIO()
        assert run_inspect(Path("unused"), json_output=True, out=out) == 0
    finally:
        ti.load_run = original  # type: ignore[assignment]
    document = json.loads(out.getvalue())
    assert len(document["steps"]) == MAX_JSON_ROWS
    assert document["omitted"]["steps"] == 7


def _record_kept(folder: Path, body_text: str) -> Path:
    from ract.trace.model_record import record_request
    from ract.trace.run_trace import run_trace, trace_path

    with run_trace(folder, RUN_ID, keep_prompts=True) as writer:
        writer.emit("run.started", {})
        record_request(
            provider="local",
            model="sample",
            adapter="local_http",
            body=body_text.encode("utf-8"),
            messages=[{"role": "user", "content": "hello"}],
            purpose="edit",
        )
    return trace_path(folder, RUN_ID)


def test_a_matching_body_on_a_broken_chain_is_not_called_ok(tmp_path: Path) -> None:
    """The body AND the trace's digest of it are both changed: the body matches
    the edited record, but the chain does not verify, so the record vouches for
    nothing."""
    from ract.trace.inspect import RESULT_MISMATCH, run_inspect
    from ract.trace.run_trace import prompts_root

    body = json.dumps({"messages": [{"role": "user", "content": "hello"}]})
    events = _record_kept(tmp_path, body)
    lines = events.read_text(encoding="utf-8").splitlines(keepends=True)
    record_line = lines[-1]
    payload = json.loads(record_line)
    ref = payload["payload"]["body_ref"]
    store = prompts_root() / RUN_ID / ref
    kept = json.loads(store.read_text(encoding="utf-8"))
    forged = body.replace("hello", "HELLO")
    kept["body"] = forged
    store.write_text(json.dumps(kept), encoding="utf-8")
    old_digest = payload["payload"]["body_digest"]
    # The body digest is keyed: the forger is given the project's key here,
    # so only the broken chain can tell.
    from ract.trace import item_key

    key = item_key.load_for_trace(events)
    new_digest = item_key.digest(key, forged.encode())
    assert new_digest != hashlib.sha256(forged.encode()).hexdigest()
    lines[-1] = record_line.replace(
        f'"body_digest":"{old_digest}"', f'"body_digest":"{new_digest}"'
    )
    assert lines[-1] != record_line
    events.write_text("".join(lines), encoding="utf-8")
    out = io.StringIO()
    code = run_inspect(events, model_view="1", out=out, err=io.StringIO())
    assert code == 1
    assert f"result: {RESULT_MISMATCH}" in out.getvalue()
    assert "chain: not verified" in out.getvalue()


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_a_junctioned_body_store_is_not_followed(tmp_path: Path) -> None:
    import _winapi  # type: ignore[import-not-found]

    from ract.trace.inspect import RESULT_MISMATCH, run_inspect
    from ract.trace.run_trace import prompts_root

    body = json.dumps({"messages": []})
    events = _record_kept(tmp_path, body)
    root = prompts_root()
    moved = root.with_name("prompts_elsewhere")
    os.replace(root, moved)
    _winapi.CreateJunction(str(moved), str(root))
    try:
        out = io.StringIO()
        assert run_inspect(events, model_view="1", out=out, err=io.StringIO()) == 1
        assert RESULT_MISMATCH in out.getvalue()
        assert "unreadable" in out.getvalue()
    finally:
        os.rmdir(root)
        os.replace(moved, root)


def test_a_body_not_kept_for_size_says_so(tmp_path: Path) -> None:
    from ract.trace.inspect import (
        render_model_view,
        view_from_events,
        BodyCheck,
        RESULT_UNAVAILABLE,
    )

    view = view_from_events(
        [
            _event(
                "model.request",
                {
                    "purpose": "edit",
                    "request_digest": "a" * 64,
                    "body_kept": False,
                    "body_reason": "over_cap",
                },
            )
        ]
    )
    view.label = "r"
    text = "\n".join(render_model_view(view, 1, 1, BodyCheck(RESULT_UNAVAILABLE), 80))
    assert "body: not kept (it was over the size cap)" in text


def test_against_workspace_without_model_view_is_refused_in_words(
    tmp_path: Path,
) -> None:
    from ract.trace.inspect import run_inspect
    from ract.trace.writer import JsonlEventWriter

    events = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(events, run_id=bytes.fromhex(RUN_ID))
    writer.emit("run.started", {})
    writer.close()
    err = io.StringIO()
    assert run_inspect(events, against_workspace=True, out=io.StringIO(), err=err) == 2
    assert "give it with --model-view" in err.getvalue()


@pytest.mark.parametrize("char", ["\x85", "\x9b", " ", " ", "​", "⁦"])
def test_c1_line_separators_and_invisible_characters_are_never_printed_raw(
    char: str,
) -> None:
    from ract.trace.inspect import render_timeline, view_from_events

    view = view_from_events([_event("model.request", {"purpose": f"edit{char}x"})])
    view.label = "r"
    text = "\n".join(render_timeline(view, 80))
    assert char not in text
