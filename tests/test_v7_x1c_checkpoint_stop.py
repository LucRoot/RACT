"""V7-X1c (D-206 (3), stage one): the first Ctrl-C stops the turn at its next checkpoint.

The model call or tool in hand finishes and its result is kept; the turn stops
before the next step, model request or tool call; a step cut there is
``interrupted``, never done. A second Ctrl-C is the hard stop it always was.
"""

from __future__ import annotations

import time

from ract import turn_context
from ract.executor.steps import unfinished_step_outcome


def test_a_stop_request_aborts_nothing_in_flight() -> None:
    signal = turn_context.CancelSignal()
    aborted: list[str] = []
    signal.add_abort(lambda: aborted.append("socket closed"))
    turn_context.bind(signal)
    try:
        signal.request_stop()
        assert aborted == []
        assert not turn_context.cancelled()
        assert turn_context.stop_requested() and turn_context.at_checkpoint()
        signal.set()  # the second Ctrl-C
        assert aborted == ["socket closed"] and turn_context.cancelled()
    finally:
        turn_context.bind(None)


def test_nothing_bound_is_no_stop() -> None:
    turn_context.bind(None)
    assert not turn_context.stop_requested() and not turn_context.at_checkpoint()


def test_a_step_cut_at_a_checkpoint_is_interrupted_never_done() -> None:
    assert (
        unfinished_step_outcome(
            "Interrupted at the next checkpoint, before step 2.",
            cancelled=False,
            stop_requested=True,
        )
        == "interrupted"
    )
    assert (
        unfinished_step_outcome("x", cancelled=True, stop_requested=True) == "skipped"
    )
    assert unfinished_step_outcome("x", cancelled=False) == "failed"


def test_the_checklist_knows_the_word() -> None:
    from ract.plan_state import STATES, VERDICTS

    assert "interrupted" in STATES and VERDICTS["interrupted"] == "interrupted"


def test_one_press_keeps_the_reply_in_hand_and_starts_no_further_step() -> None:
    """Through the executor: Ctrl-C arrives while step 1's model call is in hand."""
    from tests.test_executor import FakeAdapter, FakeRouter, _make_plan

    from ract.executor import Executor
    from ract.manager import Step

    signal = turn_context.CancelSignal()
    events: list[tuple[str, dict]] = []

    class PressedDuringCall(FakeAdapter):
        calls = 0

        def complete(self, messages, **kwargs):  # noqa: ANN001, ANN003, ANN201
            PressedDuringCall.calls += 1
            signal.request_stop()  # the first Ctrl-C, mid-call
            return super().complete(messages, **kwargs)

    adapter = PressedDuringCall("mock", response_content="first answer")
    steps = [
        Step(action=f"step {n}", provider_hint="mock", expected_artifact="")
        for n in (1, 2, 3)
    ]
    turn_context.bind(signal, lambda kind, data: events.append((kind, data)))
    try:
        result = Executor(FakeRouter(adapter)).execute(
            intent="three steps", plan=_make_plan(steps)
        )
    finally:
        turn_context.bind(None)

    assert PressedDuringCall.calls == 1  # no request after the press
    assert not result.is_ok()
    assert "Interrupted at the next checkpoint" in (result.error or "")
    finished = [d for k, d in events if k == "step.finished"]
    outcomes = [d.get("outcome") for d in finished]
    assert "done" in outcomes[:1], outcomes  # the call in hand finished and was kept
    assert "interrupted" in outcomes, outcomes
    started = [d for k, d in events if k == "step.started"]
    assert len(started) <= 2, started  # step 3 never started
    assert not signal.is_set()  # nothing was hard-stopped


