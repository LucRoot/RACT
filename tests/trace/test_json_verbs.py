"""Every ``--json`` verb prints exactly one parseable document (V7-11).

The machine form is written by ``machine_json``: string values are
shortened inside the data (never by cutting the document), numbers that
are not finite are refused in words, and nothing is appended to the
output. A deep structure is refused in words instead of hitting the
interpreter's recursion limit.
"""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from ract.trace.shown import (
    MACHINE_STRING_LIMIT,
    MachineJSONRefused,
    machine_json,
)
from ract.trace.writer import JsonlEventWriter

RUN_ID_BYTES = b"\x05" * 16
RUN_ID = "05" * 16


def _write_run(runs_root: Path, run_id: str) -> Path:
    path = runs_root / run_id / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=RUN_ID_BYTES)
    step = b"s" * 16
    writer.emit("run.started", {"intent_id": "abc"})
    writer.emit("step.started", {"parent_snapshot": "aaa"}, step_id=step)
    writer.emit("prompt.sent", {"provider": "fake", "prompt_chars": 9})
    writer.emit("response.received", {"preview": "ok"})
    writer.emit("step.committed", {"outcome": "COMMITTED"}, step_id=step)
    writer.close()
    return path


@pytest.fixture()
def runs_root(tmp_path: Path) -> Path:
    root = tmp_path / "runs"
    _write_run(root, RUN_ID)
    return root


def _run_verb(args: list[str]) -> tuple[int, str]:
    from ract.trace.cli_trace import _trace_command

    out = io.StringIO()
    with redirect_stdout(out):
        code = _trace_command(args)
    return code, out.getvalue()


def test_replay_json_parses(runs_root: Path) -> None:
    code, text = _run_verb(["--runs-root", str(runs_root), "replay", RUN_ID, "--json"])
    assert code == 0
    document = json.loads(text)
    assert document["summary"]["events_replayed"] == 5


def test_fork_json_parses(runs_root: Path) -> None:
    code, text = _run_verb(
        [
            "--runs-root",
            str(runs_root),
            "fork",
            RUN_ID,
            "--at",
            "step:" + "73" * 16,
            "--with",
            "other",
            "--json",
        ],
    )
    assert code == 0
    assert json.loads(text)["kind"] == "fork"


def test_diff_json_parses(runs_root: Path) -> None:
    _write_run(runs_root, "11" * 16)
    code, text = _run_verb(
        ["--runs-root", str(runs_root), "diff", RUN_ID, "11" * 16, "--json"],
    )
    assert code == 0
    assert "diverged" in json.loads(text)


def test_to_test_json_parses(
    runs_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # --out stays in the folder the command runs from
    out_path = tmp_path / "test_regression.py"
    code, text = _run_verb(
        [
            "--runs-root",
            str(runs_root),
            "to-test",
            RUN_ID,
            "--out",
            str(out_path),
            "--json",
        ],
    )
    assert code == 0
    assert json.loads(text)["response_count"] == 1


def test_repair_json_parses(runs_root: Path) -> None:
    code, text = _run_verb(["--runs-root", str(runs_root), "repair", RUN_ID, "--json"])
    assert code == 0
    assert json.loads(text)["existing_event_count"] == 5


def test_verify_json_parses(runs_root: Path) -> None:
    code, text = _run_verb(["--runs-root", str(runs_root), "verify", RUN_ID, "--json"])
    assert code == 0
    assert json.loads(text)["status"] == "VALID"


def test_verify_run_json_parses(
    tmp_path: Path, runs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ract verify --run --json`` prints one JSON document."""
    from ract.verify_cli import verify_command

    repo = tmp_path / "repo"
    repo.mkdir()
    out = io.StringIO()
    with redirect_stdout(out):
        code = verify_command(
            [
                "--run",
                RUN_ID,
                "--runs-root",
                str(runs_root),
                "--repo",
                str(repo),
                "--json",
            ],
        )
    assert code == 0
    document = json.loads(out.getvalue())
    assert "valid" in document["trace"]


def test_machine_json_shortens_values_inside_the_data() -> None:
    hostile = "x" * (MACHINE_STRING_LIMIT * 4)
    text = machine_json({"note": hostile, "nested": {"deep": [hostile]}})
    document = json.loads(text)
    assert len(document["note"]) == MACHINE_STRING_LIMIT + len("...")
    assert document["note"].endswith("...")
    assert len(text.splitlines()) < 40  # the document keeps its shape


def test_machine_json_refuses_a_number_that_is_not_finite_in_words() -> None:
    with pytest.raises(MachineJSONRefused, match="not finite"):
        machine_json({"score": float("nan")})
    with pytest.raises(MachineJSONRefused, match="not finite"):
        machine_json({"score": float("inf")})


def test_machine_json_refuses_a_deep_structure_in_words() -> None:
    # A payload nested far deeper than the interpreter could walk
    # recursively is refused in words, never a RecursionError.
    value: object = {"leaf": 1}
    for _ in range(5000):
        value = {"n": [value]}
    with pytest.raises(MachineJSONRefused, match="deep"):
        machine_json(value)
