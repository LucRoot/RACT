"""V7-12: `ract trace inspect <run>` and `--model-view <step>`.

The screen is docs/ux/v07/SCREEN_SPEC_TRACE_INSPECT.md; the golden captures
in docs/ux/v07/golden/ are the exact target at each width, colour off. The
sample run ``r-0042`` is written with the real trace writer in the shape a
real run writes it (a request carries no step id; it belongs to the step
that is open): two steps, three requests (step 2 has two edit requests, the
second a retry), two gate decisions, halt cause T5 budget (exit 4).

Every subprocess runs with the state folders the suite's conftest already
points at a temporary folder, so nothing reads or writes the real ones.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
GOLDEN = REPO / "docs" / "ux" / "v07" / "golden"
RUN_ID = "ab" * 16
LABEL = "r-0042"
STEP_1, STEP_2 = bytes.fromhex("11" * 16), bytes.fromhex("22" * 16)
EDIT_DIGEST = "9b1c3e5f7a20" + "0" * 52
PLAN_PREFIX = "5d07c41e9a83" + "1" * 52
EDIT_PREFIX = "c3a9f0b27d16" + "2" * 52


def _write_sample_run(path: Path) -> None:
    """The sample run the goldens describe, written by the real writer."""
    from ract.trace.writer import JsonlEventWriter

    path.parent.mkdir(parents=True, exist_ok=True)
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN_ID))
    writer.emit("run.started", {"intent": "add a test"})
    writer.emit("step.started", {}, step_id=STEP_1)
    # V7-R18: each request's prefix digest, recorded just before it.
    writer.emit("context.assembled", {"items": [], "prefix_digest": PLAN_PREFIX})
    writer.emit(
        "model.request",
        {
            "purpose": "plan",
            "request_digest": "1" * 64,
            "attempt": 1,
            "body_kept": False,
        },
    )
    writer.emit(
        "model.response", {"usage": {"input_tokens": 1204, "output_tokens": 88}}
    )
    writer.emit("step.committed", {}, step_id=STEP_1)
    writer.emit("step.started", {}, step_id=STEP_2)
    for attempt, digest in ((1, EDIT_DIGEST), (2, "7" * 64)):
        writer.emit("context.assembled", {"items": [], "prefix_digest": EDIT_PREFIX})
        writer.emit(
            "model.request",
            {
                "purpose": "edit",
                "request_digest": digest,
                "attempt": attempt,
                "body_kept": False,
            },
        )
        writer.emit(
            "model.response", {"usage": {"input_tokens": 735, "output_tokens": 105}}
        )
    writer.emit(
        "tool.called",
        {
            "tool": "write",
            "target": "src/sample.py",
            "tier": 1,
            "decision": "allowed by policy",
        },
    )
    writer.emit(
        "tool.called",
        {
            "tool": "run",
            "argv": ["python", "-m", "pytest"],
            "tier": 3,
            "decision": "approved once",
        },
    )
    writer.emit(
        "step.rolled_back",
        {"reason": "failed, tests/test_sample.py::test_add"},
        step_id=STEP_2,
    )
    writer.emit(
        "run.aborted",
        {
            "termination_cause": "T5 budget",
            "detail": "the time limit ran out during step 2",
            "exit": 4,
        },
    )
    writer.close()


@pytest.fixture()
def sample_run(tmp_path: Path) -> Path:
    """The sample run filed as ``evals/runs/r-0042`` under a scratch folder."""
    events = tmp_path / "evals" / "runs" / LABEL / "events.jsonl"
    _write_sample_run(events)
    return events


def _env(width: int = 80, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    env.pop("NO_COLOR", None)
    env["PYTHONPATH"] = str(REPO / "src")
    env["COLUMNS"] = str(width)
    env.update(extra)
    return env


def _ract(cwd: Path, *args: str, width: int = 80, **extra: str):
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", "trace", *args],
        cwd=cwd,
        env=_env(width, **extra),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _inspect(sample_run: Path, *args: str, width: int = 80, **extra: str):
    """``ract trace inspect r-0042`` from the scratch folder (found by its id)."""
    return _ract(sample_run.parents[3], "inspect", LABEL, *args, width=width, **extra)


def _golden(name: str) -> str:
    return (GOLDEN / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The timeline equals the goldens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("width", [80, 60, 40])
def test_the_timeline_equals_the_golden_at_each_width(
    sample_run: Path, width: int
) -> None:
    result = _inspect(sample_run, width=width)
    assert result.returncode == 0, result.stderr
    assert result.stdout == _golden(f"trace_inspect_{width}.txt")


@pytest.mark.parametrize("width", [80, 60, 40])
def test_no_color_gives_the_same_bytes(sample_run: Path, width: int) -> None:
    plain = _inspect(sample_run, width=width)
    no_colour = _inspect(sample_run, width=width, NO_COLOR="1")
    assert no_colour.stdout == plain.stdout == _golden(f"trace_inspect_{width}.txt")


def test_a_pipe_has_no_escape_codes_even_when_a_mismatch_is_shown(
    tmp_path: Path,
) -> None:
    events = _record_one_request(tmp_path, '{"messages": []}')
    _tamper(events, '{"messages": []}', '{"messages": [1]}')
    result = _ract(tmp_path, "inspect", str(events), "--model-view", "1")
    assert "MODEL_VIEW_MISMATCH" in result.stdout
    assert "\x1b" not in result.stdout


def test_every_golden_line_fits_its_width() -> None:
    for path in GOLDEN.glob("*.txt"):
        if not path.stem.startswith(("trace_inspect_", "model_view_")):
            continue
        width = int(path.stem.rsplit("_", 1)[1])
        for line in path.read_text(encoding="utf-8").splitlines():
            assert len(line) <= width, f"{path.name}: {line!r}"


@pytest.mark.parametrize("columns", [20, 39, 55, 79, 200])
def test_any_terminal_width_is_drawn_inside_40_to_80(
    sample_run: Path, columns: int
) -> None:
    from ract.trace.inspect import load_run, render_timeline, screen_width

    width = screen_width(columns)
    assert 40 <= width <= 80
    for line in render_timeline(load_run(sample_run, LABEL), width):
        assert len(line) <= width, line


# ---------------------------------------------------------------------------
# The model view equals the goldens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("width", [80, 40])
def test_model_view_unavailable_equals_the_golden_and_exits_zero(
    sample_run: Path, width: int
) -> None:
    result = _inspect(sample_run, "--model-view", "2", width=width)
    assert result.returncode == 0, result.stderr
    timeline = _golden(f"trace_inspect_{width}.txt")
    assert result.stdout == timeline + "\n" + _golden(
        f"model_view_unavailable_{width}.txt"
    )


@pytest.mark.parametrize("width", [80, 40])
@pytest.mark.parametrize("result_word", ["ok", "mismatch", "unavailable"])
def test_model_view_renderer_equals_the_golden(
    sample_run: Path, width: int, result_word: str
) -> None:
    """The three results, drawn for the sample's step 2 with an 812-byte body."""
    from ract.trace import inspect as ti

    check = {
        "ok": ti.BodyCheck(ti.RESULT_OK, 812),
        "mismatch": ti.BodyCheck(ti.RESULT_MISMATCH, 812),
        "unavailable": ti.BodyCheck(ti.RESULT_UNAVAILABLE),
    }[result_word]
    lines = ti.render_model_view(ti.load_run(sample_run, LABEL), 2, 1, check, width)
    assert "\n".join(lines) + "\n" == _golden(f"model_view_{result_word}_{width}.txt")


