"""Setup and doctor judge a chat reply by one rule.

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


def test_the_judge_names_each_other_shape() -> None:
    from ract.providers.model_reply import judge_chat_reply

    def reply(content: Any, finish: str) -> dict[str, Any]:
        return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}

    assert judge_chat_reply(reply("ok", "stop")).verdict == "answered"
    assert judge_chat_reply(reply("o", "length")).verdict == "answered_cut"
    assert judge_chat_reply(reply("", "length")).verdict == "cut"
    assert judge_chat_reply(reply("", "stop")).verdict == "empty"
    assert judge_chat_reply("x").verdict == "not_chat"


def test_setup_and_probe_use_the_one_judge() -> None:
    import inspect

    from ract.providers import capability_probe

    assert "judge_chat_reply" in inspect.getsource(wizard)
    assert "judge_chat_reply" in inspect.getsource(capability_probe)


@pytest.mark.parametrize(
    ("shape", "asked"),
    [("content", 1), ("reasoning_only", 1), ("cut", 1), ("empty", 0), ("error_500", 0)],
)
def test_setup_runs_the_tool_check_after_any_reply_that_speaks_chat(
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
    assert (
        "the model replied, but its reply had reasoning text only"
        in said["reasoning_only"]
    )
    assert "the model answered" not in said["reasoning_only"]
    assert "the model replied, but the reply was cut off before any text" in said["cut"]
    assert "the model answered" not in said["cut"]
    assert "no text and no reasoning" in said["empty"]
    assert "check that the model name is right" in said["empty"]


def _msg(message: Any, finish: Any = "stop") -> dict[str, Any]:
    return {"choices": [{"message": message, "finish_reason": finish}]}


def _deep(depth: int) -> Any:
    node: Any = []
    for _ in range(depth):
        node = [node]
    return node


_CALL = {"id": "c", "type": "function", "function": {"name": "echo", "arguments": "{}"}}
BODIES: list[tuple[str, Any, str]] = [
    ("string content", _msg({"content": "ok"}), "answered"),
    ("string content cut", _msg({"content": "o"}, "length"), "answered_cut"),
    ("list content", _msg({"content": [{"type": "text", "text": "ok"}]}), "empty"),
    ("null content", _msg({"content": None}), "empty"),
    ("blank content", _msg({"content": "  \n "}), "empty"),
    ("null content cut", _msg({"content": None}, "length"), "cut"),
    (
        "reasoning_content",
        _msg({"content": "", "reasoning_content": "hm"}),
        "reasoning_only",
    ),
    ("extra reasoning key", _msg({"content": "", "reasoning": "hm"}), "empty"),
    (
        "tool calls only",
        _msg({"content": None, "tool_calls": [_CALL]}, "tool_calls"),
        "answered",
    ),
    ("max_tokens finish", _msg({"content": ""}, "max_tokens"), "cut"),
    ("choices missing", {}, "empty"),
    ("choices None", {"choices": None}, "empty"),
    ("choices empty", {"choices": []}, "empty"),
    ("choices not a list", {"choices": "x"}, "not_chat"),
    ("choice not a mapping", {"choices": ["x"]}, "empty"),
    ("message missing", {"choices": [{"finish_reason": "stop"}]}, "empty"),
    ("message not a mapping", _msg("hello"), "empty"),
    ("tool_calls not a list", _msg({"content": "", "tool_calls": 5}), "not_chat"),
    ("finish not text", _msg({"content": ""}, 7), "empty"),
    ("body not a mapping", "x", "not_chat"),
    ("body None", None, "not_chat"),
    ("NaN in the body", {**_msg({"content": "ok"}), "x": float("nan")}, "not_chat"),
    (
        "Infinity in the body",
        {**_msg({"content": "ok"}), "x": float("inf")},
        "not_chat",
    ),
    (
        "NaN in usage",
        {**_msg({"content": "ok"}), "usage": {"prompt_tokens": float("nan")}},
        "not_chat",
    ),
    ("lone surrogate content", _msg({"content": "\ud800"}), "not_chat"),
    ("deeply nested body", {**_msg({"content": "ok"}), "x": _deep(5000)}, "not_chat"),
]


@pytest.mark.parametrize(
    ("name", "body", "verdict"), BODIES, ids=[b[0] for b in BODIES]
)
def test_the_judge_follows_what_the_run_path_reads(
    name: str, body: Any, verdict: str
) -> None:
    from ract.providers.model_reply import ModelReplyError, judge_chat_reply, normalize

    judged = judge_chat_reply(body)
    assert judged.verdict == verdict, name
    try:
        reply = normalize(body)
    except (ModelReplyError, AttributeError, ValueError, TypeError, RecursionError):
        assert judged.verdict == "not_chat"
        return
    if judged.verdict in ("answered", "answered_cut"):
        assert reply.text.strip() or reply.tool_calls
    else:
        assert not reply.text.strip() and not reply.tool_calls
    if judged.verdict == "reasoning_only":
        assert reply.reasoning_text.strip()


UNREADABLE = (
    b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}],"x":NaN}'
)


def test_setup_says_not_chat_for_an_unreadable_body_and_does_not_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from ract.providers.local_http_provider import LocalHttpProvider
    from ract.rooted import Rooted

    body = json.loads(UNREADABLE)
    monkeypatch.setattr(
        LocalHttpProvider,
        "complete",
        lambda self, messages, **kw: Rooted(value=body, assumption="a", confidence=1.0),
    )
    path = _config(tmp_path, "http://127.0.0.1:9/v1")
    health = wizard.health_check(path, probe_tools=True)
    assert health.ok is False
    assert "not in the chat format" in health.detail
    assert "[model_reply]" in capsys.readouterr().out


def test_doctor_says_not_chat_for_an_unreadable_body() -> None:
    import httpx

    from ract.providers.capability_probe import probe_provider
    from tests.test_capability_probe import MODEL, URL, _provider

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=UNREADABLE)

    probe = probe_provider("local", _provider(handler), url=URL, model=MODEL)
    chat = next(f for f in probe.findings if f.label == "chat")
    assert chat.status == "failed"
    assert chat.detail == "the server answered but not in the chat format"
    assert "must serve the OpenAI chat format" in chat.next_step


def test_setup_words_a_cut_reply_with_text_as_an_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.providers.local_http_provider import LocalHttpProvider
    from ract.rooted import Rooted

    body = _msg({"content": "re"}, "length")
    monkeypatch.setattr(
        LocalHttpProvider,
        "complete",
        lambda self, messages, **kw: Rooted(value=body, assumption="a", confidence=1.0),
    )
    health = wizard.health_check(_config(tmp_path, "http://127.0.0.1:9/v1"))
    assert health.ok
    assert health.detail == (
        "the model replied, but the reply was cut at this check's 8 token limit"
    )
