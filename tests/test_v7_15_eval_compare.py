"""V7-15: ``ract eval compare <run_a> <run_b>``.

The screen is docs/ux/v07/SCREEN_SPEC_EVAL_COMPARE.md; the golden captures
docs/ux/v07/golden/compare_{80,60,40}.txt are the exact target at each
width, colour off. The two sample runs ``r-0041`` and ``r-0042`` are written
by the shared helper (tests/trace_sample_runs.py) with the real trace writer;
their kept request bodies go to the body store in a state folder that every
test points at a temporary folder, in process and in the subprocess.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from trace_sample_runs import build_compare_run  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
GOLDEN = REPO / "docs" / "ux" / "v07" / "golden"
STATE_KEYS = (
    "LOCALAPPDATA",
    "APPDATA",
    "HOME",
    "USERPROFILE",
    "XDG_STATE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
)


@pytest.fixture()
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    state.mkdir()
    for key in STATE_KEYS:
        monkeypatch.setenv(key, str(state))
    return tmp_path


@pytest.fixture()
def two_runs(scratch: Path) -> Path:
    build_compare_run(scratch, "r-0041", "pass")
    build_compare_run(scratch, "r-0042", "digest_fail")
    return scratch


def _env(width: int, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    env.pop("NO_COLOR", None)
    env["PYTHONPATH"] = str(REPO / "src")
    env["COLUMNS"] = str(width)
    env.update(extra)
    return env


def _compare(cwd: Path, *args: str, width: int = 80, **extra: str):
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", "eval", "compare", *args],
        cwd=cwd,
        env=_env(width, **extra),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _golden(width: int) -> str:
    return (GOLDEN / f"compare_{width}.txt").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The acceptance tests named by the card
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("width", [80, 60, 40])
def test_compare_equals_the_golden_at_80_60_and_40(two_runs: Path, width: int) -> None:
    result = _compare(two_runs, "r-0041", "r-0042", width=width)
    assert result.returncode == 1, result.stderr
    assert result.stdout == _golden(width)


class _Terminal(io.StringIO):
    """An output stream that says it is a terminal."""

    def isatty(self) -> bool:
        return True


def _on_terminal(two_runs: Path, width: int, monkeypatch: pytest.MonkeyPatch) -> str:
    from ract.trace.compare import run_compare

    monkeypatch.chdir(two_runs)
    out, err = _Terminal(), io.StringIO()
    code = run_compare("r-0041", "r-0042", columns=width, out=out, err=err)
    assert code == 1, err.getvalue()
    return out.getvalue()


@pytest.mark.parametrize("width", [80, 60, 40])
@pytest.mark.parametrize("value", ["1", " ", "false"])
def test_no_color_gives_the_same_bytes(
    two_runs: Path, width: int, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On a terminal with colour on, only the pass and fail words are coloured;
    # NO_COLOR set to any value, a space included, gives the plain bytes.
    from ract.tui import console

    monkeypatch.setattr(console, "_color", True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    coloured = _on_terminal(two_runs, width, monkeypatch)
    assert "\x1b[32mpass\x1b[0m" in coloured and "\x1b[31mfail\x1b[0m" in coloured
    plain = re.sub(r"\x1b\[[0-9;]*m", "", coloured)
    assert plain == _golden(width)
    monkeypatch.setenv("NO_COLOR", value)
    assert _on_terminal(two_runs, width, monkeypatch) == _golden(width)


def test_a_pipe_has_no_escape_codes(two_runs: Path) -> None:
    result = _compare(two_runs, "r-0041", "r-0042")
    assert result.returncode == 1, result.stderr
    assert "replay checklist" in result.stdout
    assert "\x1b" not in result.stdout
    assert "\x1b" not in result.stderr


def test_a_run_with_a_fail_line_exits_1_and_is_named(two_runs: Path) -> None:
    for first, second in (("r-0041", "r-0042"), ("r-0042", "r-0041")):
        result = _compare(two_runs, first, second)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "result: r-0042 fails the checklist (exit 1)" in result.stdout
        assert "  r-0042: fail (1 fail, 1 unavailable)" in result.stdout


def test_two_runs_with_only_pass_and_unavailable_exit_0(scratch: Path) -> None:
    build_compare_run(scratch, "r-0041", "pass")
    build_compare_run(scratch, "r-0043", "pass")
    result = _compare(scratch, "r-0041", "r-0043")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "  r-0041: pass (0 fail, 1 unavailable)" in result.stdout
    assert "  r-0043: pass (0 fail, 1 unavailable)" in result.stdout
    assert result.stdout.endswith("result: both runs pass the checklist (exit 0)\n")


def test_unavailable_is_never_printed_as_pass(two_runs: Path) -> None:
    from ract.trace.checklist import cold_checklist

    events = two_runs / "evals" / "runs" / "r-0041" / "events.jsonl"
    lines = cold_checklist(events)
    unavailable = [line.check for line in lines if line.result == "unavailable"]
    assert unavailable == ["retrieval attestations"]
    shown = _compare(two_runs, "r-0041", "r-0042", "--json")
    document = json.loads(shown.stdout)
    for run in document["runs"]:
        rows = {row["check"]: row["result"] for row in run["checklist"]}
        assert rows["retrieval attestations"] == "unavailable"
        assert run["checklist_counts"]["unavailable"] == 1
        passed = 4 if run["label"] == "r-0042" else 5
        assert run["checklist_counts"]["pass"] == passed
    text = _compare(two_runs, "r-0041", "r-0042").stdout
    assert "retrieval attestations: pass" not in text
    assert "(0 fail, 1 unavailable)" in text


@pytest.mark.parametrize("width", [80, 60, 40])
def test_no_line_is_wider_than_its_width(two_runs: Path, width: int) -> None:
    for path in (GOLDEN / f"compare_{width}.txt",):
        for line in path.read_text(encoding="utf-8").splitlines():
            assert len(line) <= width, line
    for columns in (width, width + 1, width - 1):
        result = _compare(two_runs, "r-0041", "r-0042", width=columns)
        assert result.returncode == 1, result.stderr
        assert "replay checklist" in result.stdout
        for line in result.stdout.splitlines():
            assert len(line) <= columns, (columns, line)


# ---------------------------------------------------------------------------
# More: the exit codes, the JSON, hostile and odd runs
# ---------------------------------------------------------------------------


def test_json_is_one_document_with_both_runs_and_the_exit(two_runs: Path) -> None:
    result = _compare(two_runs, "r-0041", "r-0042", "--json")
    assert result.returncode == 1, result.stderr
    document = json.loads(result.stdout)
    assert document["schema"] == "ract.eval.compare/1"
    assert document["exit"] == 1
    assert document["failing"] == ["r-0042"]
    first, second = document["runs"]
    assert first["label"] == "r-0041" and second["label"] == "r-0042"
    assert first["tool_calls"] == 3 and second["tool_calls"] == 5
    assert second["gate_denials"] == 1
    assert second["requests_by_purpose"] == [
        {"purpose": "plan", "requests": 1},
        {"purpose": "edit", "requests": 2},
    ]
    assert (second["tokens_in"], second["tokens_out"]) == (2674, 298)
    assert second["halt_cause"] == "T5 budget"
    assert second["step_verdicts"] == ["done", "failed"]
    assert first["verification"] == "verified"
    assert second["verification"] == "not verified"
    assert (first["wall_time_s"], second["wall_time_s"]) == (41, 118)
    assert first["checklist_result"] == "pass"
    assert second["checklist_result"] == "fail"


def test_a_missing_run_is_refused_with_exit_2(two_runs: Path) -> None:
    result = _compare(two_runs, "r-0041", "r-9999")
    assert result.returncode == 2
    assert "no trace found for r-9999" in result.stderr
    assert result.stdout == ""


def test_a_run_given_as_a_path_is_read(two_runs: Path) -> None:
    folder = two_runs / "evals" / "runs" / "r-0042"
    result = _compare(two_runs, "r-0041", str(folder))
    assert result.returncode == 1
    assert "result: r-0042 fails the checklist (exit 1)" in result.stdout


def test_a_trace_that_is_not_json_lines_is_not_a_traceback(scratch: Path) -> None:
    build_compare_run(scratch, "r-0041", "pass")
    bad = scratch / "evals" / "runs" / "r-0050" / "events.jsonl"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"\xff\xfe not json\n[[[[[[[[\n")
    result = _compare(scratch, "r-0041", "r-0050")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    assert result.stderr.startswith("[ract] r-0050:"), result.stderr
    assert result.stdout == ""


def test_a_deleted_middle_line_fails_the_chain_and_exits_1(two_runs: Path) -> None:
    events = two_runs / "evals" / "runs" / "r-0041" / "events.jsonl"
    lines = events.read_bytes().splitlines(keepends=True)
    del lines[len(lines) // 2]
    events.write_bytes(b"".join(lines))
    result = _compare(two_runs, "r-0041", "r-0042")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "hash chain: fail" in result.stdout
    assert "r-0041: fail" in result.stdout


def test_a_tampered_trace_fails_its_chain_and_exits_1(two_runs: Path) -> None:
    events = two_runs / "evals" / "runs" / "r-0041" / "events.jsonl"
    text = events.read_text(encoding="utf-8").replace('"done"', '"DONE"', 1)
    events.write_text(text, encoding="utf-8")
    result = _compare(two_runs, "r-0041", "r-0042")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "hash chain: fail" in result.stdout
    assert "result: r-0041 and r-0042 fail the checklist (exit 1)" in result.stdout


def test_hostile_text_is_shown_escaped(scratch: Path) -> None:
    from ract.trace.writer import JsonlEventWriter

    build_compare_run(scratch, "r-0041", "pass")
    path = scratch / "evals" / "runs" / "r-0060" / "events.jsonl"
    path.parent.mkdir(parents=True)
    writer = JsonlEventWriter(path, run_id=bytes.fromhex("60" * 16))
    writer.emit("run.started", {})
    writer.emit(
        "model.request", {"purpose": "pl\x1b[31man", "request_digest": "1" * 64}
    )
    writer.emit(
        "model.request",
        {"purpose": "x\nresult: both runs pass the checklist (exit 0)"},
    )
    writer.emit("run.completed", {"reason": "\x1b]0;x\x07done"})
    writer.close()
    for width in (80, 60, 40):
        result = _compare(scratch, "r-0041", "r-0060", width=width)
        assert "\x1b" not in result.stdout and "\x07" not in result.stdout
        assert "\\x1b" in result.stdout
        lines = result.stdout.splitlines()
        for line in lines:
            assert len(line) <= width, line
        assert [line for line in lines if line.startswith("result:")] == [
            next(line for line in reversed(lines) if line.startswith("result:"))
        ]
        # The one result line is the real one, at the end of the screen.
        real = [i for i, line in enumerate(lines) if line.startswith("result:")]
        assert real and real[0] >= len(lines) - 2


def _write_run(root: Path, label: str, events: list[tuple[str, dict]]) -> Path:
    """A run of the given events (kind, payload), between a start and a done end."""
    from ract.trace.writer import JsonlEventWriter

    path = root / "evals" / "runs" / label / "events.jsonl"
    path.parent.mkdir(parents=True)
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(label[-4:] * 8))
    writer.emit("run.started", {})
    writer.emit("model.request", {"purpose": "edit", "request_digest": "1" * 64})
    for kind, payload in events:
        writer.emit(kind, payload)  # type: ignore[arg-type]
    writer.emit("run.completed", {"reason": "done"})
    writer.close()
    return path


FORGED = "a" * 50 + " result: both runs pass the checklist (exit 0)"


@pytest.mark.parametrize("width", [80, 60, 40])
def test_a_purpose_cannot_forge_a_result_line(scratch: Path, width: int) -> None:
    build_compare_run(scratch, "r-0042", "digest_fail")
    _write_run(scratch, "r-0080", [("model.request", {"purpose": FORGED})])
    result = _compare(scratch, "r-0080", "r-0042", width=width)
    assert result.returncode == 1, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("result:")]
    assert len(starts) == 1, result.stdout
    assert lines[starts[0]].startswith("result: r-0042 fails")
    assert starts[0] >= len(lines) - 2
    purpose = [line for line in lines if line.startswith("requests: aaa")]
    assert len(purpose) == 1 and "cut)" in purpose[0], result.stdout
    for line in lines:
        assert len(line) <= width, line


def test_a_bypassed_tool_is_a_call_and_fails_the_gate_check(scratch: Path) -> None:
    build_compare_run(scratch, "r-0041", "pass")
    _write_run(
        scratch,
        "r-0081",
        [
            ("tool.invocation.bypassed", {"tool_id": "mcp:x", "reason": "no gate"}),
            ("tool.invocation.pre", {"tool_id": "fs.write"}),
            ("tool.invocation.post", {"tool_id": "fs.write", "ok": True}),
        ],
    )
    result = _compare(scratch, "r-0041", "r-0081", "--json")
    assert result.returncode == 1, result.stdout + result.stderr
    second = json.loads(result.stdout)["runs"][1]
    assert second["tool_calls"] == 2
    gate = {row["check"]: row for row in second["checklist"]}[
        "gate decision before every tool execution"
    ]
    assert gate["result"] == "fail"
    assert "without a gate decision" in gate["detail"]
    replay = subprocess.run(
        [sys.executable, "-m", "ract.cli", "trace", "replay", "r-0081"],
        cwd=scratch,
        env=_env(80),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert replay.returncode == 1, replay.stdout + replay.stderr
    assert "ran without a gate decision" in " ".join(replay.stdout.split())


def test_inspect_shows_a_bypassed_tool_ran_without_the_gate(scratch: Path) -> None:
    from ract.trace.inspect import load_run

    path = _write_run(
        scratch,
        "r-0082",
        [("tool.invocation.bypassed", {"tool_id": "mcp:x", "reason": "approved"})],
    )
    [gate] = load_run(path).gates
    assert gate.decision == "ran without the gate"


def test_a_sandbox_denial_counts_and_a_rejected_handshake_does_not(
    scratch: Path,
) -> None:
    build_compare_run(scratch, "r-0041", "pass")
    _write_run(
        scratch,
        "r-0083",
        [
            ("sandbox.denied", {"manifest_digest": "d" * 64, "reason": "profile"}),
            ("tool.invocation.refused", {"tool_id": "run.shell", "reason": "policy"}),
            ("handshake.resolved", {"status": "rejected"}),
        ],
    )
    result = _compare(scratch, "r-0041", "r-0083", "--json")
    second = json.loads(result.stdout)["runs"][1]
    assert second["gate_denials"] == 2
    assert second["tool_calls"] == 1


def test_an_unreadable_kept_body_is_named_by_request_and_no_digest_is_shown(
    scratch: Path,
) -> None:
    from ract.trace.run_trace import prompts_root

    events = build_compare_run(scratch, "r-0041", "pass")
    build_compare_run(scratch, "r-0043", "pass", run_hex="cd" * 16)
    first = json.loads(events.read_text(encoding="utf-8").splitlines()[2])
    digest = first["payload"]["request_digest"]
    run_hex = first["run_id"]
    (prompts_root() / run_hex / f"{digest}.json").write_text("not json{", "utf-8")
    result = _compare(scratch, "r-0041", "r-0043")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "request 1: its kept body could not be read" in result.stdout
    assert "does not match its record" not in result.stdout
    replay = subprocess.run(
        [sys.executable, "-m", "ract.cli", "trace", "replay", "r-0041"],
        cwd=scratch,
        env=_env(80),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert replay.returncode == 1
    assert "request 1: its kept body could not be read" in replay.stdout
    for text in (result.stdout, result.stderr, replay.stdout, replay.stderr):
        assert digest not in text and digest[:16] not in text


@pytest.mark.parametrize("width", [80, 60, 40])
def test_wide_characters_fit_their_width(scratch: Path, width: int) -> None:
    from rich.cells import cell_len

    build_compare_run(scratch, "r-0041", "pass")
    wide = "字" * 30
    path = scratch / "evals" / "runs" / "r-0084" / "events.jsonl"
    path.parent.mkdir(parents=True)
    from ract.trace.writer import JsonlEventWriter

    writer = JsonlEventWriter(path, run_id=bytes.fromhex("84" * 16))
    writer.emit("run.started", {})
    writer.emit("model.request", {"purpose": wide, "request_digest": "1" * 64})
    writer.emit("run.completed", {"reason": wide})
    writer.close()
    result = _compare(scratch, "r-0041", "r-0084", width=width)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "字" in result.stdout
    for line in result.stdout.splitlines():
        assert cell_len(line) <= width, line


def test_the_same_trace_twice_is_said(two_runs: Path) -> None:
    folder = two_runs / "evals" / "runs" / "r-0041"
    result = _compare(two_runs, "r-0041", str(folder))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "  both arguments are the same trace" in result.stdout
    document = json.loads(_compare(two_runs, "r-0041", str(folder), "--json").stdout)
    assert document["same_trace"] is True
    other = json.loads(_compare(two_runs, "r-0041", "r-0042", "--json").stdout)
    assert other["same_trace"] is False


def test_an_empty_run_id_is_refused_plainly(two_runs: Path) -> None:
    for args in (("", "r-0041"), ("r-0041", "  ")):
        result = _compare(two_runs, *args)
        assert result.returncode == 2
        assert result.stderr == "[ract] a run id or path is needed\n"
        assert result.stdout == ""


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_compare_writes_nothing(two_runs: Path) -> None:
    before = _snapshot(two_runs)
    assert _compare(two_runs, "r-0041", "r-0042").returncode == 1
    assert _compare(two_runs, "r-0041", "r-0042", "--json").returncode == 1
    assert _snapshot(two_runs) == before


def test_long_run_names_use_one_line_per_run(scratch: Path) -> None:
    long_a = "run-20261128-120000-aaaa"
    long_b = "run-20261128-130000-bbbb"
    build_compare_run(scratch, long_a, "pass")
    build_compare_run(scratch, long_b, "pass", run_hex="cd" * 16)
    for width in (80, 60, 40):
        result = _compare(scratch, long_a, long_b, width=width)
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"  {long_a}: 3" in result.stdout
        for line in result.stdout.splitlines():
            assert len(line) <= width, line


def test_an_unfinished_run_says_so_in_words(scratch: Path) -> None:
    from ract.trace.writer import JsonlEventWriter

    build_compare_run(scratch, "r-0041", "pass")
    path = scratch / "evals" / "runs" / "r-0070" / "events.jsonl"
    path.parent.mkdir(parents=True)
    writer = JsonlEventWriter(path, run_id=bytes.fromhex("70" * 16))
    writer.emit("run.started", {})
    writer.close()
    result = _compare(scratch, "r-0041", "r-0070", "--json")
    second = json.loads(result.stdout)["runs"][1]
    assert result.returncode == 0
    assert second["halt_cause"] == "not finished"
    assert second["wall_time_s"] is None
    shown = _compare(scratch, "r-0041", "r-0070")
    assert shown.returncode == 0
    text = " ".join(shown.stdout.split())
    assert "halt cause done not finished" in text
    assert "r-0070: not finished (no end event)" in text
    assert "ract trace verify --anchor" in text


@pytest.mark.parametrize("columns", [20, 39, 55, 79, 200])
def test_any_terminal_width_is_drawn_inside_40_to_80(
    two_runs: Path, columns: int
) -> None:
    from ract.trace.compare import compare_layout, load_side, render_compare

    root = two_runs / "evals" / "runs"
    sides = [
        load_side(root / "r-0041" / "events.jsonl", "r-0041"),
        load_side(root / "r-0042" / "events.jsonl", "r-0042"),
    ]
    width = compare_layout(columns)
    assert width in (40, 60, 80) and width <= max(40, columns)
    for line in render_compare(sides, width):
        assert len(line) <= width, line


def test_eval_help_lists_compare(scratch: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "ract.cli", "eval", "--help"],
        cwd=scratch,
        env=_env(80),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert result.returncode == 0
    assert "compare" in result.stdout


def _verify(cwd: Path, *args: str):
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", "trace", "verify", *args],
        cwd=cwd,
        env=_env(80),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def test_trace_verify_names_kept_bodies_by_request_never_by_file(
    scratch: Path,
) -> None:
    # Request 1's body cannot be read, request 2's file is gone (not checked),
    # request 3's does not match. The body files are named by a plain SHA-256
    # of what was sent, so no output may carry those names.
    from ract.trace.run_trace import prompts_root

    events = build_compare_run(scratch, "r-0042", "digest_fail")
    records = [json.loads(line) for line in events.read_text("utf-8").splitlines()]
    requests = [r for r in records if r["kind"] == "model.request"]
    digests = [r["payload"]["request_digest"] for r in requests]
    folder = prompts_root() / requests[0]["run_id"]
    (folder / f"{digests[0]}.json").write_text("not json{", encoding="utf-8")
    (folder / f"{digests[1]}.json").unlink()
    text = _verify(scratch, "r-0042")
    machine = _verify(scratch, "r-0042", "--json")
    assert text.returncode == 1 and machine.returncode == 1, text.stdout + text.stderr
    document = json.loads(machine.stdout)
    assert document["kept_body_problems"] == [
        "request 1: its kept body could not be read",
        "request 3 does not match its record",
    ]
    [unchecked] = document["kept_bodies_not_checked"]
    assert unchecked.startswith("request 2: not checked")
    flat = " ".join(text.stdout.split())
    assert "request 1: its kept body could not be read" in flat
    for output in (text.stdout, text.stderr, machine.stdout, machine.stderr):
        assert not re.search(r"[0-9a-f]{64}\.json", output), output
        for digest in digests:
            assert digest not in output and digest[:12] not in output


def test_load_body_refusals_name_no_file(scratch: Path) -> None:
    from ract.trace.model_record import BodyMissing, load_body
    from ract.trace.run_trace import prompts_root

    name = "ab" * 32 + ".json"
    with pytest.raises(BodyMissing) as missing:
        load_body("cd" * 16, name)
    folder = prompts_root() / ("cd" * 16)
    folder.mkdir(parents=True)
    (folder / name).write_text("[[[", encoding="utf-8")
    with pytest.raises(ValueError) as unread:
        load_body("cd" * 16, name)
    for exc in (missing.value, unread.value):
        assert "ab" * 8 not in str(exc)
