"""The soft stop for a reply that runs far past the model's window.

The harness sends no output cap, so a streamed reply is read against a budget
derived from the context window. Past it the stream is closed, what arrived
is kept and marked incomplete, and nothing acts on it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ract import turn_context
from ract.executor import Executor
from ract.manager import Plan, Step
from ract.mcp_adapter import McpToolRegistry
from ract.rooted import Rooted
from tests.test_executor import FakeAdapter, FakeMcpAdapter, FakeRouter

MARKER = "[stopped early"


class CountingStream(FakeAdapter):
    """A streaming adapter whose reads and close can be counted."""

    def __init__(self, name: str, pieces: list[str], finish: str | None = "stop"):
        super().__init__(name)
        self.pieces = pieces
        self.finish = finish
        self.reads = 0
        self.closed = False
        self.calls = 0
        self.prompts: list[list[dict[str, str]]] = []

    def capabilities(self) -> set[str]:
        return {"chat", "streaming"}

    def complete_stream(self, messages, *, model=None, max_tokens=512, temperature=0.3):
        self.calls += 1
        self.prompts.append(messages)
        try:
            for index, piece in enumerate(self.pieces):
                self.reads += 1
                choice: dict[str, Any] = {"delta": {"content": piece}}
                if self.finish and index == len(self.pieces) - 1:
                    choice["finish_reason"] = self.finish
                yield Rooted(
                    value={"choices": [choice]},
                    assumption="fake stream chunk",
                    confidence=1.0,
                    provenance=["fake_stream"],
                )
        finally:
            self.closed = True


def _plan(step: Step) -> Plan:
    return Plan(assumption="a", confidence=0.9, steps=[step])


def _run(
    adapter: CountingStream,
    step: Step,
    *,
    window: int | None,
    project: Path | None = None,
    registry: McpToolRegistry | None = None,
):
    executor = Executor(FakeRouter(adapter), project_dir=project, mcp_registry=registry)
    executor.context_window = window
    seen: list[tuple[str, dict[str, Any]]] = []
    shown: list[str] = []
    turn_context.bind(None, lambda kind, data: seen.append((kind, data)))
    try:
        result = executor.execute(
            intent="test",
            plan=_plan(step),
            stream=True,
            stream_callback=shown.append,
        )
    finally:
        turn_context.bind(None, None)
    return executor, result, seen, shown


def _limit(adapter: CountingStream, window: int) -> int:
    executor = Executor(FakeRouter(adapter))
    executor.context_window = window
    limit = executor._soft_stop_chars(adapter, adapter.prompts[0])
    assert limit is not None and limit > 0
    return limit


def _notice_text(seen: list[tuple[str, dict[str, Any]]]) -> str:
    return " | ".join(str(d.get("text")) for k, d in seen if k == "notice")


def test_a_stream_under_the_budget_is_unchanged(tmp_path: Path) -> None:
    adapter = CountingStream("mock", ["alpha ", "beta ", "gamma"])
    step = Step(action="explain", provider_hint="mock", expected_artifact="")
    _, result, seen, shown = _run(adapter, step, window=100000)
    assert result.is_ok(), result.error
    report = result.unwrap()
    assert report.step_results[0].content == "alpha beta gamma"
    assert shown == ["alpha ", "beta ", "gamma"]
    assert adapter.reads == 3
    assert "stopped early" not in _notice_text(seen)


def test_no_window_known_means_no_soft_stop() -> None:
    adapter = CountingStream("mock", ["x" * 5000] * 40)
    step = Step(action="explain", provider_hint="mock", expected_artifact="")
    _, result, seen, _ = _run(adapter, step, window=None)
    assert result.is_ok(), result.error
    assert adapter.reads == 40
    assert len(result.unwrap().step_results[0].content) == 200000
    assert "stopped early" not in _notice_text(seen)


def test_the_stop_closes_the_stream_and_reads_no_further() -> None:
    probe = CountingStream("mock", ["x"])
    step = Step(action="explain", provider_hint="mock", expected_artifact="")
    _run(probe, step, window=400)
    limit = _limit(probe, 400)
    piece = max(limit // 4, 1)
    pieces = ["y" * piece] * (limit // piece + 50)
    adapter = CountingStream("mock", pieces)
    _, result, _, shown = _run(adapter, step, window=400)
    assert result.is_ok(), result.error
    assert adapter.closed is True
    crossing = limit // piece + 1
    assert adapter.reads == crossing
    assert adapter.reads < len(pieces)
    assert sum(len(s) for s in shown if not s.startswith("\n")) <= limit + piece


CUTS = {
    "mid_token": "def compute_tot",
    "mid_json": '{"name": "demo", "items": [1, 2, {"k": ',
    "mid_tool_call": '<tool_call>{"name": "write_file", "arguments": {"path": "a',
}


@pytest.mark.parametrize("cut", sorted(CUTS))
@pytest.mark.parametrize("name", ["out.json", "out.py", "out.md"])
def test_a_stopped_file_reply_is_never_written(
    cut: str, name: str, tmp_path: Path
) -> None:
    text = CUTS[cut]
    probe = CountingStream("mock", ["x"])
    step = Step(action="write it", provider_hint="mock", expected_artifact=name)
    (tmp_path / "probe").mkdir()
    (tmp_path / "real").mkdir()
    _run(probe, step, window=400, project=tmp_path / "probe")
    limit = _limit(probe, 400)
    adapter = CountingStream("mock", [text, "z" * (limit + 10), "never read"])
    _, result, seen, _ = _run(adapter, step, window=400, project=tmp_path / "real")
    assert not result.is_ok()
    assert "cut off" in result.error
    assert not (tmp_path / "real" / name).exists()
    assert list(tmp_path.joinpath("real").iterdir()) == []
    assert adapter.closed is True
    # Each request (the first and the one retry) is read to the piece that
    # crosses the budget and no further: the third piece is never asked for.
    assert adapter.calls == 2
    assert adapter.reads == 2 * adapter.calls
    assert "stopped early" in _notice_text(seen)


@pytest.mark.parametrize("cut", sorted(CUTS))
def test_a_stopped_answer_is_shown_marked_and_never_acted_on(
    cut: str, tmp_path: Path
) -> None:
    text = CUTS[cut]
    probe = CountingStream("mock", ["x"])
    step = Step(action="explain", provider_hint="mock", expected_artifact="")
    _run(probe, step, window=400)
    limit = _limit(probe, 400)
    registry = McpToolRegistry()
    fake = FakeMcpAdapter()
    calls: list[str] = []
    original = fake.call_tool

    def counting(name, arguments):
        calls.append(name)
        return original(name, arguments)

    fake.call_tool = counting  # type: ignore[method-assign]
    registry.register("fs", fake)
    adapter = CountingStream("mock", [text, "z" * (limit + 10), "never read"])
    _, result, seen, shown = _run(
        adapter, step, window=400, project=tmp_path, registry=registry
    )
    assert result.is_ok(), result.error
    report = result.unwrap()
    content = report.step_results[0].content
    assert text in content
    assert MARKER in content
    assert content.count(MARKER) == 1
    assert any(MARKER in piece for piece in shown)
    assert "stopped early" in _notice_text(seen)
    assert calls == []
    assert list(tmp_path.iterdir()) == []
    assert adapter.closed is True


def test_a_stopped_answer_says_so_in_the_step_remark(tmp_path: Path) -> None:
    probe = CountingStream("mock", ["x"])
    step = Step(action="explain", provider_hint="mock", expected_artifact="")
    _run(probe, step, window=400)
    limit = _limit(probe, 400)
    adapter = CountingStream("mock", ["a" * (limit + 10), "more"])
    executor, result, _, _ = _run(adapter, step, window=400)
    assert result.is_ok(), result.error
    assert "stopped early" in executor._step_remark
    assert "stopped early" in " ".join(result.unwrap().assumptions)
