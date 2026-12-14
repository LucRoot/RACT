"""The last round of the terminal test: who may write where, and who carries the marker.

A person at a terminal may name any plain file for ``--output``; only a command
without a person (a model's command, a script) is confined to the current
folder. Stream and device names are never a file. The repository's own code
(ship gates, hooks, tool servers) carries the run marker, so it can never pass
the terminal test, and a person who set the marker by hand is told so.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ract import terminal_gate
from ract.output_path import output_problem, refuse_output


@pytest.fixture
def person(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: True)


@pytest.fixture
def no_person(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: False)


def test_a_person_may_write_outside_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, person: None
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    assert refuse_output(tmp_path / "elsewhere" / "report.json") is None


def test_a_person_still_may_not_write_into_git_or_the_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, person: None
) -> None:
    project = tmp_path / "project"
    (project / ".git" / "hooks").mkdir(parents=True)
    monkeypatch.chdir(project)
    assert refuse_output(project / ".git" / "hooks" / "pre-commit") == 2
    assert refuse_output(tmp_path / "other" / "ract.yaml") == 2
    assert refuse_output(tmp_path / "other" / ".ract" / "x.json") == 2


def test_without_a_person_the_output_stays_in_the_current_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    no_person: None,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    assert refuse_output(tmp_path / "elsewhere" / "report.json") == 2
    message = capsys.readouterr().err
    assert "outside the folder this command may write to" in message
    assert "run it from the folder you want to write in" in message
    assert refuse_output(project / "report.json") is None


@pytest.mark.parametrize(
    "name",
    ["out.json:stream", "ract.yaml:s", "CON", "nul.txt", "COM1", "sub/AUX.json"],
)
def test_a_stream_or_device_name_is_never_a_file(tmp_path: Path, name: str) -> None:
    problem = output_problem(tmp_path / name, [tmp_path], "--output", confine=False)
    # A name with a colon is refused first, by the colon rule.
    expected = "has a colon" if ":" in name else "stream or a device"
    assert expected in problem


def test_trace_to_test_out_is_confined_without_a_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_person: None
) -> None:
    import argparse

    from ract.trace import cli_trace

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(cli_trace, "_load_events", lambda path: [object()])
    monkeypatch.setattr(cli_trace, "_run_events_path", lambda root, run: Path("x"))
    target = tmp_path / "elsewhere" / "test_run.py"
    args = argparse.Namespace(runs_root=None, run_id="r", out=target)
    assert cli_trace.cmd_to_test(args) == 2
    assert not target.exists() and not target.parent.exists()


def test_an_extension_environment_carries_the_run_marker() -> None:
    from ract.extension_manifest import cut_env_to_declaration
    from ract.extension_manifest import Permissions

    env = cut_env_to_declaration(
        {"PATH": "x"}, Permissions(), {}, widen={"RACT_RUN_ID": ""}
    )
    assert env["RACT_RUN_ID"]  # set last; a declared value cannot clear it


def test_a_ship_gate_child_carries_the_run_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    import ract.ship_gates  # noqa: F401  (the module order the product uses)
    from ract import ship_gates_more
    from ract.executor import process_group

    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    seen: dict[str, str] = {}

    def spawn(argv, cwd=None, env=None, stdin=None):  # noqa: ANN001
        seen.update(env or {})
        raise OSError("stop here")

    monkeypatch.setattr(process_group, "spawn", spawn)
    monkeypatch.setattr(
        "ract.security.command_sandbox.refuse_unconfined", lambda what: None
    )
    run = ship_gates_more.run_bounded_bytes(tmp_path, [sys.executable, "-c", "pass"])
    assert run.not_started
    assert seen.get("RACT_RUN_ID")


def test_a_person_who_set_the_marker_is_told_why(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: True)
    monkeypatch.setenv("RACT_RUN_ID", "mine")
    assert terminal_gate.refuse_without_terminal("trusting a repository") == 2
    message = capsys.readouterr().err
    assert "RACT_RUN_ID is set" in message and "unset it" in message
    assert "nothing was changed" in message.lower()
    assert os.environ["RACT_RUN_ID"] == "mine"
