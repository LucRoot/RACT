"""Setup and doctor judge a chat reply by one rule (field finding FT-13).

Five reply shapes come from the project's fake model server. Setup's health
check and the doctor's chat probe must agree on each one, an unknown result is
never a FAIL row, and the doctor exits non-zero only for a real failure.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ract import cli
from ract.doctor import RactDoctor
from ract.setup import wizard
from tests.fixtures.fake_model_server import Scenario

SHAPES: dict[str, dict[str, Any]] = {
    "content": {"kind": "text", "content": "ok"},
    "reasoning_only": {
        "kind": "reasoning",
        "reasoning": "Let me think.",
        "content": "",
    },
    "empty": {"kind": "text", "content": ""},
    "cut": {"kind": "truncated", "content": "", "finish_reason": "length"},
    "error_500": {"kind": "fault", "fault": "http_500"},
}
# What each shape is for both callers: the chat finding and whether setup is ok.
EXPECTED = {
    "content": ("works", True),
    "reasoning_only": ("unknown", True),
    "empty": ("failed", False),
    "cut": ("unknown", True),
    "error_500": ("failed", False),
}


def _config(tmp_path: Path, base_url: str) -> Path:
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "manager.txt").write_text("m", encoding="utf-8")
    path = tmp_path / "ract.yaml"
    path.write_text(
        "project:\n  name: demo\n"
        "manager_provider: local\nproviders:\n  local:\n    adapter: local_http\n"
        f"    url: {base_url}\n    model: fake-model\n    max_retries: 0\n"
        "prompts_dir: prompts\n",
        encoding="utf-8",
    )
    return path


def _serve(fake_model_server: Any, shape: str) -> Any:
    turn = {"reply": SHAPES[shape], "repeat": True}
    return fake_model_server(Scenario.from_dict({"name": shape, "turns": [turn]}))


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_setup_and_doctor_agree_on_each_reply_shape(
    shape: str, tmp_path: Path, fake_model_server: Any
) -> None:
    server = _serve(fake_model_server, shape)
    path = _config(tmp_path, server.base_url)
    finding, setup_ok = EXPECTED[shape]

    health = wizard.health_check(path)
    doctor = RactDoctor(path)
    doctor.diagnose(check_providers=True)
    chat = next(f for f in doctor.probes[0].findings if f.label == "chat")

    assert chat.status == finding
    assert health.ok is setup_ok


@pytest.mark.parametrize("shape", ["reasoning_only", "cut"])
def test_an_unknown_chat_is_not_a_fail_row_and_exit_code_is_zero(
    shape: str, tmp_path: Path, fake_model_server: Any, capsys: Any
) -> None:
    server = _serve(fake_model_server, shape)
    path = _config(tmp_path, server.base_url)
    code = cli._doctor_command(["--config", str(path), "--check-providers", "--json"])
    data = json.loads(capsys.readouterr().out)
    row = next(c for c in data["checks"] if c["check"].startswith("provider_cap"))
    assert row["passed"] is True
    assert "chat did not work" not in row["message"]
    assert "not in the chat format" not in row["message"]
    assert code == 0, [c for c in data["checks"] if not c["passed"]]


@pytest.mark.parametrize("shape", ["error_500", "empty"])
def test_a_real_failure_is_a_fail_row_and_exit_code_is_one(
    shape: str, tmp_path: Path, fake_model_server: Any, capsys: Any
) -> None:
    server = _serve(fake_model_server, shape)
    path = _config(tmp_path, server.base_url)
    code = cli._doctor_command(["--config", str(path), "--check-providers", "--json"])
    data = json.loads(capsys.readouterr().out)
    row = next(c for c in data["checks"] if c["check"].startswith("provider_cap"))
    assert row["passed"] is False
    assert code == 1


def test_a_reasoning_only_reply_says_what_was_seen() -> None:
    from ract.providers.model_reply import judge_chat_reply

    reply = {
        "choices": [
            {
                "message": {"content": "", "reasoning_content": "hmm"},
                "finish_reason": "stop",
            }
        ]
    }
    judged = judge_chat_reply(reply)
    assert judged.verdict == "reasoning_only"
    assert judged.detail == (
        "the reply had reasoning text only and no answer within the check's "
        "small token limit"
    )
    other = {"choices": [{"message": {"content": None, "reasoning": "hmm"}}]}
    assert judge_chat_reply(other).verdict == "reasoning_only"


def test_the_judge_names_each_other_shape() -> None:
    from ract.providers.model_reply import judge_chat_reply

    def reply(content: Any, finish: str) -> dict[str, Any]:
        return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}

    assert judge_chat_reply(reply("ok", "stop")).verdict == "answered"
    assert judge_chat_reply(reply("o", "length")).verdict == "answered_cut"
    assert judge_chat_reply(reply("", "length")).verdict == "cut"
    assert judge_chat_reply(reply("", "stop")).verdict == "empty"
    assert judge_chat_reply({"choices": []}).verdict == "not_chat"
    assert judge_chat_reply("x").verdict == "not_chat"


def test_setup_and_probe_use_the_one_judge() -> None:
    import inspect

    from ract.providers import capability_probe

    assert "judge_chat_reply" in inspect.getsource(wizard)
    assert "judge_chat_reply" in inspect.getsource(capability_probe)


@pytest.mark.parametrize(
    ("shape", "asked"),
    [("content", 1), ("reasoning_only", 0), ("cut", 0), ("empty", 0), ("error_500", 0)],
)
def test_setup_runs_the_tool_check_only_after_an_answer(
    shape: str,
    asked: int,
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        wizard, "_tool_check", lambda *a, **k: calls.append("x") or "yes"
    )
    path = _config(tmp_path, _serve(fake_model_server, shape).base_url)
    wizard.health_check(path, probe_tools=True)
    assert len(calls) == asked


def test_setup_words_each_unsure_shape_as_it_was_seen(
    tmp_path: Path, fake_model_server: Any
) -> None:
    said = {}
    for shape in ("reasoning_only", "cut", "empty"):
        path = _config(tmp_path / shape, _serve(fake_model_server, shape).base_url)
        said[shape] = wizard.health_check(path).detail
    assert "reasoning text only" in said["reasoning_only"]
    assert "answered but cut" not in said["reasoning_only"]
    assert "answered but cut" in said["cut"]
    assert "no text and no reasoning" in said["empty"]
    assert "check that the model name is right" in said["empty"]