def test_ract_p_one_press_says_so_and_ends_on_its_own(
    tmp_path, fake_model_server
) -> None:  # noqa: ANN001
    """`ract -p`: the first Ctrl-C is acknowledged, the call in hand finishes, the run ends."""
    import os

    from tests.fixtures.fake_model_server import Scenario
    from tests.test_session_turn import _plan, _repo
    from tests.ux import run_baseline as rb
    from tests.ux.terminal_driver import spawn

    slow = Scenario.from_dict(
        {
            "turns": [
                {
                    "reply": {
                        "kind": "text",
                        "content": _plan(""),
                        "first_byte_delay": 3,
                    },
                    "repeat": True,
                }
            ]
        }
    )
    server = fake_model_server(slow)
    ws = _repo(tmp_path, server.base_url)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    session = spawn(
        [str(rb.RACT), "-p", "explain this project"],
        cwd=str(ws),
        env=env,
        cols=100,
        rows=30,
    )
    try:
        deadline = time.monotonic() + 30
        while not server.chat_requests and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.chat_requests, "the model never got the question"
        session.ctrl_c()
        assert session.expect("interrupted at the next checkpoint", 5)
        deadline = time.monotonic() + 30
        while session.alive() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not session.alive(), "one press must not need a second to end the run"
    finally:
        recording = session.close()
    assert "Traceback" not in recording.plain
    assert len(server.chat_requests) == 1, "a request was made after the press"


def test_the_step_loop_stops_at_its_checkpoints_and_the_turn_exits_5(tmp_path) -> None:
    """Reader P1: the step loop's stop said "Interrupted; ..." and the turn exited 1."""
    import json

    from ract.rooted import Rooted
    from ract.session_turn import exit_code_for
    from ract.tools.loop import LoopBudgets, answer_with_tools

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "calc.py").write_bytes(b"def add(a, b):\n    return a - b\n")
    signal = turn_context.CancelSignal()
    requests: list[int] = []
    events: list[tuple[str, dict]] = []

    def model(messages):  # noqa: ANN001, ANN202
        requests.append(1)
        signal.request_stop()  # the first Ctrl-C while this request is in hand
        calls = [{"tool": "read_file", "arguments": {"path": "src/calc.py"}}] * 2
        return Rooted(
            value={"choices": [{"message": {"content": json.dumps(calls[0])}}]},
            assumption="scripted",
            confidence=1.0,
        )

    turn_context.bind(signal, lambda kind, data: events.append((kind, data)))
    try:
        result = answer_with_tools(model, "q", tmp_path, budgets=LoopBudgets())
    finally:
        turn_context.bind(None)
    assert len(requests) == 1  # no request after the press
    assert [k for k, _ in events if k == "tool.call.started"] == []  # no tool after it
    assert "Interrupted at the next checkpoint" in (result.error or "")
    wrapped = f"Step 2: {result.error} Nothing was applied to your files."
    assert exit_code_for(wrapped) == 5


def test_a_real_failure_after_the_press_stays_a_failure() -> None:
    """Reader P3: a stop request no longer relabels an HTTP 500 as interrupted."""
    assert (
        unfinished_step_outcome(
            "Provider call failed: HTTP 500", cancelled=False, stop_requested=True
        )
        == "failed"
    )
    assert (
        unfinished_step_outcome(
            "Interrupted at the next checkpoint, before step 2.",
            cancelled=False,
            stop_requested=True,
        )
        == "interrupted"
    )


