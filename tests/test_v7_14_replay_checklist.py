"""V7-14: the replay checklist on ``ract trace verify`` and ``ract trace replay``.

Six lines in the spec's order, each ``pass``, ``fail`` or ``unavailable``. A
``fail`` exits 1 and says what failed in one sentence; ``unavailable`` is shown
with its reason and never exits 1 and never reads as ``pass``. ``--json`` gives
the same six lines as an object. Specification: docs/ux/v07/SCREEN_SPEC_EVAL_COMPARE.md,
section "The replay checklist (V7-14)".

Each test runs the CLI in a temporary repository with the state folder pointed at
a temporary folder, so no test reads or writes a real user state folder.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from ract.trace.checklist import CheckLine, run_checklist
from ract.trace.verify import cold_verify
from tests.trace_sample_runs import RUN_ID, build_sample_run, kept_body_files

REPO = Path(__file__).resolve().parents[1]

CHECKS = [
    "hash chain",
    "Rootknot receipts",
    "request digests",
    "retrieval attestations",
    "gate decision before every tool execution",
    "termination cause",
]
LINE = re.compile(r"^  (pass|fail|unavailable) +([^:\n]+?)(?::.*)?$")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    state.mkdir()
    for key in (
        "LOCALAPPDATA",
        "APPDATA",
        "HOME",
        "USERPROFILE",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.setenv(key, str(state))
    root = tmp_path / "repo"
    root.mkdir()
    (root / "ract.yaml").write_text("name: sample\n", encoding="utf-8")
    return root


def _cli(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", "trace", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _lines(stdout: str) -> list[tuple[str, str]]:
    """The checklist lines of one output, as (word, check name), in printed order."""
    found: list[tuple[str, str]] = []
    for line in stdout.splitlines():
        match = LINE.match(line)
        if match:
            found.append((match.group(1), match.group(2)))
    return found


def _words(stdout: str) -> dict[str, str]:
    """The result word of each checklist line, keyed by the check name."""
    return {name: word for word, name in _lines(stdout)}


def test_the_six_lines_are_printed_in_the_specs_order(repo: Path) -> None:
    build_sample_run(repo, "full")
    result = _cli(repo, "verify", RUN_ID)
    assert [name for _, name in _lines(result.stdout)] == CHECKS, result.stdout


def test_a_clean_sample_run_passes_or_is_unavailable(repo: Path) -> None:
    build_sample_run(repo, "full")
    result = _cli(repo, "verify", RUN_ID)
    lines = _lines(result.stdout)
    assert [name for _, name in lines] == CHECKS, result.stdout
    assert all(word in ("pass", "unavailable") for word, _ in lines), result.stdout
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_tampered_kept_body_fails_request_digests_and_exits_1(repo: Path) -> None:
    build_sample_run(repo, "full")
    bodies = kept_body_files()
    assert len(bodies) == 1, "the sample run keeps one request body"
    record = json.loads(bodies[0].read_text(encoding="utf-8"))
    record["body"] = record["body"] + " "
    bodies[0].write_text(json.dumps(record), encoding="utf-8")

    result = _cli(repo, "verify", RUN_ID)
    lines = _words(result.stdout)
    assert lines.get("request digests") == "fail", result.stdout
    assert lines.get("hash chain") == "pass", result.stdout
    assert result.returncode == 1, result.stdout + result.stderr


def test_a_run_with_no_retrieval_says_unavailable_with_its_reason(repo: Path) -> None:
    build_sample_run(repo, "no_retrieval")
    result = _cli(repo, "verify", RUN_ID)
    retrieval = [
        line for line in result.stdout.splitlines() if "retrieval attestations" in line
    ]
    assert len(retrieval) == 1, result.stdout
    assert retrieval[0].lstrip().startswith("unavailable"), retrieval[0]
    assert "no retrieval" in retrieval[0], retrieval[0]


def test_unavailable_never_exits_1_and_is_never_printed_as_pass(repo: Path) -> None:
    build_sample_run(repo, "no_retrieval")
    result = _cli(repo, "verify", RUN_ID)
    words = _words(result.stdout)
    unavailable = [name for name, word in words.items() if word == "unavailable"]
    assert unavailable, "the run must have at least one unavailable line"
    assert result.returncode == 0, result.stdout + result.stderr
    for line in result.stdout.splitlines():
        if "unavailable" in line:
            assert " pass" not in line, line


def test_json_gives_the_same_six_lines(repo: Path) -> None:
    build_sample_run(repo, "no_retrieval")
    text = _lines(_cli(repo, "verify", RUN_ID).stdout)
    for verb in ("verify", "replay"):
        result = _cli(repo, verb, RUN_ID, "--json")
        document = json.loads(result.stdout)
        rows = document["checklist"]
        assert [row["check"] for row in rows] == CHECKS, verb
        assert [(row["result"], row["check"]) for row in rows] == [
            (word, name) for word, name in text
        ], verb


def test_an_old_log_without_model_events_still_verifies(repo: Path) -> None:
    build_sample_run(repo, "old")
    result = _cli(repo, "verify", RUN_ID)
    words = _words(result.stdout)
    assert words.get("hash chain") == "pass", result.stdout
    assert "fail" not in words.values(), result.stdout
    assert result.returncode == 0, result.stdout + result.stderr


def _termination(repo: Path) -> tuple[str, str, int]:
    result = _cli(repo, "verify", RUN_ID)
    for line in result.stdout.splitlines():
        if line.rstrip().endswith("termination cause") or "termination cause:" in line:
            word = line.split()[0]
            return word, line, result.returncode
    raise AssertionError(result.stdout)


def test_a_legacy_log_has_termination_unavailable_never_pass(repo: Path) -> None:
    build_sample_run(repo, "old")
    word, line, code = _termination(repo)
    assert word == "unavailable", line
    assert "older log or run not finished" in line, line
    assert code == 0


def test_a_v07_log_with_no_end_event_has_termination_unavailable(repo: Path) -> None:
    build_sample_run(repo, "unfinished")
    word, line, code = _termination(repo)
    assert word == "unavailable", line
    assert "no end event" in line, line
    assert code == 0


def test_a_v07_log_whose_end_event_gives_no_cause_fails(repo: Path) -> None:
    build_sample_run(repo, "no_cause")
    word, line, code = _termination(repo)
    assert word == "fail", line
    assert "gives no cause" in line, line
    assert code == 1


def test_a_v07_log_with_a_cause_passes(repo: Path) -> None:
    build_sample_run(repo, "full")
    word, line, code = _termination(repo)
    assert word == "pass", line
    assert code == 0


# ---------------------------------------------------------------------------
# The checks read directly (no subprocess), one sample run each.
# ---------------------------------------------------------------------------


def _checks(path: Path) -> dict[str, CheckLine]:
    verdict = cold_verify(path)
    lines = run_checklist(path, verdict.status, verdict.reason, verdict.tamper_details)
    return {line.check: line for line in lines}


@pytest.mark.parametrize("key", ["termination_cause", "cause", "reason"])
def test_each_cause_key_the_inspector_reads_is_accepted(repo: Path, key: str) -> None:
    path = build_sample_run(repo, "full", end={key: "budget spent"})
    line = _checks(path)["termination cause"]
    assert (line.result, line.detail) == ("pass", "budget spent")


def test_the_first_cause_key_wins_in_the_inspectors_order(repo: Path) -> None:
    end = {"reason": "c", "cause": "b", "termination_cause": "a"}
    path = build_sample_run(repo, "full", end=end)
    assert _checks(path)["termination cause"].detail == "a"


def test_an_empty_cause_under_every_key_fails(repo: Path) -> None:
    end = {"termination_cause": "", "cause": None, "reason": 3}
    path = build_sample_run(repo, "full", end=end)
    assert _checks(path)["termination cause"].result == "fail"


def test_rootknot_says_it_counts_what_is_recorded(repo: Path) -> None:
    line = _checks(build_sample_run(repo, "full"))["Rootknot receipts"]
    assert line.result == "pass"
    assert line.detail == (
        "1 recorded as verified (the receipt is not re-checked here)"
    )


def test_rootknot_created_only_says_what_is_recorded(repo: Path) -> None:
    created = (
        "rootknot.created",
        {"workspace_path": "a.txt", "artifact_digest": "b" * 64},
    )
    path = build_sample_run(repo, "no_retrieval", extra=[created, created])
    line = _checks(path)["Rootknot receipts"]
    assert line.result == "unavailable"
    assert line.detail == ("2 receipts are recorded as created and none as verified")
    assert "no rootknot receipt" not in line.detail


def _requested(call_id: str) -> tuple[str, dict]:
    return ("retrieval.requested", {"call_id": call_id, "budget": 100})


def _satisfied(call_id: str) -> tuple[str, dict]:
    return ("retrieval.satisfied", {"call_id": call_id, "total_tokens": 10})


def _refused(call_id: str) -> tuple[str, dict]:
    return ("retrieval.refused", {"call_id": call_id, "reason": "exhausted"})


def _retrieval(repo: Path, events: list[tuple[str, dict]]) -> CheckLine:
    path = build_sample_run(repo, "no_retrieval", extra=events)
    return _checks(path)["retrieval attestations"]


def test_each_request_paired_with_its_attestation_passes(repo: Path) -> None:
    events = [_requested("c1"), _requested("c2"), _satisfied("c2"), _satisfied("c1")]
    line = _retrieval(repo, events)
    assert (line.result, line.detail) == ("pass", "2 paired: 2 satisfied, 0 refused")


def test_a_refused_request_is_a_recorded_outcome_and_passes(repo: Path) -> None:
    # A refusal is RACT failing closed correctly, not a failed check.
    events = [_requested("c1"), _refused("c1"), _requested("c2"), _satisfied("c2")]
    line = _retrieval(repo, events)
    assert (line.result, line.detail) == ("pass", "2 paired: 1 satisfied, 1 refused")


def test_a_cascade_between_a_request_and_its_outcome_passes(repo: Path) -> None:
    cascaded = ("retrieval.cascaded", {"call_id": "c1", "from_level": 1})
    line = _retrieval(repo, [_requested("c1"), cascaded, _satisfied("c1")])
    assert line.result == "pass", line


def test_a_request_whose_call_id_has_no_outcome_fails(repo: Path) -> None:
    # Another call's outcome does not stand in for this one.
    line = _retrieval(repo, [_requested("c1"), _requested("c2"), _satisfied("c1")])
    assert line.result == "fail"
    assert "'c2'" in line.detail and "no outcome" in line.detail


def test_a_lone_refused_retrieval_fails(repo: Path) -> None:
    line = _retrieval(repo, [_refused("c3")])
    assert line.result == "fail"
    assert "'c3'" in line.detail and "no request before it" in line.detail


def test_a_lone_satisfied_retrieval_with_no_call_id_fails(repo: Path) -> None:
    line = _retrieval(repo, [("retrieval.satisfied", {})])
    assert line.result == "fail"
    assert "no call id" in line.detail


def test_an_outcome_before_its_request_fails(repo: Path) -> None:
    line = _retrieval(repo, [_satisfied("x"), _requested("x")])
    assert line.result == "fail"
    assert "no request before it" in line.detail


def test_a_duplicate_request_fails(repo: Path) -> None:
    line = _retrieval(repo, [_requested("x"), _requested("x"), _satisfied("x")])
    assert line.result == "fail"
    assert "made twice" in line.detail


def test_a_second_outcome_for_one_request_fails(repo: Path) -> None:
    line = _retrieval(repo, [_requested("x"), _satisfied("x"), _refused("x")])
    assert line.result == "fail"
    assert "second outcome" in line.detail


def test_a_refusal_with_no_call_id_fails(repo: Path) -> None:
    events = [_requested("x"), _satisfied("x"), ("retrieval.refused", {})]
    line = _retrieval(repo, events)
    assert line.result == "fail"
    assert "no call id" in line.detail


def test_only_a_cascade_fails(repo: Path) -> None:
    line = _retrieval(repo, [("retrieval.cascaded", {"call_id": "x"})])
    assert line.result == "fail"
    assert "no request before it" in line.detail


def test_a_request_with_no_call_id_fails(repo: Path) -> None:
    line = _retrieval(repo, [("retrieval.requested", {"budget": 1}), _satisfied("")])
    assert line.result == "fail"
    assert "no call id" in line.detail


def test_an_old_log_with_a_refused_retrieval_verifies_and_exits_0(
    repo: Path,
) -> None:
    build_sample_run(repo, "old", extra=[_requested("q"), _refused("q")])
    result = _cli(repo, "verify", RUN_ID)
    words = _words(result.stdout)
    assert words.get("retrieval attestations") == "pass", result.stdout
    assert result.returncode == 0, result.stdout + result.stderr


def test_more_than_one_end_event_fails_even_when_the_last_has_a_cause(
    repo: Path,
) -> None:
    path = build_sample_run(
        repo, "full", extra=[("run.completed", {})], end={"reason": "done"}
    )
    line = _checks(path)["termination cause"]
    assert line.result == "fail"
    assert "more than one end event" in line.detail


def test_two_end_events_with_causes_still_fail(repo: Path) -> None:
    path = build_sample_run(
        repo, "full", extra=[("run.aborted", {"reason": "x"})], end={"reason": "y"}
    )
    assert _checks(path)["termination cause"].result == "fail"


def _two_runs(repo: Path, ends: list[tuple[str, dict]] | None = None) -> Path:
    """A log with two run.started (a loop's two passes), each with a model
    record, then *ends* (kind, payload); a payload's ``source`` names the
    start it closes by index and is replaced by that start's event id."""
    from ract.trace import sink
    from ract.trace.model_record import record_request, record_response
    from ract.trace.run_trace import run_trace, trace_path
    from ract.trace.writer import EventReader

    with run_trace(repo, RUN_ID, keep_prompts=False) as writer:
        for _ in range(2):
            sink.emit("run.started", {"intent_id": "00" * 16})
            record_request(
                provider="p",
                model="m",
                adapter="a",
                body=b"{}",
                messages=[{"role": "user", "content": "x"}],
            )
            record_response(b'{"choices": []}', {"choices": []})
        starts = [
            ev.id.hex()
            for ev in EventReader.read_all_events(writer.path)
            if ev.kind == "run.started"
        ]
        for kind, payload in ends or []:
            given = dict(payload)
            if "source" in given:
                given["source_event_id"] = starts[given.pop("source")]
            sink.emit(kind, given)  # type: ignore[arg-type]
    return trace_path(repo, RUN_ID)


def test_an_interrupted_two_start_log_exits_0_before_and_after_repair(
    repo: Path,
) -> None:
    _two_runs(repo)
    before = _cli(repo, "verify", RUN_ID, "--cold")
    assert before.returncode == 0, before.stdout + before.stderr
    repaired = _cli(repo, "repair", RUN_ID, "--apply")
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    after = _cli(repo, "verify", RUN_ID, "--cold")
    assert _words(after.stdout).get("termination cause") == "pass", after.stdout
    assert after.returncode == 0, after.stdout + after.stderr


def test_two_starts_each_with_its_own_end_pass(repo: Path) -> None:
    ends = [("run.completed", {"reason": "done"}), ("run.completed", {"reason": "ok"})]
    line = _checks(_two_runs(repo, ends))["termination cause"]
    assert line.result == "pass", line


def test_a_synthesized_end_closes_its_own_start(repo: Path) -> None:
    synth = {"synthesized": True, "reason": "interrupted", "source": 1}
    ends = [("run.completed", {"reason": "done"}), ("run.aborted", synth)]
    line = _checks(_two_runs(repo, ends))["termination cause"]
    assert line.result == "pass", line


def test_a_synthesized_end_for_a_closed_start_fails(repo: Path) -> None:
    # The real end closes the first start; a second end for it is one too many.
    synth = {"synthesized": True, "reason": "interrupted", "source": 0}
    ends = [("run.completed", {"reason": "done"}), ("run.aborted", synth)]
    line = _checks(_two_runs(repo, ends))["termination cause"]
    assert line.result == "fail"
    assert "more than one end event" in line.detail


def test_a_blank_cause_is_no_cause(repo: Path) -> None:
    path = build_sample_run(repo, "full", end={"reason": "   "})
    assert _checks(path)["termination cause"].result == "fail"


def test_a_legacy_log_says_it_has_no_model_record(repo: Path) -> None:
    line = _checks(build_sample_run(repo, "old"))["termination cause"]
    assert line.result == "unavailable"
    assert "no model record in this log" in line.detail
    assert "v0.7" not in line.detail


@pytest.mark.parametrize(
    ("pre", "post"),
    [
        ({"tool_id": 1}, {"tool_id": "1"}),
        ({}, {"tool_id": ""}),
        ({"tool_id": "rm"}, {}),
    ],
)
def test_a_gate_pair_without_a_plain_tool_id_fails(
    repo: Path, pre: dict, post: dict
) -> None:
    events = [("tool.invocation.pre", pre), ("tool.invocation.post", post)]
    path = build_sample_run(repo, "no_retrieval", extra=events)
    line = _checks(path)["gate decision before every tool execution"]
    assert line.result == "fail", line
    assert "tool id" in line.detail


# ---------------------------------------------------------------------------
# Exit codes and the width of the printed lines.
# ---------------------------------------------------------------------------


def test_replay_exits_1_when_a_check_fails(repo: Path) -> None:
    build_sample_run(repo, "no_cause")
    result = _cli(repo, "replay", RUN_ID)
    assert _words(result.stdout).get("termination cause") == "fail", result.stdout
    assert result.returncode == 1, result.stdout + result.stderr


def test_replay_exits_0_when_nothing_fails(repo: Path) -> None:
    build_sample_run(repo, "full")
    result = _cli(repo, "replay", RUN_ID)
    assert "fail" not in _words(result.stdout).values(), result.stdout
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_tool_run_with_no_gate_decision_fails_and_exits_1(repo: Path) -> None:
    post = ("tool.invocation.post", {"tool_id": "fs.write", "ok": True})
    build_sample_run(repo, "no_retrieval", extra=[post])
    for verb in ("verify", "replay"):
        result = _cli(repo, verb, RUN_ID)
        gate = "gate decision before every tool execution"
        assert _words(result.stdout).get(gate) == "fail", result.stdout
        assert "'fs.write'" in result.stdout, result.stdout
        assert result.returncode == 1, verb


@pytest.mark.parametrize("columns", [80, 60, 40])
@pytest.mark.parametrize("verb", ["verify", "replay"])
def test_the_checklist_fits_the_screen(repo: Path, verb: str, columns: int) -> None:
    long_id = "c" + "x" * 70
    build_sample_run(repo, "no_retrieval", extra=[_requested(long_id)])
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    env["COLUMNS"] = str(columns)
    result = subprocess.run(
        [sys.executable, "-m", "ract.cli", "trace", verb, RUN_ID],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    out = result.stdout.splitlines()
    start = next(i for i, line in enumerate(out) if "hash chain" in line)
    checklist = out[start:]
    heads = [
        line for line in checklist if re.match(r"^  (pass|fail|unavailable) ", line)
    ]
    assert len(heads) == len(CHECKS), result.stdout
    too_wide = [line for line in checklist if len(line) > columns]
    assert not too_wide, "\n".join(too_wide)
    # Nothing is lost in the wrap: every check name and the detail are there.
    joined = " ".join(line.strip() for line in checklist)
    for name in CHECKS:
        assert name in joined, result.stdout
    assert long_id in "".join(line.strip() for line in checklist)
