"""A plain answer cut off at the provider's output limit says so (output limits).

The helper is tested alone, and one process test runs an answer step on the
fake server.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ract import turn_context
from ract.executor.steps import Executor
from ract.manager import Step
from ract.providers.router import ProviderRouter
from tests.fixtures.fake_model_server import Scenario
from tests.test_headless import _ract
from tests.test_session_turn import _repo

CUT_LINE = "the model hit its output limit; this reply is cut off"


def _notices(raw: dict[str, Any], step: Step, tmp_path: Path) -> list[str]:
    seen: list[tuple[str, dict[str, Any]]] = []
    turn_context.bind(None, lambda kind, data: seen.append((kind, data)))
    try:
        Executor(router=ProviderRouter({}), project_dir=tmp_path)._note_cut_answer(
            raw, step, 1
        )
    finally:
        turn_context.bind(None, None)
    return [str(d["text"]) for k, d in seen if k == "notice"]


def _reply(finish: str | None) -> dict[str, Any]:
    choice: dict[str, Any] = {"message": {"content": "The answer starts"}}
    if finish is not None:
        choice["finish_reason"] = finish
    return {"choices": [choice]}


@pytest.mark.parametrize("finish", ["length", "max_tokens"])
def test_a_length_finish_shows_the_cut_line(finish: str, tmp_path: Path) -> None:
    step = Step(action="explain", provider_hint="", expected_artifact="")
    lines = _notices(_reply(finish), step, tmp_path)
    assert len(lines) == 1 and CUT_LINE in lines[0]
    assert "set max_tokens in that provider's block in ract.yaml" in lines[0]


@pytest.mark.parametrize("finish", ["stop", None, ""])
def test_a_stop_finish_shows_no_line(finish: str | None, tmp_path: Path) -> None:
    step = Step(action="explain", provider_hint="", expected_artifact="")
    assert _notices(_reply(finish), step, tmp_path) == []


def test_a_file_step_is_not_judged_here(tmp_path: Path) -> None:
    step = Step(action="write", provider_hint="", expected_artifact="a.py")
    assert _notices(_reply("length"), step, tmp_path) == []


ANSWER_PLAN = json.dumps(
    {
        "assumption": "A question.",
        "confidence": 0.8,
        "steps": [
            {
                "action": "Explain the module",
                "provider_hint": "local",
                "expected_artifact": "",
            }
        ],
    }
)


def _run(tmp_path: Path, fake_model_server: Any, reply: dict[str, Any]):
    turns = [
        {"reply": {"kind": "text", "content": ANSWER_PLAN}},
        {"reply": reply},
    ] + [{"reply": {"kind": "text", "content": "Done."}}] * 3
    server = fake_model_server(Scenario.from_dict({"turns": turns}))
    ws = _repo(tmp_path, server.base_url)
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\nagent:\n  read_tools: false\n",
        encoding="utf-8",
    )
    return _ract(ws, "-p", "explain it", "--output-format", "text")


def test_an_answer_step_cut_at_the_limit_says_so(
    tmp_path: Path, fake_model_server: Any
) -> None:
    result = _run(
        tmp_path,
        fake_model_server,
        {"kind": "truncated", "content": "The module does one thing and"},
    )
    assert CUT_LINE in result.stdout + result.stderr


def test_an_answer_step_that_stopped_says_nothing(
    tmp_path: Path, fake_model_server: Any
) -> None:
    result = _run(
        tmp_path,
        fake_model_server,
        {"kind": "text", "content": "The module does one thing."},
    )
    assert CUT_LINE not in result.stdout + result.stderr
