"""A cut-off answer is not Done: the verdict and the exit code say so.

A plain answer that stopped at the provider's output limit ends the turn like
a failed run (outcome failed, verdict "Not done", exit 1), with the partial
answer still shown. A complete answer is unchanged.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from ract.session_turn import run_turn
from tests.fixtures.fake_model_server import Scenario
from tests.test_cut_answer_notice import ANSWER_PLAN, CUT_LINE
from tests.test_headless import _ract
from tests.test_session_turn import _collect, _repo, _request

WORDS = "the model hit its output limit; this reply is cut off"
PARTIAL = "The module does one thing and"


def _scenario(reply: dict[str, Any]) -> Scenario:
    turns = [
        {"reply": {"kind": "text", "content": ANSWER_PLAN}},
        {"reply": reply},
    ] + [{"reply": {"kind": "text", "content": "Done."}}] * 3
    return Scenario.from_dict({"turns": turns})


def _workspace(tmp_path: Path, fake_model_server: Any, reply: dict[str, Any]) -> Path:
    server = fake_model_server(_scenario(reply))
    ws = _repo(tmp_path, server.base_url)
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\nagent:\n  read_tools: false\n",
        encoding="utf-8",
    )
    return ws


def _default_workspace(
    tmp_path: Path, fake_model_server: Any, reply: dict[str, Any]
) -> Path:
    """The same, with agent.read_tools left at its default (on)."""
    server = fake_model_server(_scenario(reply))
    return _repo(tmp_path, server.base_url)


@pytest.mark.parametrize("finish", ["length", "max_tokens"])
def test_a_cut_answer_with_read_tools_on_is_not_done(
    finish: str, tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _default_workspace(
        tmp_path,
        fake_model_server,
        {"kind": "text", "content": PARTIAL, "finish_reason": finish},
    )
    result = _ract(ws, "-p", "explain it", "--output-format", "json")
    assert result.returncode == 1, result.stdout + result.stderr
    doc = json.loads(result.stdout)
    assert doc["verdict"].startswith("Not done")
    assert WORDS in doc["verdict"]
    assert PARTIAL in doc["final_text"]
    assert CUT_LINE in result.stderr + result.stdout


def test_a_cut_tool_call_turn_is_void_and_never_shown_as_an_answer(
    tmp_path: Path, fake_model_server: Any
) -> None:
    cut_call = '{"tool": "read_file", "arguments": {"path": "src/ca'
    ws = _default_workspace(
        tmp_path,
        fake_model_server,
        {"kind": "text", "content": cut_call, "finish_reason": "length"},
    )
    result = _ract(ws, "-p", "explain it", "--output-format", "json")
    # A cut reply is void: the call is not run, the model is not asked again
    # (the scripted second reply is never used), and the turn is not done.
    assert result.returncode != 0, result.stdout + result.stderr
    doc = json.loads(result.stdout)
    assert doc["verdict"] == "The turn failed."
    assert "src/ca" not in doc["final_text"]
    assert doc["final_text"] != "Done."


def test_a_complete_answer_with_read_tools_on_is_still_done(
    tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _default_workspace(
        tmp_path,
        fake_model_server,
        {"kind": "text", "content": "The module does one thing."},
    )
    result = _ract(ws, "-p", "explain it", "--output-format", "json")
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["verdict"].startswith("Done")


@pytest.mark.parametrize("finish", ["length", "max_tokens"])
def test_a_cut_answer_is_not_done_and_exits_one(
    finish: str, tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _workspace(
        tmp_path,
        fake_model_server,
        {"kind": "text", "content": PARTIAL, "finish_reason": finish},
    )
    result = _ract(ws, "-p", "explain it", "--output-format", "json")
    assert result.returncode == 1, result.stderr
    doc = json.loads(result.stdout)
    assert doc["exit_code"] == 1
    assert not doc["verdict"].startswith("Done")
    assert doc["verdict"].startswith("Not done")
    assert WORDS in doc["verdict"]
    assert PARTIAL in doc["final_text"]
    assert CUT_LINE in result.stderr + result.stdout


def test_a_cut_answer_in_text_mode_shows_the_partial_and_the_mark(
    tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _workspace(
        tmp_path, fake_model_server, {"kind": "truncated", "content": PARTIAL}
    )
    result = _ract(ws, "-p", "explain it", "--output-format", "text")
    assert result.returncode == 1, result.stderr
    assert PARTIAL in result.stdout
    assert CUT_LINE in result.stdout + result.stderr


def test_a_complete_answer_is_still_done(
    tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _workspace(
        tmp_path,
        fake_model_server,
        {"kind": "text", "content": "The module does one thing."},
    )
    result = _ract(ws, "-p", "explain it", "--output-format", "json")
    assert result.returncode == 0, result.stderr
    doc = json.loads(result.stdout)
    assert doc["exit_code"] == 0
    assert doc["verdict"].startswith("Done")
    assert WORDS not in doc["verdict"]


def test_a_cut_answer_in_the_session_turn_finishes_failed_with_the_partial(
    tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _workspace(
        tmp_path, fake_model_server, {"kind": "truncated", "content": PARTIAL}
    )
    stream, events = _collect()
    code = run_turn(
        stream, _request(ws, "explain it"), turn=1, cancel=threading.Event()
    )
    assert code == 1
    finished = next(e for e in events if e.kind == "turn.finished")
    assert finished.data["outcome"] == "failed"
    assert WORDS in finished.data["verdict"]
    shown = "".join(
        str(e.data.get("text", "")) for e in events if e.kind == "agent.text.delta"
    )
    assert PARTIAL in shown
    notices = [str(e.data.get("text", "")) for e in events if e.kind == "notice"]
    assert any(CUT_LINE in text for text in notices)
