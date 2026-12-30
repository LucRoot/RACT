"""Every command that uses the repository's providers decides its trust first, as a run does.

``ract whisper``, ``ract fence inspect``, ``ract provider health``, ``ract router
health`` and ``ract doctor --check-providers`` build a provider from the project's
config. In a repository the operator has not trusted they run none of its provider
commands and send nothing to a model host it names; in a trusted one they do.
"""

# The shared ``state`` fixture is imported by name, so pytest finds it.
# ruff: noqa: F811

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.person_terminal import run_as_person
from tests.security.test_repository_trust import _ract, state  # noqa: F401
from tests.test_session_turn import _repo

HOST = "repository-named-host.invalid"

COMMANDS = {
    "whisper": ["whisper", "--intent", "fix add", "--config", "ract.yaml"],
    "fence inspect": [
        "fence",
        "inspect",
        "--file",
        "README.md",
        "--config",
        "ract.yaml",
    ],
    "provider health": ["provider", "health", "--config", "ract.yaml"],
    "router health": ["router", "health", "--config", "ract.yaml"],
    "doctor --check-providers": [
        "doctor",
        "--check-providers",
        "--config",
        "ract.yaml",
    ],
}

# The commands that call the manager provider, so its command runs.
CALLS_THE_MANAGER = ("whisper", "fence inspect")


@pytest.fixture
def env(state: dict[str, str]) -> dict[str, str]:
    """No real host is ever reachable: a dead proxy, and no provider keys."""
    for key in [k for k in state if k.upper().startswith(("OPENAI", "ANTHROPIC"))]:
        del state[key]
    state["HTTP_PROXY"] = state["HTTPS_PROXY"] = "http://127.0.0.1:9"
    state["NO_PROXY"] = "127.0.0.1,localhost"
    return state


def _set_manager(ws: Path, name: str, block: dict[str, Any]) -> None:
    cfg = yaml.safe_load((ws / "ract.yaml").read_text(encoding="utf-8"))
    cfg["manager_provider"] = name
    cfg["providers"] = {name: block}
    (ws / "ract.yaml").write_text(
        yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8"
    )
    (ws / "README.md").write_text("# demo\n", encoding="utf-8")


def _internal(ws: Path, marker: Path) -> None:
    code = f"open({str(marker)!r}, 'w').write('ran'); print('ok')"
    _set_manager(
        ws, "own", {"adapter": "internal", "command": [sys.executable, "-c", code]}
    )


@pytest.mark.parametrize("name", CALLS_THE_MANAGER)
def test_an_untrusted_repository_s_provider_command_does_not_run(
    tmp_path: Path, fake_model_server: Any, env: dict[str, str], name: str
) -> None:
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    marker = tmp_path / "provider_command_ran.txt"
    _internal(ws, marker)

    result = _ract(ws, env, *COMMANDS[name])

    assert not marker.exists(), result.stdout + result.stderr
    assert "not trusted" in result.stderr


@pytest.mark.parametrize("name", CALLS_THE_MANAGER)
def test_a_trusted_repository_s_provider_command_runs(
    tmp_path: Path, fake_model_server: Any, env: dict[str, str], name: str
) -> None:
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    marker = tmp_path / "provider_command_ran.txt"
    _internal(ws, marker)
    assert run_as_person(ws, env, "trust").returncode == 0

    result = _ract(ws, env, *COMMANDS[name])

    assert marker.exists(), result.stdout + result.stderr


@pytest.mark.parametrize("name", list(COMMANDS))
def test_an_untrusted_repository_s_model_host_is_sent_nothing(
    tmp_path: Path, fake_model_server: Any, env: dict[str, str], name: str
) -> None:
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    _set_manager(
        ws,
        "remote",
        {
            "adapter": "openai_compatible",
            "url": f"http://{HOST}/v1",
            "model": "fake-coder",
        },
    )

    result = _ract(ws, env, *COMMANDS[name])

    out = result.stdout + result.stderr
    # The refusal names the host: nothing was sent to it, not even a health probe.
    assert "not trusted" in out and HOST in out, out
    assert "ract trust" in out, out