def test_ract_p_one_press_before_a_step_exits_5_with_outcome_interrupted(
    tmp_path, fake_model_server, monkeypatch
) -> None:  # noqa: ANN001
    """Reader P2: the turn finished "failed", and headless ignored the turn's own result."""
    import _thread
    import io
    import json
    import threading

    from ract.headless import run_headless
    from tests.fixtures.fake_model_server import Scenario
    from tests.test_session_turn import _plan, _repo

    server = fake_model_server(
        Scenario.from_dict(
            {
                "turns": [
                    {
                        "reply": {
                            "kind": "text",
                            "content": _plan("src/calc.py"),
                            "first_byte_delay": 2,
                        },
                        "repeat": True,
                    }
                ]
            }
        )
    )
    ws = _repo(tmp_path, server.base_url)
    monkeypatch.chdir(ws)

    def press() -> None:
        deadline = time.monotonic() + 60
        while not server.chat_requests and time.monotonic() < deadline:
            time.sleep(0.01)
        _thread.interrupt_main()

    threading.Thread(target=press, daemon=True).start()
    out, err = io.StringIO(), io.StringIO()
    code = run_headless(
        ["-p", "--accept-edits", "fix add", "--output-format", "json"],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    obj = json.loads(out.getvalue())
    assert (code, obj["exit_code"], obj["outcome"]) == (5, 5, "interrupted"), obj
    assert len(server.chat_requests) == 1
    assert "interrupted at the next checkpoint" in err.getvalue()


def _pressing_adapter(
    signal, content: str, finish: str | None = None, *, fails: bool = False
):
    from tests.test_executor import FakeAdapter

    from ract.rooted import Rooted

    class Pressing(FakeAdapter):
        calls = 0

        def complete(self, messages, **kwargs):  # noqa: ANN001, ANN003, ANN201
            Pressing.calls += 1
            signal.request_stop()  # the first Ctrl-C while this request is in hand
            if fails:
                return Rooted(
                    value=None,
                    assumption="the provider answers",
                    confidence=0.0,
                    provenance=["test"],
                    error="Provider call failed: HTTP 500",
                    hint="provider",
                )
            choice = {"message": {"content": content}}
            if finish:
                choice["finish_reason"] = finish
            return Rooted(
                value={"choices": [choice]},
                assumption="scripted",
                confidence=1.0,
                provenance=["test"],
            )

    return Pressing("mock")


def test_a_cut_off_reply_after_the_press_is_not_written(tmp_path) -> None:
    """Reader (X1c round 2) P1: the B-095 retry was skipped and the cut reply was written."""
    from tests.test_executor import FakeRouter, _make_plan

    from ract.executor import Executor
    from ract.manager import Step

    signal = turn_context.CancelSignal()
    adapter = _pressing_adapter(signal, "line one\nline tw", finish="length")
    step = Step(
        action="write notes", provider_hint="mock", expected_artifact="notes.txt"
    )
    events: list[tuple[str, dict]] = []
    turn_context.bind(signal, lambda kind, data: events.append((kind, data)))
    try:
        result = Executor(FakeRouter(adapter), project_dir=tmp_path).execute(
            intent="notes", plan=_make_plan([step])
        )
    finally:
        turn_context.bind(None)
    assert not (tmp_path / "notes.txt").exists()
    assert "Interrupted at the next checkpoint" in (result.error or "")
    outcomes = [d.get("outcome") for k, d in events if k == "step.finished"]
    assert outcomes == ["interrupted"], outcomes


def test_a_provider_failure_after_the_press_tries_no_other_and_is_interrupted(
    tmp_path,
) -> None:
    """Reader (X1c round 2) P2: the provider loop's checkpoint said "All providers failed"."""
    from tests.test_executor import FakeRouter, _make_plan

    from ract.executor import Executor
    from ract.manager import Step
    from ract.session_turn import exit_code_for

    signal = turn_context.CancelSignal()
    adapter = _pressing_adapter(signal, "", fails=True)
    step = Step(
        action="write notes", provider_hint="mock", expected_artifact="notes.txt"
    )
    turn_context.bind(signal)
    try:
        result = Executor(FakeRouter(adapter), project_dir=tmp_path).execute(
            intent="notes", plan=_make_plan([step])
        )
    finally:
        turn_context.bind(None)
    assert "Interrupted at the next checkpoint" in (result.error or "")
    assert exit_code_for(result.error or "") == 5


def test_only_the_checkpoint_words_make_a_step_interrupted() -> None:
    """Reader (X1c round 2) P3: "connection interrupted" is a failure, not the stop."""
    assert (
        unfinished_step_outcome(
            "Provider call failed: connection interrupted",
            cancelled=False,
            stop_requested=True,
        )
        != "interrupted"
    )
