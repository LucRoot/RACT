"""A cloud model id the provider does not know, and the models-list offer.

Setup talks to the project's fake model server on loopback. The key is a
throwaway value and nothing leaves the machine.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from ract.setup import wizard
from tests.fixtures.fake_model_server import FakeModelServer, Scenario

KEY = "sk-throwaway-" + "M" * 32
NEXT_STEP = "run `ract setup --reconfigure` or edit `model:` in ract.yaml"
OK_TURN = {"reply": {"kind": "text", "content": "ready"}, "repeat": True}
MISSING_TURN = {
    "reply": {"kind": "fault", "fault": "http_404_model"},
    "repeat": True,
}


def _server(
    fake_model_server: Any, turn: dict[str, Any], models: list[str]
) -> FakeModelServer:
    data = {"name": "unknown_model", "models": models, "turns": [turn]}
    return fake_model_server(Scenario.from_dict(data))


def _setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server: FakeModelServer,
    preset: str,
    replies: list[str],
    *,
    interactive: bool,
) -> tuple[int, str, list[str]]:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    variable = wizard._ENV_VARS[preset]
    host = server.base_url.split("//", 1)[1].split("/", 1)[0]
    monkeypatch.setenv("RACT_PRESET_BASE_URL", f"{preset}={server.base_url}")
    monkeypatch.setenv("RACT_KEY_HOSTS", f"{variable}={host}")
    monkeypatch.setenv(variable, KEY)
    said: list[str] = []
    asked: list[str] = []
    pick = str(sorted(wizard._ENV_VARS).index(preset) + 1)
    queue = ([pick] if interactive else []) + list(replies)

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return queue.pop(0) if queue else ""

    io = wizard.Io(
        ask=ask,
        say=lambda line: said.append(str(line)),
        environ={variable: KEY},
        width=lambda: 10_000,
    )
    answers = wizard.Answers(provider="cloud", cloud_preset=preset)
    code = wizard.run(tmp_path, answers=answers, interactive=interactive, io=io)
    return code, "\n".join(said), asked


def _model(tmp_path: Path, preset: str) -> str:
    config = yaml.safe_load((tmp_path / "ract.yaml").read_text(encoding="utf-8"))
    return str(config["providers"][preset]["model"])


def _lists(server: FakeModelServer) -> int:
    return len([r for r in server.requests if r.method == "GET"])


# ------------------------------------------------ the provider says 404


def test_an_unknown_model_gets_a_plain_message_and_keeps_exit_6(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_model_server: Any
) -> None:
    server = _server(fake_model_server, MISSING_TURN, ["other-model"])

    code, text, _ = _setup(
        tmp_path, monkeypatch, server, "openai", [], interactive=False
    )

    assert code == 6
    assert "the provider does not know the model `gpt-4o-mini`" in text
    assert f"hint: {NEXT_STEP}" in text
    assert "HTTP 404" not in text and "model_not_found" not in text
    assert KEY not in text
    assert _model(tmp_path, "openai") == "gpt-4o-mini"  # kept as written


@pytest.mark.parametrize(
    ("status_text", "named", "expected"),
    [
        ("HTTP 404: {'error': {'code': 'model_not_found'}}", "m1", True),
        ("HTTP 404: {'error': {'type': 'not_found_error'}}", "m1", True),
        ("HTTP 400: model `m1` is not supported", "m1", True),
        ("HTTP 400: the request body is not valid", "m1", False),
        ("HTTP 404: no route /v1/chat/completions", "m1", False),
        ("HTTP 401: invalid key", "m1", False),
        ("HTTP 503: model m1 is loading", "m1", False),
    ],
)
def test_which_errors_mean_the_model_is_unknown(
    status_text: str, named: str, expected: bool
) -> None:
    from ract.setup import model_check

    assert model_check.is_unknown_model(status_text, named) is expected


# ------------------------------------------------ the models-list offer


def test_headless_prints_the_suggestion_and_keeps_the_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_model_server: Any
) -> None:
    listed = ["claude-sonnet-6", "claude-opus-6", "claude-haiku-6"]
    server = _server(fake_model_server, OK_TURN, listed)

    code, text, asked = _setup(
        tmp_path, monkeypatch, server, "anthropic", [], interactive=False
    )

    assert code == 0
    assert "the provider's list does not include `claude-sonnet-5-5`" in text
    assert "nearest listed id: `claude-sonnet-6`" in text
    assert "ract.yaml keeps `claude-sonnet-5-5`" in text
    assert asked == []
    assert _model(tmp_path, "anthropic") == "claude-sonnet-5-5"
    assert _lists(server) == 1


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("y", "claude-sonnet-6"),
        ("", "claude-sonnet-5-5"),
        ("n", "claude-sonnet-5-5"),
    ],
)
def test_a_terminal_changes_the_model_only_on_a_yes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_model_server: Any,
    reply: str,
    expected: str,
) -> None:
    listed = ["claude-sonnet-6", "claude-opus-6", "claude-haiku-6"]
    server = _server(fake_model_server, OK_TURN, listed)

    code, text, asked = _setup(
        tmp_path, monkeypatch, server, "anthropic", [reply], interactive=True
    )

    assert code == 0
    assert "`claude-sonnet-6`" in asked[-1], asked
    assert _model(tmp_path, "anthropic") == expected, asked
    assert ("changed model to `claude-sonnet-6`" in text) == (reply == "y")
    assert _lists(server) == 1


def test_a_default_that_is_listed_says_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_model_server: Any
) -> None:
    server = _server(
        fake_model_server, OK_TURN, ["claude-sonnet-5-5", "claude-haiku-6"]
    )

    code, text, _ = _setup(
        tmp_path, monkeypatch, server, "anthropic", [], interactive=False
    )

    assert code == 0
    assert "does not include" not in text and "nearest" not in text
    assert _lists(server) == 1


def test_no_key_means_no_models_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_model_server: Any
) -> None:
    server = _server(fake_model_server, OK_TURN, ["claude-sonnet-6"])
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.setenv("RACT_PRESET_BASE_URL", f"anthropic={server.base_url}")
    io = wizard.Io(
        ask=lambda prompt: "",
        say=lambda line: None,
        environ={},
        width=lambda: 10_000,
    )
    answers = wizard.Answers(provider="cloud", cloud_preset="anthropic")

    assert wizard.run(tmp_path, answers=answers, interactive=False, io=io) == 0
    assert server.requests == []


def test_a_models_list_that_fails_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_model_server: Any
) -> None:
    server = _server(fake_model_server, OK_TURN, [])
    server.scenario.models = []
    monkeypatch.setattr(
        "ract.setup.model_check.list_ids", lambda settings: None, raising=True
    )

    code, text, _ = _setup(
        tmp_path, monkeypatch, server, "anthropic", [], interactive=False
    )

    assert code == 0
    assert "nearest" not in text
    assert _model(tmp_path, "anthropic") == "claude-sonnet-5-5"