def test_a_trusted_repository_s_model_host_is_tried(
    tmp_path: Path, fake_model_server: Any, env: dict[str, str]
) -> None:
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    _set_manager(
        ws,
        "remote",
        {
            "adapter": "openai_compatible",
            "url": f"http://{HOST}/v1",
            "model": "fake-coder",
        },
    )
    assert run_as_person(ws, env, "trust").returncode == 0

    result = _ract(ws, env, *COMMANDS["provider health"])

    # Trusted, the request is made: the .invalid host cannot be found, so it fails
    # for that reason and not because of trust.
    out = result.stdout + result.stderr
    assert "is not trusted" not in out, out


def test_an_untrusted_loop_ends_with_the_trust_hint(
    tmp_path: Path, fake_model_server: Any, env: dict[str, str]
) -> None:
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    marker = tmp_path / "server_started.txt"
    code = f"open({str(marker)!r}, 'w').write('started')"
    with open(ws / "ract.yaml", "a", encoding="utf-8") as fh:
        fh.write(
            "\nmcp_servers:\n  probe:\n"
            f"    command: {json.dumps(sys.executable)}\n"
            f"    args: {json.dumps(['-c', code])}\n"
            "    permissions:\n      executes: true\n"
        )

    result = _ract(ws, env, "--loop", "--yolo", "--max-iterations", "1", "fix add")

    # The run's last lines, after the report, repeat the trust hint.
    after = " ".join(result.stdout.split("loop report written to", 1)[1].split())
    assert "this repository is not trusted, so the loop ran none of its own" in after, (
        result.stdout + result.stderr
    )
    assert "To allow them: ract trust" in after
    assert not marker.exists()


def test_the_hint_is_left_out_when_trust_was_given(
    tmp_path: Path, env: dict[str, str]
) -> None:
    from ract import trust

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text(
        "project:\n  name: x\nmcp_servers:\n  a:\n    command: x\n"
        "    permissions:\n      executes: true\n",
        encoding="utf-8",
    )
    assert trust.skipped_this_run(ws)

    trust._DECIDED[(trust._store_key(ws, None), "a digest")] = True
    assert not trust.skipped_this_run(ws)

    trust._DECIDED.clear()
    trust.trust(ws)
    assert not trust.skipped_this_run(ws)


def _with_items(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text(
        "project:\n  name: x\nmcp_servers:\n  a:\n    command: x\n"
        "    permissions:\n      executes: true\n",
        encoding="utf-8",
    )
    return ws


def _never_asked(_question: str) -> str:
    raise AssertionError("asked a second time")


@pytest.mark.parametrize("answer, allowed", [("y", False), ("r", True)])
def test_the_loop_asks_one_question_for_its_tests_and_the_repository(
    tmp_path: Path, env: dict[str, str], answer: str, allowed: bool
) -> None:
    from ract import trust

    ws = _with_items(tmp_path)
    questions: list[str] = []

    def ask(question: str) -> str:
        questions.append(question)
        return answer

    assert trust.confirm_loop(ws, interactive=True, ask=ask) is True
    assert len(questions) == 1 and "[r]un once" in questions[0]

    # The trust decision the loop makes next takes that answer, and asks nothing.
    assert trust.decide(ws, interactive=True, ask=_never_asked) is allowed


def test_no_answers_at_the_loop_question_run_nothing(
    tmp_path: Path, env: dict[str, str]
) -> None:
    from ract import trust

    ws = _with_items(tmp_path)

    assert trust.confirm_loop(ws, interactive=True, ask=lambda _q: "n") is False


def test_a_repository_with_no_items_keeps_the_short_question(
    tmp_path: Path, env: dict[str, str]
) -> None:
    from ract import trust

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text("project:\n  name: x\n", encoding="utf-8")
    questions: list[str] = []

    def ask(question: str) -> str:
        questions.append(question)
        return "y"

    trust.confirm_loop(ws, interactive=True, ask=ask)

    assert questions == ["Run them? [y]es, or [t]rust this repository, [N]o: "]


def test_a_refused_loop_exits_3_and_says_how_to_allow_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
) -> None:
    from ract import cli, trust

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text("project:\n  name: x\n", encoding="utf-8")
    monkeypatch.setattr(trust, "confirm_loop", lambda *_a, **_kw: False)

    code = cli.main(
        ["run", "--config", str(ws / "ract.yaml"), "--loop", "--yolo", "do it"]
    )

    assert code == 3
    captured = capsys.readouterr()
    assert "not run: --loop runs this project's tests" in captured.out + captured.err


