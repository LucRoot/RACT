"""A file reply with no finish reason is never taken for complete (output limits).

Each test is a real ``ract -p --accept-edits`` process on the fake server whose
file reply carries an empty finish reason. A type RACT can parse must parse; a
type it cannot (markdown) is written and marked unverified.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ract.providers import model_reply
from tests.fixtures.fake_model_server import Scenario
from tests.test_headless import _ract
from tests.test_session_turn import _repo


def _plan(name: str) -> str:
    return json.dumps(
        {
            "assumption": "A file is wanted.",
            "confidence": 0.8,
            "steps": [
                {
                    "action": f"Add {name}",
                    "provider_hint": "local",
                    "expected_artifact": name,
                }
            ],
        }
    )


def _run(tmp_path: Path, fake_model_server: Any, name: str, *replies: dict[str, Any]):
    turns = [{"reply": {"kind": "text", "content": _plan(name)}}]
    turns += [{"reply": r} for r in replies]
    turns += [{"reply": {"kind": "text", "content": "Done."}}] * 3
    server = fake_model_server(Scenario.from_dict({"turns": turns}))
    ws = _repo(tmp_path, server.base_url)
    result = _ract(ws, "-p", "add it", "--accept-edits", "--output-format", "text")
    return ws, result, server


def _no_finish(content: str) -> dict[str, Any]:
    return {"kind": "text", "content": content, "finish_reason": ""}


CUT = {
    "data/x.json": '{"name": "calc", "items": [1, 2',
    "data/x.yaml": "name: calc\nitems: [1, 2\n",
    "src/x.py": 'NAME = "notes"\nVALUES = [1, 2,',
}
WHOLE = {
    "data/x.json": '{"name": "calc"}\n',
    "data/x.yaml": "name: calc\nitems: [1, 2]\n",
    "src/x.py": 'NAME = "notes"\nVALUES = [1, 2, 3]\n',
}


@pytest.mark.parametrize("name", sorted(CUT))
def test_a_cut_file_with_no_finish_reason_is_not_written(
    name: str, tmp_path: Path, fake_model_server: Any
) -> None:
    ws, result, server = _run(
        tmp_path, fake_model_server, name, _no_finish(CUT[name]), _no_finish(CUT[name])
    )
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert not (ws / name).exists()
    assert "the provider gave no finish reason and the text does not parse" in out
    assert "Nothing was written" in out


@pytest.mark.parametrize("name", sorted(WHOLE))
def test_a_complete_file_with_no_finish_reason_is_written(
    name: str, tmp_path: Path, fake_model_server: Any
) -> None:
    ws, result, _ = _run(tmp_path, fake_model_server, name, _no_finish(WHOLE[name]))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (ws / name).read_text(encoding="utf-8") == WHOLE[name]
    # A finish that is empty never proves the file whole: it is written, marked.
    assert "unverified: the provider gave no finish reason" in (
        result.stdout + result.stderr
    )


def test_a_markdown_file_with_no_finish_reason_is_written_and_marked_unverified(
    tmp_path: Path, fake_model_server: Any
) -> None:
    ws, result, _ = _run(
        tmp_path, fake_model_server, "docs/x.md", _no_finish("# Notes\n\nSome text\n")
    )
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert (ws / "docs" / "x.md").exists()
    assert "unverified: the provider gave no finish reason" in out


def test_a_markdown_file_that_stopped_is_not_marked(
    tmp_path: Path, fake_model_server: Any
) -> None:
    ws, result, _ = _run(
        tmp_path,
        fake_model_server,
        "docs/x.md",
        {"kind": "text", "content": "# Notes\n\nSome text\n", "finish_reason": "stop"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (ws / "docs" / "x.md").exists()
    assert "unverified" not in result.stdout + result.stderr


def test_another_finish_word_on_a_cut_json_is_not_written(
    tmp_path: Path, fake_model_server: Any
) -> None:
    cut = {"kind": "text", "content": CUT["data/x.json"], "finish_reason": "eos"}
    ws, result, _ = _run(tmp_path, fake_model_server, "data/x.json", cut, cut)
    assert not (ws / "data" / "x.json").exists()
    assert "finish reason was 'eos'" in result.stdout + result.stderr


def test_max_tokens_is_a_length_finish_in_the_trace_record() -> None:
    assert model_reply._finish("max_tokens") == "length"
    assert model_reply._finish("stop") == "stop"
    assert model_reply._finish("weird") == "unknown"
