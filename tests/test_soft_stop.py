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
from ract.executor.steps import _stopped_early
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


class ScriptedStream(CountingStream):
    """One list of pieces for each request, in order (the last one repeats)."""

    def __init__(self, name: str, scripts: list[list[str]]):
        super().__init__(name, scripts[0])
        self.scripts = scripts

    def complete_stream(self, messages, *, model=None, max_tokens=512, temperature=0.3):
        self.pieces = self.scripts[min(self.calls, len(self.scripts) - 1)]
        return super().complete_stream(
            messages, model=model, max_tokens=max_tokens, temperature=temperature
        )


class ExplicitStream:
    """A stream object whose close() and reads are counted, with no generator.

    A generator is closed by the interpreter when nothing refers to it, which
    hides a missing close(). This object is not: only an explicit close() ends it.
    """

    def __init__(self, owner: "ExplicitAdapter") -> None:
        self.owner = owner
        self.index = 0
        self.closed = False

    def __iter__(self) -> "ExplicitStream":
        return self

    def __next__(self) -> Rooted:
        if self.closed:
            self.owner.reads_after_close += 1
            raise StopIteration
        if self.index >= len(self.owner.pieces):
            raise StopIteration
        piece = self.owner.pieces[self.index]
        self.index += 1
        self.owner.reads += 1
        return Rooted(
            value={"choices": [{"delta": {"content": piece}}]},
            assumption="fake stream chunk",
            confidence=1.0,
            provenance=["fake_stream"],
        )

    def close(self) -> None:
        self.closed = True
        self.owner.close_calls += 1


class ExplicitAdapter(CountingStream):
    def __init__(self, name: str, pieces: list[str]):
        super().__init__(name, pieces)
        self.close_calls = 0
        self.reads_after_close = 0

    def complete_stream(self, messages, *, model=None, max_tokens=512, temperature=0.3):
        self.calls += 1
        self.prompts.append(messages)
        return ExplicitStream(self)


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
    # One request, read to the piece that crosses the budget and no further:
    # the third piece is never asked for, and nothing is asked again.
    assert adapter.calls == 1
    assert adapter.reads == 2
    assert "stopped early" in result.error


def test_a_complete_final_chunk_over_the_budget_is_used_as_complete() -> None:
    """The soft stop applies only while the stream is still open.

    The last chunk crosses the budget and carries finish "stop": the reply is
    complete, with no marker and no stopped-early record.
    """
    probe = CountingStream("mock", ["x"])
    step = Step(action="explain", provider_hint="mock", expected_artifact="")
    _run(probe, step, window=400)
    limit = _limit(probe, 400)
    for finish in ("stop", "STOP"):
        adapter = CountingStream("mock", ["a ", "b" * (limit + 10)], finish=finish)
        executor, result, seen, shown = _run(adapter, step, window=400)
        assert result.is_ok(), result.error
        step_result = result.unwrap().step_results[0]
        assert MARKER not in step_result.content
        assert not any(MARKER in piece for piece in shown)
        assert "stopped early" not in _notice_text(seen)
        assert not step_result.is_cut_answer()
        assert "stopped early" not in executor._step_remark
        assert not _stopped_early(step_result.raw_response)
        assert step_result.raw_response["choices"][0]["finish_reason"] == finish


def test_a_complete_final_file_chunk_over_the_budget_is_written(
    tmp_path: Path,
) -> None:
    probe = CountingStream("mock", ["x"])
    step = Step(action="write it", provider_hint="mock", expected_artifact="out.md")
    (tmp_path / "probe").mkdir()
    (tmp_path / "real").mkdir()
    _run(probe, step, window=400, project=tmp_path / "probe")
    limit = _limit(probe, 400)
    body = "y" * (limit + 10)
    adapter = CountingStream("mock", ["# Title\n", body], finish="stop")
    _, result, _, _ = _run(adapter, step, window=400, project=tmp_path / "real")
    assert result.is_ok(), result.error
    written = (tmp_path / "real" / "out.md").read_text(encoding="utf-8")
    assert written == "# Title\n" + body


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


def test_the_stop_calls_close_and_nothing_is_read_after_it() -> None:
    """Fails if close() is not called: the stream object has no generator."""
    probe = CountingStream("mock", ["x"])
    step = Step(action="explain", provider_hint="mock", expected_artifact="")
    _run(probe, step, window=400)
    limit = _limit(probe, 400)
    adapter = ExplicitAdapter("mock", ["q" * (limit + 10), "never", "never"])
    _, result, _, _ = _run(adapter, step, window=400)
    assert result.is_ok(), result.error
    assert adapter.close_calls == 1
    assert adapter.reads == 1
    assert adapter.reads_after_close == 0


def test_a_stopped_answer_inside_an_open_think_block_keeps_its_marker() -> None:
    probe = CountingStream("mock", ["x"])
    step = Step(action="explain", provider_hint="mock", expected_artifact="")
    _run(probe, step, window=400)
    limit = _limit(probe, 400)
    adapter = CountingStream(
        "mock", ["The answer begins. <think>hmm ", "z" * (limit + 10), "never"]
    )
    _, result, _, _ = _run(adapter, step, window=400)
    assert result.is_ok(), result.error
    content = result.unwrap().step_results[0].content
    assert content.startswith("The answer begins.")
    assert content.count(MARKER) == 1
    assert "zzz" not in content


def test_a_stopped_file_reply_is_void_and_is_not_asked_again(tmp_path: Path) -> None:
    """The stream is stopped: nothing is written and no second request is made."""
    probe = CountingStream("mock", ["x"])
    step = Step(action="write it", provider_hint="mock", expected_artifact="out.md")
    (tmp_path / "probe").mkdir()
    (tmp_path / "real").mkdir()
    _run(probe, step, window=400, project=tmp_path / "probe")
    limit = _limit(probe, 400)
    adapter = ScriptedStream(
        "mock", [["# Title\n", "y" * (limit + 10), "never"], ["# Title\n", "body\n"]]
    )
    _, result, _, _ = _run(adapter, step, window=400, project=tmp_path / "real")
    assert not result.is_ok()
    assert adapter.calls == 1
    assert list((tmp_path / "real").iterdir()) == []


def test_a_stopped_file_reply_gives_the_plain_error_and_the_advice(
    tmp_path: Path,
) -> None:
    probe = CountingStream("mock", ["x"])
    step = Step(action="write it", provider_hint="mock", expected_artifact="out.md")
    (tmp_path / "probe").mkdir()
    (tmp_path / "real").mkdir()
    _run(probe, step, window=400, project=tmp_path / "probe")
    limit = _limit(probe, 400)
    adapter = ScriptedStream("mock", [["# Title\n", "y" * (limit + 10), "never"]])
    _, result, _, _ = _run(adapter, step, window=400, project=tmp_path / "real")
    assert not result.is_ok()
    assert "cut off twice" not in result.error
    assert "was cut off" in result.error and "stopped early" in result.error
    assert "nothing was written" in result.error
    assert "ask for a smaller change" in (result.hint or "")
    assert "max_tokens" not in (result.hint or "")
    from ract.session_turn import hint_for

    assert "max_tokens" not in hint_for(result.error)
    assert "ask for a smaller change" in hint_for(result.error)
    assert adapter.calls == 1
    assert list((tmp_path / "real").iterdir()) == []
