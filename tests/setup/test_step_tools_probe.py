"""Setup turns the step agent loop on when the model can call tools.

After the health check succeeds, setup sends the tool-calling probe once. A
model that answers with a tool call gets `agent.step_tools: true` in ract.yaml;
any other outcome leaves the loop off and says how to turn it on. The fake
model server plays the model; no real request is made.
"""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path

import pytest
import yaml

from ract import cli
from ract.setup import host_probe, wizard
from ract.setup.local_probe import Server
from tests.fixtures.fake_model_server import FakeModelServer, Scenario

PROFILE = host_probe.HostProfile(
    "Linux",
    "x86_64",
    "3.11.9",
    8,
    16 * host_probe.GB,
    12 * host_probe.GB,
    50 * host_probe.GB,
    "2.45.0",
    None,
)
HEALTH = {
    "match": {"last_message": "(?i)single word"},
    "reply": {"kind": "text", "content": "ready"},
}
ECHO = {"match": {"last_message": "(?i)echo tool"}}
CALLS = {"kind": "tool_calls", "calls": [{"name": "echo", "arguments": {"text": "hi"}}]}
TEXT = {"kind": "text", "content": "I will not call anything."}

ON_LINE = (
    "The model can call tools, so the step agent loop is on (agent.step_tools: true)."
)
OFF_LINE = (
    "The model did not call a tool, so the step agent loop is off; turn it on "
    "with agent.step_tools: true in ract.yaml."
)
UNKNOWN_LINE = (
    "The step agent loop is off because the tool check could not run; turn it "
    "on with agent.step_tools: true in ract.yaml."
)


def _server(echo_reply: dict[str, object]) -> FakeModelServer:
    scenario = Scenario.from_dict(
        {
            "name": "step_tools_probe",
            "turns": [HEALTH, {**ECHO, "reply": echo_reply}],
        }
    )
    return FakeModelServer(scenario)


def _setup(tmp_path: Path, url: str) -> tuple[int, list[str], dict[str, object]]:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    said: list[str] = []
    io = wizard.Io(
        ask=lambda prompt: "",
        say=lambda line: said.append(str(line)),
        detect=lambda extra: [Server("llama.cpp server", url, ("fake-model",))],
        probe=lambda: PROFILE,
        environ={},
        width=lambda: 10_000,
    )
    code = wizard.run(tmp_path, interactive=True, io=io)
    config = yaml.safe_load((tmp_path / "ract.yaml").read_text(encoding="utf-8"))
    return code, said, config


def test_a_model_that_calls_a_tool_turns_the_loop_on(tmp_path: Path) -> None:
    with _server(CALLS) as server:
        code, said, config = _setup(tmp_path, server.base_url)
        probes = [r for r in server.chat_requests if r.body.get("tools")]
    assert code == 0
    assert config["agent"] == {"step_tools": True}
    assert ON_LINE in said
    assert len(probes) == 1


def test_a_model_that_answers_with_text_leaves_the_loop_off(tmp_path: Path) -> None:
    with _server(TEXT) as server:
        code, said, config = _setup(tmp_path, server.base_url)
        probes = [r for r in server.chat_requests if r.body.get("tools")]
    assert code == 0
    assert "agent" not in config
    assert OFF_LINE in said
    assert len(probes) == 1


def test_nothing_listening_leaves_the_loop_off_and_says_how(tmp_path: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    code, said, config = _setup(tmp_path, f"http://127.0.0.1:{port}/v1")
    assert code != 0
    assert "agent" not in config
    assert UNKNOWN_LINE in said
    assert ON_LINE not in said


def test_the_probe_is_one_request_after_the_health_check(tmp_path: Path) -> None:
    with _server(CALLS) as server:
        _setup(tmp_path, server.base_url)
        posts = [r for r in server.requests if r.method == "POST"]
    assert len(posts) == 2
    assert not posts[0].body.get("tools")
    assert posts[1].body.get("tools")


def test_a_skipped_health_check_makes_no_probe_and_says_how(tmp_path: Path) -> None:
    answers = wizard.Answers(check=False)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    said: list[str] = []
    with _server(CALLS) as server:
        io = wizard.Io(
            ask=lambda prompt: "",
            say=lambda line: said.append(str(line)),
            detect=lambda extra: [Server("s", server.base_url, ("fake-model",))],
            probe=lambda: PROFILE,
            environ={},
            width=lambda: 10_000,
        )
        wizard.run(tmp_path, answers=answers, interactive=True, io=io)
        assert server.requests == [] or not [
            r for r in server.requests if r.method == "POST"
        ]
    assert UNKNOWN_LINE in said


def test_init_provider_prints_how_to_turn_the_loop_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--init-provider", "local"]) == 0
    out = capsys.readouterr().out
    assert "agent.step_tools: true" in out
    config = yaml.safe_load((tmp_path / "ract.yaml").read_text(encoding="utf-8"))
    assert "agent" not in config


def test_config_init_provider_prints_the_same_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["config", "init-provider", "local"]) == 0
    assert "agent.step_tools: true" in capsys.readouterr().out
