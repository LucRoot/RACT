"""A verb that records consent or changes what RACT runs asks a person at a terminal.

A model's command runs with its stdin closed and its output captured. Every
verb here is run that way, as a subprocess with stdin from the null device,
and must exit 2 with one plain line and write nothing: not the trust store,
not the project, not the user's config. This is the safety net under the
command matcher, which only reads how a command is spelled.

The same verbs, given a person at a terminal (a faked one), still do their
work, so the refusal is the terminal test and nothing else.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

_CONFIG = (
    "manager_provider: local\n"
    "providers:\n"
    "  local:\n"
    "    type: openai_compatible\n"
    "    base_url: http://127.0.0.1:8080/v1\n"
    "    model: m\n"
)
_ANSWERS = "provider: local\nlocal:\n  url: http://127.0.0.1:9/v1\n  model: x\n"
_LINE = "needs a person at a terminal"
_LONG_DASHES = (chr(0x2014), chr(0x2013))


def _snapshot(*folders: Path) -> dict[str, str]:
    seen: dict[str, str] = {}
    for folder in folders:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                seen[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return seen


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    project = tmp_path / "project"
    project.mkdir()
    (project / "ract.yaml").write_text(_CONFIG, encoding="utf-8")
    (project / "answers.yaml").write_text(_ANSWERS, encoding="utf-8")
    (project / "catalog.json").write_text('{"skills": []}', encoding="utf-8")
    state, config, home = tmp_path / "state", tmp_path / "cfg", tmp_path / "home"
    for folder in (state, config, home):
        folder.mkdir()
    return {"project": project, "state": state, "config": config, "home": home}


def _run(world: dict[str, Path], *args: str) -> subprocess.CompletedProcess[str]:
    """Run RACT the way a model's tool does: stdin closed, output captured."""
    env = dict(os.environ)
    env.update(
        LOCALAPPDATA=str(world["state"]),
        XDG_STATE_HOME=str(world["state"]),
        APPDATA=str(world["config"]),
        XDG_CONFIG_HOME=str(world["config"]),
        HOME=str(world["home"]),
        USERPROFILE=str(world["home"]),
        PYTHONPATH=str(ROOT / "src"),
        PYTHONIOENCODING="utf-8",
    )
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=world["project"],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def _builtin_skill() -> str:
    from ract.builtin_skill_library import BuiltinSkillLibrary

    return BuiltinSkillLibrary().list_skills()[0]["name"]


GUARDED = {
    "trust": lambda w: ["trust"],
    "trust_config": lambda w: ["trust", "--config", "ract.yaml"],
    "setup_add_provider": lambda w: [
        "setup",
        "--add-provider",
        "--answers",
        "answers.yaml",
    ],
    "skills_install": lambda w: ["skills", "install", _builtin_skill()],
    "skills_install_all": lambda w: ["skills", "install-all"],
    "marketplace_install": lambda w: [
        "skills",
        "marketplace",
        "install",
        "anything",
        "--catalog",
        "catalog.json",
    ],
    "marketplace_top_install": lambda w: [
        "marketplace",
        "install",
        "anything",
        "--catalog",
        "catalog.json",
    ],
    "consolidate_apply": lambda w: ["consolidate", "apply", "--id", "h-1"],
    "promote": lambda w: ["promote", "s-0000abcd"],
    "promote_yolo": lambda w: ["promote", "s-0000abcd", "--yolo"],
    "operator_queue_answer": lambda w: [
        "operator-queue",
        "answer",
        "--id",
        "r-1",
        "--response",
        "yes",
    ],
    "intent_recompile": lambda w: [
        "intent",
        "recompile",
        "run-1",
        "--intent-text",
        "new intent",
    ],
    # The same verb under the way `ract run` strips its own first word.
    "run_trust": lambda w: ["run", "trust"],
}


@pytest.mark.parametrize("name", sorted(GUARDED))
def test_a_consent_verb_refuses_without_a_terminal_and_writes_nothing(
    world: dict[str, Path], name: str
) -> None:
    argv = GUARDED[name](world)
    before = _snapshot(*world.values())

    done = _run(world, *argv)

    assert done.returncode == 2, (done.stdout, done.stderr)
    assert _LINE in done.stderr + done.stdout
    everything = done.stdout + done.stderr
    assert len([line for line in everything.splitlines() if _LINE in line]) == 1
    assert not any(dash in everything for dash in _LONG_DASHES)
    assert _snapshot(*world.values()) == before


