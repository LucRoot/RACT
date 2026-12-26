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
    "repeat": True,
    "reply": {"kind": "text", "content": "ready"},
}
WITH_AGENT = "agent:\n  max_steps: 3\nproject:\n  name: x\n"
BROKEN = "agent: [1, 2\n"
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


def unknown_line(reason: str) -> str:
    return (
        "The step agent loop is off because the tool check could not run "
        f"({reason}); turn it on with agent.step_tools: true in ract.yaml."
    )


UNKNOWN_LINE = unknown_line("ract.yaml could not be changed")
NO_ANSWER_LINE = unknown_line("the model did not answer")
SKIPPED_LINE = unknown_line("the health check was skipped")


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


def test_nothing_listening_leaves_the_loop_off(tmp_path: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    code, said, config = _setup(tmp_path, f"http://127.0.0.1:{port}/v1")
    assert code != 0
    assert "agent" not in config
    assert NO_ANSWER_LINE in said
    assert ON_LINE not in said
    assert _loop_lines(said) == [NO_ANSWER_LINE]


def test_the_probe_is_one_request_after_the_health_check(tmp_path: Path) -> None:
    with _server(CALLS) as server:
        _setup(tmp_path, server.base_url)
        posts = [r for r in server.requests if r.method == "POST"]
    assert len(posts) == 2
    assert not posts[0].body.get("tools")
    assert posts[1].body.get("tools")


def test_a_skipped_health_check_makes_no_probe(tmp_path: Path) -> None:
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
    assert _loop_lines(said) == [SKIPPED_LINE]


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


def test_a_probe_that_gets_no_answer_says_it_could_not_run(tmp_path: Path) -> None:
    scenario = Scenario.from_dict(
        {
            "name": "probe_cut",
            "turns": [HEALTH, {**ECHO, "reply": {"kind": "truncated", "content": "x"}}],
        }
    )
    with FakeModelServer(scenario) as server:
        code, said, config = _setup(tmp_path, server.base_url)
    assert code == 0
    assert "agent" not in config
    assert _loop_lines(said) == [unknown_line("the check got no clear answer")]


def _loop_lines(said: list[str]) -> list[str]:
    return [line for line in said if "step agent loop" in line]


def _health_scenario(health_reply: dict[str, object], echo_reply: dict[str, object]):
    return Scenario.from_dict(
        {
            "name": "health_shapes",
            "turns": [
                {**HEALTH, "reply": health_reply},
                {**ECHO, "reply": echo_reply},
            ],
        }
    )


# The health replies that show a chat server that answered something.
SPEAKS_CHAT = {
    "answered_cut": {"kind": "truncated", "content": "re"},
    "cut": {"kind": "truncated", "content": ""},
    "reasoning_only": {"kind": "text", "content": "", "reasoning": "Let me think"},
}


@pytest.mark.parametrize("shape", sorted(SPEAKS_CHAT))
def test_a_cut_health_reply_still_gets_the_tool_check_and_turns_the_loop_on(
    tmp_path: Path, shape: str
) -> None:
    scenario = _health_scenario(SPEAKS_CHAT[shape], CALLS)
    with FakeModelServer(scenario) as server:
        code, said, config = _setup(tmp_path, server.base_url)
        probes = [r for r in server.chat_requests if r.body.get("tools")]
    assert code == 0
    assert len(probes) == 1
    assert config["agent"] == {"step_tools": True}
    assert _loop_lines(said) == [ON_LINE]


@pytest.mark.parametrize("shape", sorted(SPEAKS_CHAT))
def test_a_cut_health_reply_and_a_text_probe_reply_say_off_with_the_way_on(
    tmp_path: Path, shape: str
) -> None:
    scenario = _health_scenario(SPEAKS_CHAT[shape], TEXT)
    with FakeModelServer(scenario) as server:
        code, said, config = _setup(tmp_path, server.base_url)
    assert code == 0
    assert "agent" not in config
    assert _loop_lines(said) == [OFF_LINE]


@pytest.mark.parametrize(
    "reply",
    [
        {"kind": "text", "content": ""},
        {"kind": "fault", "fault": "missing_choices"},
    ],
    ids=["empty", "not_chat"],
)
def test_an_empty_or_non_chat_health_reply_sends_no_tool_check(
    tmp_path: Path, reply: dict[str, object]
) -> None:
    scenario = _health_scenario(reply, CALLS)
    with FakeModelServer(scenario) as server:
        code, said, config = _setup(tmp_path, server.base_url)
        posts = [r for r in server.requests if r.method == "POST"]
    assert code != 0
    assert len(posts) == 1
    assert "agent" not in config
    assert _loop_lines(said) == [NO_ANSWER_LINE]


def test_exactly_one_loop_line_for_every_outcome(tmp_path: Path) -> None:
    for name, echo in (("on", CALLS), ("off", TEXT)):
        with FakeModelServer(_health_scenario(HEALTH["reply"], echo)) as server:
            (tmp_path / name).mkdir()
            _, said, _ = _setup(tmp_path / name, server.base_url)
        assert len(_loop_lines(said)) == 1, name


def test_the_tool_check_leaves_a_thinking_model_room_for_a_call(
    tmp_path: Path,
) -> None:
    with _server(CALLS) as server:
        _setup(tmp_path, server.base_url)
        probes = [r for r in server.chat_requests if r.body.get("tools")]
    assert probes[0].body.get("max_tokens", 0) >= 256
    assert probes[0].body.get("max_tokens", 0) <= 1024


def test_add_provider_makes_one_request(tmp_path: Path) -> None:
    with _server(CALLS) as server:
        _setup(tmp_path, server.base_url)
        before = len([r for r in server.requests if r.method == "POST"])
        said: list[str] = []
        io = wizard.Io(
            ask=lambda prompt: "y" if "Write it" in prompt else "",
            say=lambda line: said.append(str(line)),
            detect=lambda extra: [Server("s", server.base_url, ("fake-model",))],
            probe=lambda: PROFILE,
            environ={},
            width=lambda: 10_000,
        )
        answers = wizard.Answers(add_provider=True)
        wizard.run(tmp_path, answers=answers, interactive=True, io=io)
        after = len([r for r in server.requests if r.method == "POST"])
    config = yaml.safe_load((tmp_path / "ract.yaml").read_text(encoding="utf-8"))
    assert "local_2" in config["providers"]
    assert after - before == 1, [
        (r.path, str(r.body.get("messages"))[:90], r.body.get("max_tokens"))
        for r in server.requests
    ]
    # No tool request is sent for an added provider, and setup says so.
    assert len(_loop_lines(said)) == 1
    assert "No tool check was made" in _loop_lines(said)[0]
    assert "unchanged" in _loop_lines(said)[0]


def test_an_existing_agent_block_keeps_its_other_keys(tmp_path: Path) -> None:
    path = tmp_path / "ract.yaml"
    path.write_text(WITH_AGENT, encoding="utf-8")
    said: list[str] = []
    wizard._set_step_tools(
        path, "yes", wizard.Io(say=lambda line: said.append(str(line)))
    )
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert config["agent"] == {"max_steps": 3, "step_tools": True}
    assert config["project"] == {"name": "x"}
    assert ON_LINE in said


def test_an_unreadable_config_is_left_alone_and_the_loop_stays_off(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ract.yaml"
    path.write_text(BROKEN, encoding="utf-8")
    said: list[str] = []
    wizard._set_step_tools(
        path, "yes", wizard.Io(say=lambda line: said.append(str(line)))
    )
    assert path.read_text(encoding="utf-8") == BROKEN
    assert UNKNOWN_LINE in said
    assert ON_LINE not in said


def test_the_hint_lines_fit_forty_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--init-provider", "local"]) == 0
    out = capsys.readouterr().out.splitlines()
    start = next(i for i, line in enumerate(out) if "step agent loop" in line)
    end = next(i for i in range(start, len(out)) if "ract.yaml" in out[i])
    hint = out[start : end + 1]
    assert any("agent.step_tools: true" in line for line in hint)
    assert all(len(line) <= 40 for line in hint), hint


def _slow_scenario(delay: float) -> Scenario:
    return Scenario.from_dict(
        {
            "name": "slow_tools",
            "turns": [
                HEALTH,
                {**ECHO, "reply": {**CALLS, "first_byte_delay": delay}},
            ],
        }
    )


def test_setup_waits_longer_for_the_tool_reply_than_doctor_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.providers import capability_probe

    monkeypatch.setattr(capability_probe, "PROBE_TIMEOUT_S", 0.3)
    monkeypatch.setattr(capability_probe, "SETUP_TOOL_PROBE_TIMEOUT_S", 3.0)
    assert capability_probe.SETUP_TOOL_PROBE_TIMEOUT_S > 0.3
    with FakeModelServer(_slow_scenario(1.0)) as server:
        code, said, config = _setup(tmp_path, server.base_url)
    assert code == 0
    assert config["agent"] == {"step_tools": True}
    assert _loop_lines(said) == [ON_LINE]


def test_setup_gives_up_after_its_own_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.providers import capability_probe

    monkeypatch.setattr(capability_probe, "SETUP_TOOL_PROBE_TIMEOUT_S", 1.0)
    with FakeModelServer(_slow_scenario(4.0)) as server:
        _, said, config = _setup(tmp_path, server.base_url)
    assert "agent" not in config
    assert _loop_lines(said) == [unknown_line("the check got no clear answer")]


def test_the_doctor_probe_waits_the_provider_timeout_not_setups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.providers import capability_probe
    from ract.providers.openai_provider import OpenAICompatibleProvider

    monkeypatch.setattr(capability_probe, "SETUP_TOOL_PROBE_TIMEOUT_S", 3.0)
    with FakeModelServer(_slow_scenario(1.0)) as server:
        provider = OpenAICompatibleProvider(
            {
                "url": server.base_url,
                "model": "fake-model",
                "max_retries": 0,
                "timeout": 0.3,
            }
        )
        try:
            finding = capability_probe.probe_tool_calling(
                "p", provider, model="fake-model"
            )
        finally:
            provider.close()
    assert finding.status == "unknown"
    assert "0.3 s" in finding.detail


def test_setup_says_it_is_waiting_before_the_tool_check(tmp_path: Path) -> None:
    with _server(CALLS) as server:
        _, said, _ = _setup(tmp_path, server.base_url)
    wait = [line for line in said if "up to 2 minutes" in line]
    assert wait == ["Checking whether the model can call tools (up to 2 minutes)."]
    assert said.index(wait[0]) < said.index(ON_LINE)


def test_no_waiting_line_when_no_tool_check_is_sent(tmp_path: Path) -> None:
    scenario = _health_scenario({"kind": "text", "content": ""}, CALLS)
    with FakeModelServer(scenario) as server:
        _, said, _ = _setup(tmp_path, server.base_url)
    assert not [line for line in said if "up to 2 minutes" in line]
