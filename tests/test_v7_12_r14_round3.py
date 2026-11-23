"""Round three of the trace inspect and agent-loop seams (V7-12, V7-R14, V7-R21).

A model's half of a surrogate pair in a repaired key must not end the run; the
workspace comparison is bounded; the JSON never says the chain verified when
it was not checked; the broken-chain screen names the right cause; a failed
write is not an edit; a body name that would leave the store is refused even
when the target exists; a run with steps but no model events is viewable.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from ract import turn_context
from ract.rooted import Rooted
from ract.tools.loop import LoopBudgets, StepWork, work_with_tools

RUN_ID = "ce" * 16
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

    def __call__(self, messages: list[dict[str, Any]]) -> Rooted[dict[str, Any]]:
        content = self.replies.pop(0) if self.replies else json.dumps({"final": "done"})
        return Rooted(
            value={
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}]
            },
            assumption="scripted",
            confidence=1.0,
        )


def test_a_lone_surrogate_in_a_repaired_key_does_not_end_the_run(ws: Path) -> None:
    from ract.trace.run_trace import run_trace, trace_path
    from ract.trace.writer import read_trace_document

    # The reply is JSON text; the escaped half surrogate arrives in the key.
    reply = (
        '{"tool": "read_file", "arguments": {"path'
        + chr(92)
        + 'ud800": "src/calc.py"}}'
    )
    turn_context.bind(None, lambda kind, data: None)
    try:
        with run_trace(ws.parent, RUN_ID):
            result = work_with_tools(
                Model(reply, json.dumps({"final": "read it"})),
                "read",
                ws,
                budgets=LoopBudgets(),
                work=StepWork(),
            )
    finally:
        turn_context.bind(None)
    assert result.is_ok() or "could not be recorded" not in (result.error or "")
    events = read_trace_document(trace_path(ws.parent, RUN_ID)).events
    for event in events:
        for repair in (
            event.payload.get("repairs", []) if isinstance(event.payload, dict) else []
        ):
            repair.encode("utf-8")


def test_against_workspace_reads_each_file_once_and_at_most_the_cap(
    tmp_path: Path,
) -> None:
    from ract.trace.inspect import MAX_WORKSPACE_ITEMS, changed_sources
    from ract.trace.writer import JsonlEventWriter

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "f").write_text("now", encoding="utf-8")
    for n in range(MAX_WORKSPACE_ITEMS + 50):
        (workspace / f"g{n}").write_text("now", encoding="utf-8")
    old = hashlib.sha256(b"then").hexdigest()
    spellings = ["f", "./f", "./././f"] + [
        f"g{n}" for n in range(MAX_WORKSPACE_ITEMS + 50)
    ]
    events = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(events, run_id=bytes.fromhex(RUN_ID))
    writer.emit(
        "context.assembled",
        {"items": [{"pointer": p, "sha256": old} for p in spellings]},
    )
    writer.close()
    changed = changed_sources(events, workspace)
    assert changed.count("f") + changed.count("./f") + changed.count("./././f") == 1
    assert "more workspace items were not compared" in changed[-1]
    assert len(changed) == MAX_WORKSPACE_ITEMS + 1


def _sample(tmp_path: Path, *, tamper: bool) -> Path:
    from ract.trace.writer import JsonlEventWriter

    events = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(events, run_id=bytes.fromhex(RUN_ID))
    writer.emit("step.started", {})
    writer.emit(
        "model.request",
        {"purpose": "edit", "request_digest": "a" * 64, "body_kept": False},
    )
    writer.emit("step.committed", {})
    writer.close()
    if tamper:
        lines = events.read_text(encoding="utf-8").splitlines(keepends=True)
        lines[0] = (
            lines[0]
            .replace('"step.started"', '"step.started"', 1)
            .replace("{}", '{"x":1}', 1)
        )
        events.write_text("".join(lines), encoding="utf-8")
    return events


def test_json_says_not_checked_when_the_chain_was_not_checked(tmp_path: Path) -> None:
    from ract.trace.inspect import run_inspect

    out = io.StringIO()
    assert (
        run_inspect(
            _sample(tmp_path, tamper=False), model_view="1", json_output=True, out=out
        )
        == 0
    )
    view = json.loads(out.getvalue())["model_view"]
    assert view["result"] == "MODEL_VIEW_UNAVAILABLE"
    assert view["chain"] == "not_checked"


def test_the_broken_chain_screen_names_the_chain_and_exit_2(tmp_path: Path) -> None:
    from ract.trace.inspect import (
        BodyCheck,
        RESULT_MISMATCH,
        render_model_view,
        view_from_events,
    )
    from types import SimpleNamespace

    view = view_from_events(
        [
            SimpleNamespace(
                kind="model.request",
                payload={"purpose": "edit", "body_kept": True},
                run_id=bytes(16),
                step_id=None,
            )
        ]
    )
    view.label = "r"
    text = " ".join(
        render_model_view(
            view, 1, 1, BodyCheck(RESULT_MISMATCH, 10, "", "TAMPERED"), 80
        )
    )
    assert "chain: not verified (TAMPERED)" in text
    assert "exits 2" in text
    assert "changed or damaged" not in text


def test_a_failed_write_is_not_counted_as_an_edit(ws: Path) -> None:
    """Writes the gate refuses (a stale digest) never reach the edit limit."""
    stale = "0" * 64
    replies = [
        json.dumps(
            {
                "tool": "write_file",
                "arguments": {
                    "path": "src/calc.py",
                    "content": f"x = {n}\n",
                    "expected_digest": stale,
                },
            }
        )
        for n in range(12)
    ]
    events: list[tuple[str, dict]] = []
    turn_context.bind(None, lambda kind, data: events.append((kind, data)))
    try:
        result = work_with_tools(
            Model(*replies), "edit", ws, budgets=LoopBudgets(), work=StepWork()
        )
    finally:
        turn_context.bind(None)
    assert "edited more than" not in (result.error or "")
    assert (ws / "src" / "calc.py").read_bytes() == CALC


def test_a_body_name_that_would_leave_the_store_is_refused_even_when_the_target_exists(
    tmp_path: Path,
) -> None:
    from ract.trace.model_record import load_body
    from ract.trace.run_trace import prompts_root

    store = prompts_root()
    store.mkdir(parents=True, exist_ok=True)
    (store.parent / "x.json").write_text('{"schema": "x"}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_body(RUN_ID, "../x.json")
    with pytest.raises(ValueError):
        load_body(RUN_ID, "..\\..\\x.json")


def test_a_run_with_steps_but_no_model_events_is_viewable(tmp_path: Path) -> None:
    from ract.trace.inspect import run_inspect
    from ract.trace.writer import JsonlEventWriter

    events = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(events, run_id=bytes.fromhex(RUN_ID))
    writer.emit("step.started", {})
    writer.emit("step.committed", {})
    writer.close()
    out = io.StringIO()
    assert run_inspect(events, model_view="1", out=out, err=io.StringIO()) == 0
    assert "no request was recorded for this step" in out.getvalue()
