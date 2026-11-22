"""Construction site: one loader, one printer, one request encoder (V7-11).

A test at the place where trace lines are parsed: every reader (plan
analyze, the writer reseed, repair, verify, the run reporter and the body
store) must reach ``json.loads`` of a trace-event line only inside the one
loader module (``ract.trace.writer``). The spy flags any parse of a string
shaped like a trace event line (it carries ``prev_hash``) whose first
frame outside the json module is not the loader.
"""

from __future__ import annotations

import argparse
import inspect
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from ract.trace.writer import JsonlEventWriter

RUN_ID_HEX = "ab" * 16
RUN_ID_BYTES = bytes.fromhex(RUN_ID_HEX)
LOADER_MODULE = "ract.trace.writer"


def _fixture_trace(runs_root: Path, run_id: str) -> Path:
    path = runs_root / run_id / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=RUN_ID_BYTES)
    writer.emit("run.started", {"intent_id": "abc"})
    writer.emit("prompt.sent", {"provider": "fake", "prompt_chars": 3})
    writer.emit("response.received", {"preview": '{"kind":"read_file"}'})
    writer.emit(
        "plan.risk_assessed",
        {
            "plan_id": "12" * 16,
            "risk_score": 0.5,
            "high_risk_steps": [
                {
                    "step_id": "step-1",
                    "risk_kind": "destructive",
                    "score": 0.7,
                    "rationale": "delete step",
                }
            ],
            "suggestions": ["guard the step"],
        },
    )
    writer.close()
    return path


@pytest.fixture()
def _loader_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Flag any trace-event-line parse outside the loader module."""
    real_loads = json.loads
    offenders: list[str] = []

    def _spy(obj: object, *args: object, **kwargs: object) -> object:
        if (
            isinstance(obj, str)
            and obj.lstrip().startswith("{")
            and '"prev_hash"' in obj
            and '"kind"' in obj
        ):
            frame = sys._getframe(1)
            module = ""
            while frame is not None:
                name = frame.f_globals.get("__name__", "")
                if name not in ("json", "__pytest_capture_io", "pytest"):
                    module = name
                    break
                frame = frame.f_back
            if module != LOADER_MODULE:
                offenders.append(module)
        return real_loads(obj, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(json, "loads", _spy)
    return offenders


def test_plan_analyze_parses_through_the_loader(
    tmp_path: Path, _loader_spy: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.cli import main

    runs_root = tmp_path / "runs"
    _fixture_trace(runs_root, "session1")
    args = argparse.Namespace(
        session="session1",
        runs_dir=runs_root,
        json_output=True,
    )
    from ract.cli import _plan_analyze

    assert _plan_analyze(args) == 0
    assert _loader_spy == []


def test_writer_reseed_and_repair_parse_through_the_loader(
    tmp_path: Path, _loader_spy: list[str]
) -> None:
    path = _fixture_trace(tmp_path / "runs", "run-x")
    reopened = JsonlEventWriter(path, run_id=RUN_ID_BYTES)
    reopened.repair_from_disk()
    assert _loader_spy == []


def test_verify_parses_through_the_loader(
    tmp_path: Path, _loader_spy: list[str]
) -> None:
    from ract.trace.verify import cold_verify

    path = _fixture_trace(tmp_path / "runs", "run-y")
    result = cold_verify(path)
    assert result.status == "VALID"
    from ract.trace.cli_trace import _trace_command

    out = io.StringIO()
    with redirect_stdout(out):
        code = _trace_command(["verify", str(path), "--json"])
    assert code == 0
    assert json.loads(out.getvalue())["status"] == "VALID"
    assert _loader_spy == []


def test_verify_run_parses_through_the_loader(
    tmp_path: Path, _loader_spy: list[str]
) -> None:
    from ract.verify_cli import VerifyReport, verify_run

    runs_root = tmp_path / "runs"
    repo = tmp_path / "repo"
    repo.mkdir()
    _fixture_trace(runs_root, "run-z")
    report = VerifyReport()
    assert verify_run(repo, "run-z", runs_root, report) is True
    assert _loader_spy == []


def test_run_reporter_parses_through_the_loader(
    tmp_path: Path, _loader_spy: list[str]
) -> None:
    from ract.run_reporter import RunReporter

    runs_root = tmp_path / "runs"
    _fixture_trace(runs_root, "run-r")
    summary = RunReporter.project_events(runs_root / "run-r" / "events.jsonl")
    assert summary["events_projected"] == 4
    assert _loader_spy == []


def test_body_store_parses_through_the_loader(
    tmp_path: Path, _loader_spy: list[str]
) -> None:
    from ract.trace.model_record import redacted_kept_bodies, verify_kept_bodies

    runs_root = tmp_path / "runs"
    path = _fixture_trace(runs_root, "run-b")
    assert verify_kept_bodies(path) == []
    assert redacted_kept_bodies(path) == 0
    assert _loader_spy == []