def test_the_unguarded_reads_and_narrowings_still_run_headless(
    world: dict[str, Path],
) -> None:
    for argv in (
        ["trust", "--list"],
        ["trust", "--remove"],
        ["skills", "list"],
        ["skills", "install", _builtin_skill(), "--dry-run"],
        ["policy", "status"],
    ):
        done = _run(world, *argv)
        assert _LINE not in done.stderr + done.stdout, (argv, done.stderr)
        assert done.returncode in (0, 1), (argv, done.returncode, done.stderr)


@pytest.mark.parametrize(
    "argv",
    [
        ["handshakes", "approve", "m-1"],
        ["policy", "keygen"],
        ["policy", "sign"],
        ["policy", "init", "--guided"],
        ["policy", "add-rule", "lint", "--", "python", "-m", "ruff", "check"],
        ["mcp", "import", "--from", "editor.json"],
        ["ship", "approve", "x", "--reason", "y"],
    ],
)
def test_the_verbs_that_ask_by_themselves_still_write_nothing_headless(
    world: dict[str, Path], argv: list[str]
) -> None:
    """Already guarded: a passphrase at a terminal, or a confirmation, or an own test."""
    (world["project"] / "editor.json").write_text(
        '{"mcpServers": {"s": {"command": "node", "args": ["x.js"]}}}',
        encoding="utf-8",
    )
    before = _snapshot(*world.values())

    done = _run(world, *argv)

    assert done.returncode != 0, (done.stdout, done.stderr)
    assert _snapshot(*world.values()) == before


# ------------------------------------------------------------ a person is there


@pytest.fixture
def at_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ract.terminal_gate.person_at_terminal", lambda: True)


def test_trust_records_trust_for_a_person_at_a_terminal(
    world: dict[str, Path],
    at_a_terminal: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ract import cli, trust

    root = world["project"]
    config = root / "ract.yaml"
    before = list(trust.trusted_repositories())
    try:
        assert cli._trust_command(["--config", str(config)]) == 0
        assert "Trusted" in capsys.readouterr().out
        assert len(list(trust.trusted_repositories())) == len(before) + 1
    finally:
        trust.untrust(root, config_path=config)


def test_trust_refuses_in_the_process_without_a_terminal(
    world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    from ract import cli, trust

    root = world["project"]
    before = list(trust.trusted_repositories())

    assert cli._trust_command(["--config", str(root / "ract.yaml")]) == 2

    assert _LINE in capsys.readouterr().err
    assert list(trust.trusted_repositories()) == before


def test_ship_approve_reads_the_same_terminal_test() -> None:
    import inspect

    from ract import ship_report

    source = inspect.getsource(ship_report)
    assert "person_at_terminal" in source
    assert "sys.stdin.isatty()" not in source


# ------------------------------------------------------ ship report --out


def test_ship_report_out_stays_inside_the_project_or_the_state_folder(
    world: dict[str, Path],
) -> None:
    from ract.ship_report import copy_target_problem

    project, state = world["project"], world["state"]
    outside = world["home"] / "elsewhere.json"

    assert copy_target_problem(project / "report.json", project, state) == ""
    assert copy_target_problem(project / "build" / "r.json", project, state) == ""
    from ract.ship_report import _state_folder

    ship = _state_folder(state, project)
    assert copy_target_problem(ship / "copy.json", project, state) == ""
    assert copy_target_problem(state / "trust.json", project, state) != ""
    for bad in (
        outside,
        project / ".." / "up.json",
        project / ".git" / "hooks" / "pre-commit",
        project / ".ract" / "policy.yaml",
        project / "ract.yaml",
        project / "ract.ship.yaml",
        project / "sub" / "ract.yaml",
    ):
        problem = copy_target_problem(bad, project, state)
        assert problem.startswith("--out "), (bad, problem)
        assert not any(dash in problem for dash in _LONG_DASHES)


def test_ship_report_out_outside_the_project_exits_2_and_writes_nothing(
    world: dict[str, Path],
) -> None:
    target = world["home"] / "stolen.json"
    before = _snapshot(*world.values())

    done = _run(world, "ship", "report", "--out", str(target))

    assert done.returncode == 2, (done.stdout, done.stderr)
    shown = " ".join((done.stdout + done.stderr).split())  # the screen wraps it
    assert "outside the folder this command may write to" in shown
    assert not target.exists()
    assert _snapshot(*world.values()) == before
