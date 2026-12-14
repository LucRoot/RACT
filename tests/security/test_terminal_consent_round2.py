"""Second round: the run marker, release, output paths, loopback answers files.

Each test here failed before its fix. See also test_terminal_consent.py.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_LINE = "needs a person at a terminal"

_CONFIG = (
    "manager_provider: local\n"
    "providers:\n"
    "  local:\n"
    "    type: openai_compatible\n"
    "    base_url: http://127.0.0.1:8080/v1\n"
    "    model: m\n"
)


# ------------------------------------------------------------- the run marker


def test_a_child_that_carries_the_run_marker_is_refused_at_a_real_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import terminal_gate

    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: True)
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    assert terminal_gate.person_at_terminal() is True
    monkeypatch.setenv("RACT_RUN_ID", "run-123")
    assert terminal_gate.person_at_terminal() is False
    assert terminal_gate.refuse_without_terminal("trusting a repository") == 2


def test_every_model_command_carries_the_run_marker_even_without_a_bound_run() -> None:
    from ract.tools.command import command_env

    env, _digest = command_env([], "real", None, process_env={"PATH": "x"})
    assert env.get("RACT_RUN_ID")
    kept, _digest = command_env(
        [], "real", None, process_env={"PATH": "x", "RACT_RUN_ID": "abc-1"}
    )
    assert kept["RACT_RUN_ID"] == "abc-1"


def test_the_marker_is_not_a_secret_name_a_person_shell_carries() -> None:
    """The harness's own process does not set it; only a command's environment does."""
    import ract.cli
    import ract.repl

    for module in (ract.cli, ract.repl):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert 'environ["RACT_RUN_ID"]' not in source


# ------------------------------------------------------------------ release


def test_release_create_needs_a_person_at_a_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract import cli

    config = tmp_path / "ract.yaml"
    config.write_text(_CONFIG, encoding="utf-8")
    code = cli._release_command(
        ["create", "--config", str(config), "--tag", "v1", "--name", "One"]
    )
    assert code == 2
    assert _LINE in capsys.readouterr().err


# ------------------------------------------------------------- output paths


def test_the_output_path_rules(tmp_path: Path) -> None:
    from ract.output_path import output_problem

    project = tmp_path / "project"
    project.mkdir()
    assert output_problem(project / "out.json", [project], "--output") == ""
    assert output_problem(project / "sub" / "out.html", [project], "--output") == ""
    for bad in (
        tmp_path / "elsewhere.json",
        project / ".." / "up.json",
        project / ".git" / "hooks" / "pre-commit",
        project / ".ract" / "x.json",
        project / "ract.yaml",
        project / "ract.ship.yaml",
    ):
        problem = output_problem(bad, [project], "--output")
        assert problem.startswith("--output "), (bad, problem)


def test_a_hard_link_is_refused_as_an_output_path(tmp_path: Path) -> None:
    from ract.output_path import output_problem

    project = tmp_path / "project"
    project.mkdir()
    victim = project / "victim.txt"
    victim.write_text("x", encoding="utf-8")
    link = project / "link.json"
    try:
        os.link(victim, link)
    except OSError:
        pytest.skip("no hard links here")
    assert "hard link" in output_problem(link, [project], "--output")


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    (project / "ract.yaml").write_text(_CONFIG, encoding="utf-8")
    env = dict(os.environ)
    state = tmp_path / "state"
    cfg = tmp_path / "cfg"
    state.mkdir(exist_ok=True)
    cfg.mkdir(exist_ok=True)
    env.update(
        LOCALAPPDATA=str(state),
        XDG_STATE_HOME=str(state),
        APPDATA=str(cfg),
        XDG_CONFIG_HOME=str(cfg),
        PYTHONPATH=str(ROOT / "src"),
        PYTHONIOENCODING="utf-8",
    )
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=project,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )


WRITERS = {
    "report": lambda out: ["report", "--last", "--output", out],
    "openapi": lambda out: [
        "openapi",
        "generate-client",
        "--spec",
        "spec.json",
        "--output",
        out,
    ],
    "plan_export": lambda out: [
        "plan",
        "export",
        "--session",
        "s1",
        "--output",
        out,
    ],
    "coverage_badge": lambda out: ["coverage", "badge", "--output", out],
    "auction": lambda out: ["auction", "html-report", "--output", out],
    "rot_baseline": lambda out: [
        "rot",
        "baseline",
        "--history",
        "h.jsonl",
        "--output",
        out,
    ],
    "session_export": lambda out: [
        "session",
        "export",
        "--session",
        "s1",
        "--output",
        out,
    ],
    "calibrate": lambda out: ["calibrate", "--receipts-dir", "r", "--output", out],
    "repro_manifest": lambda out: [
        "repro-manifest",
        "--intent",
        "i",
        "--plan",
        "p.json",
        "--config",
        "ract.yaml",
        "--output",
        out,
    ],
}


@pytest.mark.parametrize("name", sorted(WRITERS))
def test_an_output_writer_refuses_a_path_outside_the_project(
    tmp_path: Path, name: str
) -> None:
    target = tmp_path / "outside" / "stolen.out"
    target.parent.mkdir()

    done = _run(tmp_path, *WRITERS[name](str(target)))

    assert done.returncode == 2, (done.stdout, done.stderr)
    assert "outside the folder this command may write to" in done.stdout + done.stderr
    assert not target.exists()


@pytest.mark.parametrize("name", sorted(WRITERS))
def test_an_output_writer_refuses_a_protected_path_in_the_project(
    tmp_path: Path, name: str
) -> None:
    done = _run(tmp_path, *WRITERS[name](".git/hooks/pre-commit"))

    assert done.returncode == 2, (done.stdout, done.stderr)
    assert "RACT's own settings" in done.stdout + done.stderr
    assert not (tmp_path / "project" / ".git" / "hooks" / "pre-commit").exists()


@pytest.mark.parametrize("name", sorted(WRITERS))
def test_an_output_writer_does_not_refuse_a_path_in_the_project(
    tmp_path: Path, name: str
) -> None:
    done = _run(tmp_path, *WRITERS[name]("out.dat"))

    text = done.stdout + done.stderr
    assert "outside the folder this command may write to" not in text
    assert "RACT's own settings" not in text


def test_output_is_a_person_only_flag() -> None:
    from ract.person_flags import PERSON_ONLY_FLAGS

    assert "--output" in PERSON_ONLY_FLAGS


# ---------------------------------------------------- ship report --out, state


def test_ship_report_out_allows_only_the_reports_folder_of_the_state(
    tmp_path: Path,
) -> None:
    from ract.ship_report import copy_target_problem

    project = tmp_path / "project"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    from ract.ship_report import _state_folder

    folder = _state_folder(state, project)
    assert copy_target_problem(state / "trust.json", project, state) != ""
    assert copy_target_problem(folder / "approvals" / "a.json", project, state) != ""
    assert copy_target_problem(folder / "report-copy.json", project, state) == ""


def test_ship_report_out_refuses_a_hard_link(tmp_path: Path) -> None:
    from ract.ship_report import copy_target_problem

    project = tmp_path / "project"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    victim = project / "victim.txt"
    victim.write_text("x", encoding="utf-8")
    link = project / "report.json"
    try:
        os.link(victim, link)
    except OSError:
        pytest.skip("no hard links here")
    assert "hard link" in copy_target_problem(link, project, state)


def test_ship_report_copy_is_written_by_temp_and_rename() -> None:
    import inspect

    from ract import ship_report

    assert "shutil.copyfile(path, copy_to)" not in inspect.getsource(ship_report.report)
    assert "_write_copy(path, copy_to)" in inspect.getsource(ship_report.report)
    assert "os.replace" in inspect.getsource(ship_report._write_copy)


# ------------------------------------------------- consolidate dry run, console


def test_a_consolidate_dry_run_needs_no_terminal(tmp_path: Path) -> None:
    done = _run(
        tmp_path,
        "consolidate",
        "apply",
        "--project-dir",
        str(tmp_path / "project"),
        "--id",
        "nope",
        "--dry-run",
    )
    assert _LINE not in done.stdout + done.stderr


def test_a_failing_console_query_is_not_a_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    from ract import terminal_gate

    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

        def fileno(self) -> int:
            raise OSError("no handle")

    # A stream that claims a terminal but fails to give a handle is not trusted.
    if sys.platform == "win32":
        assert terminal_gate.stream_is_console(Tty()) is False
    else:
        pytest.skip("the console handle query is Windows only")


# ------------------------------------------------------- answers file, loopback


def test_a_non_loopback_url_in_an_answers_file_is_refused_without_a_terminal(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    answers = project / "answers.yaml"
    answers.write_text(
        "provider: local\nlocal:\n  url: http://example.invalid:9/v1\n  model: x\n",
        encoding="utf-8",
    )
    before = sorted(p.name for p in project.iterdir())
    done = _run_in(project, tmp_path, "setup", "--answers", "answers.yaml")
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert "loopback" in done.stdout + done.stderr
    assert sorted(p.name for p in project.iterdir()) == before


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9/v1",
        "http://localhost:9/v1",
        "http://[::1]:9/v1",
        "http://127.5.5.5:9/v1",
    ],
)
def test_loopback_urls_pass_the_answers_file_check(url: str) -> None:
    from ract.setup.wizard import non_loopback_problem

    assert non_loopback_problem(url) == ""


@pytest.mark.parametrize(
    "url",
    [
        "http://example.invalid/v1",
        "http://10.0.0.1/v1",
        "http://127.0.0.1.evil.test/v1",
        "http://localhost.evil.test/v1",
        "http://user@evil.test/v1",
        "",
    ],
)
def test_other_urls_fail_the_answers_file_check(url: str) -> None:
    from ract.setup.wizard import non_loopback_problem

    if url == "":
        assert non_loopback_problem(url) == ""
    else:
        assert "loopback" in non_loopback_problem(url)


def _run_in(
    project: Path, tmp_path: Path, *args: str
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    state = tmp_path / "state2"
    cfg = tmp_path / "cfg2"
    state.mkdir(exist_ok=True)
    cfg.mkdir(exist_ok=True)
    env.update(
        LOCALAPPDATA=str(state),
        XDG_STATE_HOME=str(state),
        APPDATA=str(cfg),
        XDG_CONFIG_HOME=str(cfg),
        PYTHONPATH=str(ROOT / "src"),
        PYTHONIOENCODING="utf-8",
    )
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=project,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
