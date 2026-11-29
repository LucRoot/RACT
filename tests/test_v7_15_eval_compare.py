"""V7-15: ``ract eval compare <run_a> <run_b>``.

The screen is docs/ux/v07/SCREEN_SPEC_EVAL_COMPARE.md; the golden captures
docs/ux/v07/golden/compare_{80,60,40}.txt are the exact target at each
width, colour off. The two sample runs ``r-0041`` and ``r-0042`` are written
by the shared helper (tests/trace_sample_runs.py) with the real trace writer;
their kept request bodies go to the body store in a state folder that every
test points at a temporary folder, in process and in the subprocess.
"""

from __future__ import annotations

import json
import os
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


@pytest.mark.parametrize("width", [80, 60, 40])
def test_no_color_gives_the_same_bytes(two_runs: Path, width: int) -> None:
    plain = _compare(two_runs, "r-0041", "r-0042", width=width)
    no_colour = _compare(two_runs, "r-0041", "r-0042", width=width, NO_COLOR="1")
    assert no_colour.stdout == plain.stdout == _golden(width)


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
    assert result.returncode in (1, 2), result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    assert "unrecognized arguments" not in result.stderr
    if result.returncode == 2:
        assert result.stderr.startswith("[ract] r-0050:"), result.stderr
    else:
        assert "r-0050" in result.stdout.splitlines()[-1]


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
    writer.emit("run.completed", {"reason": "\x1b]0;x\x07done"})
    writer.close()
    for width in (80, 60, 40):
        result = _compare(scratch, "r-0041", "r-0060", width=width)
        assert "\x1b" not in result.stdout and "\x07" not in result.stdout
        assert "\\x1b" in result.stdout
        for line in result.stdout.splitlines():
            assert len(line) <= width, line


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
    assert second["halt_cause"] == "not recorded"
    assert second["wall_time_s"] is None
    text = _compare(scratch, "r-0041", "r-0070").stdout
    assert "not recorded" in text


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