def test_the_second_request_of_a_step_is_reached_with_step_dot_n(
    sample_run: Path,
) -> None:
    result = _inspect(sample_run, "--model-view", "2.2")
    assert result.returncode == 0, result.stderr
    assert "step 2, request 2 of 2 (edit)" in result.stdout
    assert "request digest: 777777777777" in result.stdout


@pytest.mark.parametrize(
    ("view", "words"),
    [
        ("3", "has no step 3"),
        ("2.3", "there is no request 3"),
        ("x", "neither"),
        ("0", "start at 1"),
    ],
)
def test_a_view_that_does_not_exist_is_refused_in_words(
    sample_run: Path, view: str, words: str
) -> None:
    result = _inspect(sample_run, "--model-view", view)
    assert result.returncode == 2
    assert words in result.stderr
    assert "Traceback" not in result.stderr


# ---------------------------------------------------------------------------
# Kept bodies, through the real recording path
# ---------------------------------------------------------------------------


def _record_one_request(folder: Path, body_text: str) -> Path:
    """One run whose single request keeps its body (run_trace with
    keep_prompts, then record_request). Returns the trace in the state folder."""
    from ract.trace.model_record import record_request
    from ract.trace.run_trace import run_trace, trace_id_for, trace_path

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
    return trace_path(folder, trace_id_for(RUN_ID))


