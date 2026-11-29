"""The guard around the kept-body check catches every exception (V7-11).

A kept body's file is untrusted: a body file of 5000 ``[`` must give a
refusal in words for that body in ``ract verify --run``, never a
traceback, and the other findings survive.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ract import redaction
from ract.trace import run_trace, sink
from ract.trace.model_record import load_body, verify_kept_bodies

RUN = "ab" * 16


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    sink.clear_writer()
    yield
    sink.clear_writer()
    redaction.clear_known()


def _trace_with_kept_request(tmp_path: Path, *, body_digest: str) -> Path:
    """A run trace whose model.request says a body was kept, plus the folder."""
    with run_trace.run_trace(tmp_path / "repo", RUN) as writer:
        sink.emit(
            "model.request",
            {
                "provider": "fake",
                "model": "m",
                "adapter": {"name": "Fake", "version": "1"},
                "request_digest": "1" * 64,
                "context_digest": "2" * 64,
                "tool_schema_digest": None,
                "purpose": "completion",
                "attempt": 1,
                "body_kept": True,
                "body_ref": "a" * 64 + ".json",
                "body_reason": None,
                "body_digest": body_digest,
            },
        )
        return writer.path


def _write_body(name: str, text: str) -> None:
    from ract.trace.run_trace import prompts_root

    folder = prompts_root() / RUN
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")


def test_a_hostile_body_file_is_a_refusal_for_that_body(tmp_path: Path) -> None:
    path = _trace_with_kept_request(tmp_path, body_digest="3" * 64)
    _write_body("a" * 64 + ".json", "[" * 5000)
    problems = verify_kept_bodies(path)
    assert len(problems) == 1
    assert "a" * 64 in problems[0]
    assert "refused" in problems[0] or "unreadable" in problems[0]


def test_a_body_that_does_not_match_is_still_reported(tmp_path: Path) -> None:
    path = _trace_with_kept_request(tmp_path, body_digest="3" * 64)
    record = {
        "schema": "ract.prompt_body/1",
        "request_digest": "1" * 64,
        "redacted": False,
        "body": "hello",
    }
    _write_body("a" * 64 + ".json", json.dumps(record))
    problems = verify_kept_bodies(path)
    assert problems == [f"{'a' * 64}.json: does not match the body digest in the trace"]


def test_load_body_refuses_garbage_in_words(tmp_path: Path) -> None:
    _write_body("b" * 64 + ".json", "[" * 5000)
    with pytest.raises(ValueError, match="refused|parse"):
        load_body(RUN, "b" * 64 + ".json")


def test_verify_run_reports_the_hostile_body_without_a_traceback(
    tmp_path: Path,
) -> None:
    from ract.verify_cli import VerifyReport, verify_run

    path = _trace_with_kept_request(tmp_path, body_digest="3" * 64)
    _write_body("a" * 64 + ".json", "[" * 5000)
    report = VerifyReport()
    from ract.trace.run_trace import repository_folder

    repo = tmp_path / "repo"
    repo.mkdir()
    # The trace lives in the state folder under this repository's key.
    state_trace = repository_folder(repo) / RUN / "events.jsonl"
    state_trace.parent.mkdir(parents=True, exist_ok=True)
    state_trace.write_bytes(path.read_bytes())
    from ract.trace.run_trace import runs_root as _runs_root

    had = verify_run(repo, RUN, _runs_root(), report)
    assert had is True
    assert report.trace_failed is True
    # The body is named by its request, never by its file name (a digest).
    assert "request 1: its kept body could not be read" in report.trace_line
    assert "a" * 64 not in report.trace_line
    rendered = report.render()
    assert "a" * 16 not in rendered
    assert "Traceback" not in rendered
