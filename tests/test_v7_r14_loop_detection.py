"""V7-R14: loop detection over tool calls.

A call that repeats with an unchanged observation, an A-B-A-B alternation with
unchanged observations, an output that does not change across many calls, or a
file edited more times than the limit stops the run and asks the human. Each
test feeds the detector directly; the detector does no I/O and never approves
anything. Specification: docs/ux/v07 and the release spec item V7-R14.
"""

from __future__ import annotations

from ract.executor.loop_detection import (
    Call,
    LoopDetector,
    Observation,
    digest_of,
)


def _call(tool: str, **args: object) -> Call:
    return Call(tool_id=tool, args_digest=digest_of(args))


def _seen(text: str) -> Observation:
    return Observation(result_digest=digest_of(text))


def test_identical_call_and_result_three_times_stops_and_asks() -> None:
    detector = LoopDetector()
    same = _call("fs.read", path="a.txt")
    result = _seen("hello")
    verdicts = [detector.observe(same, result) for _ in range(3)]
    assert [v.stop for v in verdicts] == [False, False, True]
    assert verdicts[-1].reason == "identical_repeat"
    assert "ask" in verdicts[-1].ask_text.lower()


def test_polling_with_changing_output_is_not_a_loop() -> None:
    detector = LoopDetector()
    poll = _call("job.status", job="build-7")
    verdicts = [detector.observe(poll, _seen(f"running {n}")) for n in range(40)]
    assert not any(v.stop for v in verdicts)


def test_a_b_a_b_with_unchanged_results_stops() -> None:
    detector = LoopDetector()
    a = _call("fs.read", path="a.txt")
    b = _call("fs.read", path="b.txt")
    ra, rb = _seen("alpha"), _seen("beta")
    verdicts = [detector.observe(c, r) for c, r in [(a, ra), (b, rb), (a, ra), (b, rb)]]
    assert verdicts[-1].stop and verdicts[-1].reason == "alternation"


def test_a_b_a_b_whose_results_change_is_not_a_loop() -> None:
    detector = LoopDetector()
    a = _call("fs.read", path="a.txt")
    b = _call("fs.read", path="b.txt")
    steps = [(a, _seen("v1")), (b, _seen("x1")), (a, _seen("v2")), (b, _seen("x2"))]
    verdicts = [detector.observe(c, r) for c, r in steps]
    assert not any(v.stop for v in verdicts)


def test_the_same_result_from_many_calls_is_stagnation() -> None:
    detector = LoopDetector(stagnation_limit=5)
    same = _seen("ok")
    verdicts = [detector.observe(_call("fs.list", n=n), same) for n in range(5)]
    assert verdicts[-1].stop and verdicts[-1].reason == "stagnation"


def test_editing_one_file_past_the_limit_stops() -> None:
    detector = LoopDetector(edit_limit=3)
    verdicts = []
    for n in range(4):
        verdicts.append(
            detector.observe(
                _call("fs.write", path="a.txt", n=n),
                _seen(f"wrote {n}"),
                edit_path="a.txt",
            )
        )
    assert [v.stop for v in verdicts] == [False, False, False, True]
    assert verdicts[-1].reason == "file_edits"


def test_the_detector_has_no_side_effects_and_the_verdict_is_plain() -> None:
    detector = LoopDetector()
    verdict = detector.observe(_call("fs.read", path="a.txt"), _seen("x"))
    assert verdict.stop is False
    assert verdict.reason is None
    assert verdict.ask_text == ""