def _tamper(events: Path, old: str, new: str) -> None:
    from ract.trace.run_trace import prompts_root
    from ract.trace.writer import read_trace_document

    ref = read_trace_document(events).events[-1].payload["body_ref"]
    path = prompts_root() / RUN_ID / ref
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["body"] == old
    record["body"] = new
    path.write_text(json.dumps(record), encoding="utf-8")


def test_model_view_ok_when_a_kept_body_matches(tmp_path: Path) -> None:
    body = json.dumps({"messages": [{"role": "user", "content": "hello"}]})
    events = _record_one_request(tmp_path, body)
    result = _ract(tmp_path, "inspect", str(events), "--model-view", "1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "result: MODEL_VIEW_OK" in result.stdout
    assert f"body: kept, {len(body.encode()):,} bytes" in result.stdout
    verify = _ract(tmp_path, "verify", str(events))
    assert verify.returncode == 0, verify.stdout + verify.stderr


def test_a_one_byte_change_to_a_kept_body_is_a_mismatch_and_verify_exits_1(
    tmp_path: Path,
) -> None:
    body = json.dumps({"messages": [{"role": "user", "content": "hello"}]})
    events = _record_one_request(tmp_path, body)
    _tamper(events, body, body.replace("hello", "hellO"))
    result = _ract(tmp_path, "inspect", str(events), "--model-view", "1")
    assert result.returncode == 1
    assert "result: MODEL_VIEW_MISMATCH" in result.stdout
    as_json = _ract(tmp_path, "inspect", str(events), "--model-view", "1", "--json")
    assert as_json.returncode == 1
    assert json.loads(as_json.stdout)["model_view"]["result"] == "MODEL_VIEW_MISMATCH"
    verify = _ract(tmp_path, "verify", str(events))
    assert verify.returncode == 1, verify.stdout + verify.stderr
    assert "kept bodies: not verified" in verify.stdout


def test_a_kept_body_that_is_gone_is_a_mismatch_in_words(tmp_path: Path) -> None:
    from ract.trace.run_trace import prompts_root
    from ract.trace.writer import read_trace_document

    events = _record_one_request(tmp_path, '{"messages": []}')
    ref = read_trace_document(events).events[-1].payload["body_ref"]
    (prompts_root() / RUN_ID / ref).unlink()
    result = _ract(tmp_path, "inspect", str(events), "--model-view", "1")
    assert result.returncode == 1
    assert "body: kept, unreadable" in result.stdout
    assert "MODEL_VIEW_MISMATCH" in result.stdout


def test_unavailable_is_never_counted_as_a_failure(sample_run: Path) -> None:
    for view in ("1", "2", "2.2"):
        result = _inspect(sample_run, "--model-view", view, "--json")
        assert result.returncode == 0
        assert (
            json.loads(result.stdout)["model_view"]["result"]
            == "MODEL_VIEW_UNAVAILABLE"
        )


# ---------------------------------------------------------------------------
# --json and hostile traces
# ---------------------------------------------------------------------------


def test_json_is_one_document_with_the_same_facts_and_full_digests(
    sample_run: Path,
) -> None:
    result = _inspect(sample_run, "--json")
    assert result.returncode == 0
    document = json.loads(result.stdout)
    assert document["schema"] == "ract.trace.inspect/1"
    assert document["run_id"] == RUN_ID
    assert document["halt"] == {
        "cause": "T5 budget",
        "detail": "the time limit ran out during step 2",
        "exit": 4,
    }
    assert [s["result"] for s in document["steps"]] == ["done", "failed"]
    assert [r["step"] for r in document["requests"]] == [1, 2, 2]
    assert [r["request_digest"] for r in document["requests"]][1] == EDIT_DIGEST
    assert [g["tier"] for g in document["gate_decisions"]] == ["tier 1", "tier 3"]
    assert [r["prefix"] for r in document["requests"]] == [
        "first_for_this_model",
        "system_and_tools_changed",
        "system_and_tools_unchanged",
    ]
    assert document["requests"][2]["prefix_digest"] == EDIT_PREFIX


def test_control_characters_show_as_escapes(tmp_path: Path) -> None:
    """A purpose carrying a control character shows escaped on the screen and
    rides inside the JSON document unchanged."""
    from ract.trace.writer import JsonlEventWriter

    events = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(events, run_id=bytes.fromhex(RUN_ID))
    writer.emit("run.started", {})
    writer.emit(
        "model.request",
        {"purpose": "edit\x1b[2J‮", "request_digest": "0" * 64, "body_kept": False},
    )
    writer.close()
    document = json.loads(_ract(tmp_path, "inspect", str(events), "--json").stdout)
    assert [r["purpose"] for r in document["requests"]] == ["edit\x1b[2J‮"]
    plain = _ract(tmp_path, "inspect", str(events))
    assert plain.returncode == 0
    assert "edit\\x1b[2J" in plain.stdout
    assert "\x1b" not in plain.stdout and "‮" not in plain.stdout


@pytest.mark.parametrize(
    "payload",
    [
        {"purpose": ["a", 1], "attempt": "x", "body_kept": "yes"},
        {"purpose": {"deep": [1]}, "attempt": 10**40, "request_digest": 5},
        {"purpose": None, "attempt": -3, "body_kept": True, "body_ref": "../../x"},
    ],
)
def test_hostile_payload_types_never_crash(tmp_path: Path, payload: dict) -> None:
    from ract.trace.inspect import (
        load_run,
        render_model_view,
        render_timeline,
        check_body,
    )
    from ract.trace.writer import JsonlEventWriter

    events = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(events, run_id=bytes.fromhex(RUN_ID))
    writer.emit("step.started", {"kind": ["x"] * 3})
    writer.emit("model.request", payload)
    writer.emit(
        "model.response", {"usage": {"input_tokens": "9", "output_tokens": 1.5}}
    )
    writer.emit("tool.called", {"tool": {"x": 1}, "tier": True, "argv": [1, None]})
    writer.emit("run.aborted", {"termination_cause": 7, "exit": 999})
    writer.close()
    view = load_run(events)
    for width in (80, 60, 40):
        render_timeline(view, width)
        check = check_body(view, view.requests[0])
        render_model_view(view, 1, 1, check, width)
    assert view.halt_exit is None
    result = _ract(tmp_path, "inspect", str(events), "--model-view", "1", "--json")
    assert result.returncode in (0, 1)
    json.loads(result.stdout)


def test_a_torn_tail_is_noted_not_hidden(sample_run: Path) -> None:
    with sample_run.open("ab") as handle:
        handle.write(b'{"kind": "step.sta')
    result = _inspect(sample_run)
    assert result.returncode == 0, result.stderr
    assert "note: the trace ends in a torn line" in result.stdout


def test_a_trace_reached_through_a_missing_run_id_is_refused_in_words(
    tmp_path: Path,
) -> None:
    result = _ract(tmp_path, "inspect", "no-such-run")
    assert result.returncode == 2
    assert "no trace found for no-such-run" in result.stderr


def test_an_over_cap_trace_is_refused_before_reading(
    sample_run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.trace import inspect as ti
    from ract.trace import writer as tw

    real = tw.read_trace_document
    monkeypatch.setattr(tw, "read_trace_document", lambda p: real(p, cap=16))
    err = io.StringIO()
    assert ti.run_inspect(sample_run, out=io.StringIO(), err=err) == 2
    assert "over the read cap" in err.getvalue()


def test_against_workspace_compares_only_files_inside_the_workspace(
    tmp_path: Path,
) -> None:
    import hashlib

    from ract.trace.inspect import changed_sources
    from ract.trace.writer import JsonlEventWriter

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "same.md").write_text("same", encoding="utf-8")
    (workspace / "edited.md").write_text("now", encoding="utf-8")
    (tmp_path / "outside.md").write_text("secret", encoding="utf-8")
    digest = hashlib.sha256(b"same").hexdigest()
    items = [
        {"pointer": "messages/0", "sha256": "0" * 64},
        {"pointer": "same.md", "sha256": digest},
        {"pointer": "edited.md", "sha256": hashlib.sha256(b"then").hexdigest()},
        {"pointer": "gone.md", "sha256": digest},
        {"pointer": "../outside.md", "sha256": digest},
        {"pointer": str(tmp_path / "outside.md"), "sha256": digest},
    ]
    events = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(events, run_id=bytes.fromhex(RUN_ID))
    writer.emit("context.assembled", {"items": items})
    writer.close()
    assert changed_sources(events, workspace) == ["edited.md", "gone.md: missing"]


def test_against_workspace_on_message_only_manifests_says_so(sample_run: Path) -> None:
    result = _inspect(sample_run, "--model-view", "2", "--against-workspace")
    assert result.returncode == 0
    flat = " ".join(result.stdout.split())
    assert "no workspace items were recorded in this run; nothing was compared" in flat
    assert "names no workspace file" not in flat