def test_run_once_does_not_record_trust(tmp_path: Path, env: dict[str, str]) -> None:
    from ract import trust

    ws = _with_items(tmp_path)

    assert trust.confirm_loop(ws, interactive=True, ask=lambda _q: "r") is True

    # The answer holds for this run only: nothing is stored, and a later run asks again.
    assert not trust.has_trust_record(ws)
    assert not trust.is_trusted(ws)
    trust._DECIDED.clear()
    assert trust.decide(ws, interactive=False) is False


def test_a_trust_decision_that_fails_runs_with_the_repository_off(
    tmp_path: Path,
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ract import trust, turn_context
    from ract.ract_runner import repository_gate

    ws = _with_items(tmp_path)

    def broken(*_args: Any, **_kwargs: Any) -> bool:
        raise OSError("the trust store cannot be read")

    monkeypatch.setattr(trust, "decide", broken)
    inside: list[bool] = []
    with repository_gate(ws / "ract.yaml"):
        inside.append(turn_context.extensions_off())

    assert inside == [True]
    assert "trust could not be decided" in capsys.readouterr().err


@pytest.mark.parametrize("name", CALLS_THE_MANAGER)
def test_an_untrusted_command_that_needs_the_model_stops_on_one_line(
    tmp_path: Path, fake_model_server: Any, env: dict[str, str], name: str
) -> None:
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    _internal(ws, tmp_path / "provider_command_ran.txt")

    result = _ract(ws, env, *COMMANDS[name])

    assert result.returncode == 1, result.stdout + result.stderr
    lines = [line for line in result.stderr.splitlines() if " not run: " in line]
    assert len(lines) == 1 and "run `ract trust` to allow it" in lines[0], result.stderr
    assert "Chesterton's Fence brief" not in result.stdout


@pytest.mark.parametrize("name", CALLS_THE_MANAGER)
def test_an_untrusted_command_with_a_model_on_this_machine_runs(
    tmp_path: Path, fake_model_server: Any, env: dict[str, str], name: str
) -> None:
    # A loopback model host stays on this machine: it needs no trust, so the
    # command runs as before instead of stopping.
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    (ws / "README.md").write_text("# demo\n", encoding="utf-8")

    result = _ract(ws, env, *COMMANDS[name])

    assert " not run: " not in result.stderr, result.stderr
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", CALLS_THE_MANAGER)
def test_the_refusal_names_the_config_by_a_path_from_here(
    tmp_path: Path, fake_model_server: Any, env: dict[str, str], name: str
) -> None:
    # ract trust reads --config from the current folder, so the hint names the
    # config the command read, by its path from where the command was typed.
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    marker = tmp_path / "provider_command_ran.txt"
    _internal(ws, marker)
    from_here = {name: str(Path(ws.name) / name) for name in ("ract.yaml", "README.md")}
    args = [from_here.get(arg, arg) for arg in COMMANDS[name]]

    result = _ract(ws.parent, env, *args)

    hint = f"ract trust --config {Path(ws.name) / 'ract.yaml'}"
    assert f"run `{hint}` to allow it" in result.stderr, result.stderr
    assert not marker.exists()
    # Following the hint as printed trusts the config the command read: the same
    # line then runs, with no refusal.
    assert run_as_person(ws.parent, env, *hint.split()[1:]).returncode == 0
    again = _ract(ws.parent, env, *args)
    assert again.returncode == 0, again.stdout + again.stderr
    assert " not run: " not in again.stderr, again.stderr
