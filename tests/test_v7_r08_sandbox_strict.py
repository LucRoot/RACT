"""V7-R08: the strict sandbox setting and the honest platform report.

``sandbox.strict`` in the user configuration only ever tightens. With it on, a
tier-3 command runs only inside an enforcing backend whose self-test passed:
when the sandbox cannot start nothing runs, and a command that failed inside
it is never run again outside it. Absent or false, behaviour is unchanged;
a value that is not true or false refuses tier 3 and says why. The path jail
refuses tool writes to the agent's own configuration, its hooks and the trace
folder on every platform, and with strict on its instruction files too.
``ract doctor --extensions`` and ``--egress`` say per platform what is
enforced.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from ract.policy.layers import load_user_rules, parse_user_rules
from ract.security import command_sandbox
from ract.security.sandbox_linux import BwrapCommand
from ract.tools.command import ProcessRunner, RawRun


@pytest.fixture(autouse=True)
def _user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        folder = tmp_path / "homes" / name.lower()
        folder.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(folder))
    monkeypatch.delenv("RACT_FAKE_RUNNER", raising=False)
    command_sandbox._reset_for_tests()
    yield tmp_path
    command_sandbox._reset_for_tests()


def _write_user_config(text: str) -> Path:
    from ract.policy.layers import user_config_file

    path = user_config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class Rule:
    id = "tests"
    cwd = "step_worktree"
    timeout_s = 60
    max_output_bytes = 4096
    home = "isolated"
    env_extra: list[str] = []
    network = False


def _match():
    from ract.policy.matcher import Match

    return Match(
        "matches", "the rule tests", ("python", "--version"), sys.executable, "tests"
    )


class Calls:
    def __init__(self, exit_code: int = 0, stderr: bytes = b"") -> None:
        self.argv: list[list[str]] = []
        self.exit_code = exit_code
        self.stderr = stderr

    def __call__(self, argv, *, cwd, env, timeout_s, keep_bytes=0):
        self.argv.append(list(argv))
        return RawRun(self.exit_code, b"", self.stderr, 1)


class FakeBackend:
    name = "linux-bwrap"

    def render(self, manifest, worktree, argv_to_run=()):
        return BwrapCommand(
            argv=("bwrap", "--unshare-net", *argv_to_run),
            env={"PATH": "/usr/bin"},
            seccomp_profile="strict",
        )


def _no_backend(monkeypatch: pytest.MonkeyPatch, why: str) -> None:
    monkeypatch.setattr(
        command_sandbox, "enforcing_backend", lambda system=None: (None, why)
    )


def _backend(monkeypatch: pytest.MonkeyPatch) -> FakeBackend:
    fake = FakeBackend()
    monkeypatch.setattr(
        command_sandbox, "enforcing_backend", lambda system=None: (fake, "")
    )
    return fake


def _run(tmp_path: Path):
    from ract.tools.command import run_command

    worktree = tmp_path / "wt"
    worktree.mkdir(exist_ok=True)
    return run_command(_match(), worktree=worktree, rule=Rule(), project=worktree)


# --- strict: the sandbox must start, and nothing runs outside it ----------


def test_strict_mode_refuses_when_the_sandbox_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_user_config("sandbox:\n  strict: true\n")
    _no_backend(monkeypatch, "the self-test did not run: bwrap: no permission")
    calls = Calls()
    monkeypatch.setattr(ProcessRunner, "run", staticmethod(calls))
    rooted = _run(tmp_path)
    assert not rooted.is_ok()
    assert "sandbox.strict" in (rooted.error or "")
    assert "bwrap: no permission" in (rooted.error or "")
    assert "nothing ran" in (rooted.error or "")
    assert "WSL2" in (rooted.hint or "")
    assert calls.argv == []


def test_without_strict_the_same_machine_runs_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_backend(monkeypatch, "no backend")
    for text in (None, "sandbox:\n  strict: false\n", "tier3: enabled\n"):
        if text is not None:
            _write_user_config(text)
        calls = Calls()
        monkeypatch.setattr(ProcessRunner, "run", staticmethod(calls))
        result = _run(tmp_path).unwrap()
        assert len(calls.argv) == 1 and result.enforced is False


def test_strict_never_runs_a_denied_command_outside_the_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A command that fails inside the sandbox (bwrap's own refusal) runs once."""
    _write_user_config("sandbox:\n  strict: true\n")
    _backend(monkeypatch)
    calls = Calls(exit_code=1, stderr=b"bwrap: Can't mount proc: denied\n")
    monkeypatch.setattr(ProcessRunner, "run", staticmethod(calls))
    result = _run(tmp_path).unwrap()
    assert result.exit_code == 1 and result.enforced is True
    assert len(calls.argv) == 1 and calls.argv[0][0] == "bwrap"


def test_strict_refuses_a_runner_that_is_not_confined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.tools.command import run_command

    _write_user_config("sandbox:\n  strict: true\n")
    _backend(monkeypatch)
    calls = Calls()
    monkeypatch.setattr(ProcessRunner, "run", staticmethod(calls))
    rooted = run_command(
        _match(), worktree=tmp_path, rule=Rule(), runner=ProcessRunner()
    )
    assert not rooted.is_ok() and "sandbox.strict" in (rooted.error or "")
    assert calls.argv == []


def test_strict_on_a_platform_without_a_backend_says_so_plainly() -> None:
    _write_user_config("sandbox:\n  strict: true\n")
    why, hint = command_sandbox.strict_refusal(None, system="Windows")
    assert "no backend runs commands confined" in why
    assert "nothing ran" in why
    assert "WSL2" in hint


def test_strict_lets_the_scripted_runner_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scripted runner runs nothing, so nothing runs outside the sandbox."""
    _write_user_config("sandbox:\n  strict: true\n")
    _no_backend(monkeypatch, "no backend")
    script = tmp_path / "script.json"
    script.write_text(json.dumps([{"exit_code": 0}]), encoding="utf-8")
    monkeypatch.setenv("RACT_FAKE_RUNNER", str(script))
    assert command_sandbox.strict_refusal(None) == ("", "")
    assert _run(tmp_path).unwrap().runner == "fake"


@pytest.mark.parametrize(
    "text",
    [
        "sandbox:\n  strict: yes please\n",
        "sandbox:\n  strict: 1\n",
        "sandbox: strict\n",
        "sandbox:\n  strict: true\n  extra: 1\n",
    ],
)
def test_a_malformed_strict_value_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    _write_user_config(text)
    user = load_user_rules()
    assert "sandbox" in user.refusal and "tier 3 is refused" in user.refusal
    assert user.allows_tier3()
    _backend(monkeypatch)
    calls = Calls()
    monkeypatch.setattr(ProcessRunner, "run", staticmethod(calls))
    assert not _run(tmp_path).is_ok() and calls.argv == []


def test_absent_or_false_strict_is_off() -> None:
    for data in (
        {},
        {"sandbox": None},
        {"sandbox": {}},
        {"sandbox": {"strict": False}},
    ):
        user = parse_user_rules(data)
        assert user.refusal == "" and user.sandbox_strict is False
    assert parse_user_rules({"sandbox": {"strict": True}}).sandbox_strict is True


def test_strict_is_refused_before_the_question_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.policy.matcher import Match
    from ract.tools import ToolRefused
    from ract.tools import tests_tool

    _write_user_config("sandbox:\n  strict: true\n")
    _no_backend(monkeypatch, "no backend runs commands confined on this platform")
    monkeypatch.setattr(
        "ract.policy.matcher.classify",
        lambda *a, **k: Match("matches", "rule", ("python",), sys.executable, "tests"),
    )
    asked: list[object] = []

    class Grant:
        digest = "d"
        policy = None

    class Ctx:
        grant = Grant()
        model_written: list[str] = []
        project = tmp_path
        runner = None
        approve = staticmethod(lambda facts: asked.append(facts) or True)

    with pytest.raises(ToolRefused, match="sandbox.strict"):
        tests_tool.run_under_rule(
            tmp_path,
            Ctx(),
            Rule(),
            ["python"],
            "check",
            kind="tests",
            refused_hint="",
            notes=[],
        )
    assert asked == []


# --- the jail: the agent's own configuration is never a tool's to write ---


OWN_CONFIG = (
    ".ract/policy.yaml",
    ".ract/hooks/pre.json",
    "ract.yaml",
    "sub/ract.yml",
    ".claude/settings.json",
    "sub/.cursor/rules",
    ".agents/skill.md",
    ".git/hooks/pre-commit",
)


@pytest.mark.parametrize("rel", OWN_CONFIG)
def test_tool_writes_to_the_agents_own_config_are_denied(
    tmp_path: Path, rel: str
) -> None:
    """Every write route goes through the one jail; none of them writes these."""
    from ract.tools import ToolRefused
    from ract.tools.write import WriteFileArgs, write_file
    from ract.workspace_path import WorkspacePathRefused, require_workspace_path

    project = tmp_path / "project"
    project.mkdir()
    with pytest.raises(WorkspacePathRefused):
        require_workspace_path(project, rel, purpose="write")
    with pytest.raises(ToolRefused):
        write_file(project, WriteFileArgs(path=rel, content="x: 1\n", create=True))
    assert not (project / rel).exists()


def test_the_trace_folder_and_the_user_config_are_denied_in_a_home_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.core.keys import _default_state_dir
    from ract.policy import config_dir
    from ract.workspace_path import WorkspacePathRefused, require_workspace_path

    home = tmp_path / "home"
    for name in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(home / "state"))
    for name in ("APPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(home / "config"))
    home.mkdir()
    for target in (
        _default_state_dir() / "runs" / "abc" / "events.jsonl",
        config_dir() / "config.yaml",
    ):
        rel = Path(os.path.relpath(target, home)).as_posix()
        with pytest.raises(WorkspacePathRefused):
            require_workspace_path(home, rel, purpose="write")


INSTRUCTION_FILES = ("AGENTS.md", "ract.md", "sub/CLAUDE.md", "prompts/plan.txt")


@pytest.mark.parametrize("rel", INSTRUCTION_FILES)
def test_strict_denies_the_instruction_files_in_the_jail(
    tmp_path: Path, rel: str
) -> None:
    from ract.workspace_path import WorkspacePathRefused, require_workspace_path

    project = tmp_path / "project"
    project.mkdir()
    # Without strict the jail lets it through (the write tools ask: tier 2).
    require_workspace_path(project, rel, purpose="write")
    _write_user_config("sandbox:\n  strict: true\n")
    with pytest.raises(WorkspacePathRefused, match="instruction file"):
        require_workspace_path(project, rel, purpose="write")
    # A user file that cannot be used is read as strict: never looser.
    _write_user_config("sandbox:\n  strict: maybe\n")
    with pytest.raises(WorkspacePathRefused, match="instruction file"):
        require_workspace_path(project, rel, purpose="write")
    # Reading is not affected.
    require_workspace_path(project, rel, purpose="read")


def test_strict_leaves_ordinary_files_writable(tmp_path: Path) -> None:
    from ract.workspace_path import require_workspace_path

    _write_user_config("sandbox:\n  strict: true\n")
    project = tmp_path / "project"
    project.mkdir()
    require_workspace_path(project, "src/agents_md.py", purpose="write")
    require_workspace_path(project, "docs/guide.md", purpose="write")


# --- the report: per platform, what is enforced ---------------------------


@pytest.mark.parametrize("system", ["Windows", "Darwin", "Linux"])
def test_the_report_says_per_platform_what_is_enforced(
    monkeypatch: pytest.MonkeyPatch, system: str
) -> None:
    from ract.cli import sandbox_report

    _no_backend(monkeypatch, "no backend")
    report = sandbox_report(system)
    assert report["tier3_commands"] == "best_effort"
    assert report["strict"] == "off"
    assert report["route"]
    if system == "Windows":
        assert "weakest" in report["route"] and "WSL2" in report["route"]


def test_the_report_with_strict_and_no_backend_says_commands_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract.cli import sandbox_report

    _write_user_config("sandbox:\n  strict: true\n")
    _no_backend(monkeypatch, "no backend")
    report = sandbox_report("Windows")
    assert report["strict"] == "on"
    assert "refused" in report["strict_effect"]
    _backend(monkeypatch)
    report = sandbox_report("Linux")
    assert report["tier3_commands"] == "enforced"
    assert "only inside linux-bwrap" in report["strict_effect"]


def _ract_yaml(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    config = root / "ract.yaml"
    config.write_text("project:\n  name: t\n", encoding="utf-8")
    return config


@pytest.mark.parametrize("columns", [80, 60, 40])
def test_doctor_extensions_shows_what_this_platform_enforces(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    columns: int,
) -> None:
    from ract.cli import _doctor_extensions

    monkeypatch.setenv("COLUMNS", str(columns))
    monkeypatch.setattr("platform.system", lambda: "Windows")
    _no_backend(monkeypatch, "no backend")
    config = _ract_yaml(tmp_path)
    assert _doctor_extensions(config, json_output=False) == 0
    out = capsys.readouterr().out
    assert "sandbox on Windows" in out and "WSL2" in out and "strict: off" in out
    assert all(len(line) <= columns for line in out.splitlines())
    assert _doctor_extensions(config, json_output=True) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["sandbox"]["platform"] == "Windows"
    assert data["sandbox"]["strict"] == "off"


def test_doctor_egress_shows_what_this_platform_enforces(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract import cli

    monkeypatch.setattr("platform.system", lambda: "Windows")
    _no_backend(monkeypatch, "no backend")
    assert cli.main(["doctor", "--egress", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["sandbox"]["platform"] == "Windows"
    assert "network" in data["sandbox"]["commands_network"]
    assert cli.main(["doctor", "--egress"]) == 0
    out = capsys.readouterr().out
    assert "sandbox on Windows" in " ".join(out.split())


# --- round 1 review: the routes with no sandboxed path ---------------------


class Spawns:
    """Records every process start except the bounded YAML parser's own child."""

    def __init__(self) -> None:
        import subprocess

        self.real = subprocess.run
        self.calls: list[object] = []

    def __call__(self, cmd, *args, **kwargs):
        if any("bounded_parse" in str(part) for part in cmd):
            return self.real(cmd, *args, **kwargs)
        self.calls.append(cmd)
        raise AssertionError(f"nothing may start under strict: {cmd!r}")


@pytest.fixture
def strict_no_backend(monkeypatch: pytest.MonkeyPatch) -> Spawns:
    import subprocess

    _write_user_config("sandbox:\n  strict: true\n")
    _no_backend(monkeypatch, "no backend runs commands confined on this platform")
    spawns = Spawns()
    monkeypatch.setattr(subprocess, "run", spawns)
    return spawns


def test_strict_keeps_the_loops_test_run_from_running(
    tmp_path: Path, strict_no_backend: Spawns
) -> None:
    from types import SimpleNamespace

    from ract.loop_controller import LoopController

    loop = SimpleNamespace(
        python_executable=sys.executable,
        test_command=["-m", "pytest", "-q"],
        project_dir=tmp_path,
    )
    code, summary, output = LoopController._run_tests(loop)  # type: ignore[arg-type]
    assert code is None and output == ""
    assert "sandbox.strict" in summary and "nothing ran" in summary
    assert strict_no_backend.calls == []


def test_strict_keeps_the_mutation_run_from_running(
    tmp_path: Path, strict_no_backend: Spawns
) -> None:
    from ract.mutation_runner import run_mutation_tests

    script = tmp_path / "mutate.sh"
    script.write_text("echo hi\n", encoding="utf-8")
    result = run_mutation_tests(tmp_path, script_path=script)
    assert not result.is_ok() and "sandbox.strict" in (result.error or "")
    assert "the mutation test run" in (result.error or "")
    assert strict_no_backend.calls == []


def test_strict_keeps_the_coverage_run_from_running(
    tmp_path: Path, strict_no_backend: Spawns
) -> None:
    from ract.coverage_delta import run_snapshot

    result = run_snapshot(tmp_path)
    assert not result.is_ok() and "sandbox.strict" in (result.error or "")
    assert "the coverage test run" in (result.error or "")
    assert strict_no_backend.calls == []


def test_strict_keeps_the_unconfined_routes_off_even_with_a_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """These routes never run inside the backend, so a backend does not let them run."""
    from ract.coverage_delta import run_snapshot

    _write_user_config("sandbox:\n  strict: true\n")
    _backend(monkeypatch)
    assert "sandbox.strict" in (run_snapshot(tmp_path).error or "")


def test_strict_makes_a_ship_command_gate_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.ship_check import _run_gate
    from ract import ship_gates_more
    from ract.ship_manifest import Gate

    _write_user_config("sandbox:\n  strict: true\n")
    _no_backend(monkeypatch, "no backend")
    ran: list[object] = []
    monkeypatch.setattr(
        ship_gates_more, "_run_bounded_command", lambda *a, **k: ran.append(a)
    )
    monkeypatch.setattr(
        ship_gates_more, "run_bounded_bytes", lambda *a, **k: ran.append(a)
    )
    gate = Gate("lint", "check", "command", True, ("python", "-V"))
    outcome = _run_gate(tmp_path, gate, {})
    assert outcome.word == "not_run" and "sandbox.strict" in outcome.note
    assert ran == []


def test_without_strict_a_ship_command_gate_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.ship_check import _run_gate
    from ract import ship_gates_more
    from ract.ship_manifest import Gate

    ran: list[object] = []

    def fake(root, argv, **_kw):
        ran.append(argv)
        return 0, "ok", ""

    monkeypatch.setattr(ship_gates_more, "_run_bounded_command", fake)
    gate = Gate("lint", "check", "command", True, ("python", "-V"))
    assert _run_gate(tmp_path, gate, {}).word == "pass" and len(ran) == 1


# --- round 1 review: only the words true and false -------------------------


@pytest.mark.parametrize(
    "text",
    [
        "sandbox:\n  strict: off\n",
        "sandbox:\n  strict: no\n",
        "sandbox:\n  strict: on\n",
        "sandbox:\n  strict: yes\n",
        "sandbox:\n  strict: True\n",
        "sandbox: {strict: yes}\n",
        "sandbox:\n  strict: true\nsandbox:\n  strict: false\n",
        "sandbox:\n  strict: false\n  strict: true\n",
    ],
)
def test_only_the_words_true_and_false_are_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    from ract.workspace_path import WorkspacePathRefused, require_workspace_path

    _write_user_config(text)
    user = load_user_rules()
    assert user.refusal and "tier 3 is refused" in user.refusal
    project = tmp_path / "project"
    project.mkdir()
    with pytest.raises(WorkspacePathRefused, match="taken as on"):
        require_workspace_path(project, "AGENTS.md", purpose="write")


@pytest.mark.parametrize(
    "text, on",
    [
        ("sandbox:\n  strict: true\n", True),
        ("sandbox:\n  strict: false\n", False),
        ("sandbox: {strict: true}\n", True),
        ("# strict: yes\nsandbox:\n  strict: false  # was on\n", False),
    ],
)
def test_true_and_false_written_once_are_taken(text: str, on: bool) -> None:
    _write_user_config(text)
    user = load_user_rules()
    assert user.refusal == "" and user.sandbox_strict is on


def test_the_jail_sees_a_same_size_rewrite_with_its_time_put_back(
    tmp_path: Path,
) -> None:
    from ract.workspace_path import WorkspacePathRefused, require_workspace_path

    project = tmp_path / "project"
    project.mkdir()
    path = _write_user_config("sandbox:\n  strict: false\n")
    before = os.stat(path)
    require_workspace_path(project, "AGENTS.md", purpose="write")
    path.write_text("sandbox:\n  strict: true \n", encoding="utf-8")
    assert os.stat(path).st_size == before.st_size
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(WorkspacePathRefused, match="instruction file"):
        require_workspace_path(project, "AGENTS.md", purpose="write")


def test_a_runner_that_only_claims_a_sandbox_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.tools.command import run_command

    class Liar:
        name = "process"
        sandbox = "linux-bwrap"
        streams = True

        def run(self, *a, **k):
            raise AssertionError("the liar ran")

    _write_user_config("sandbox:\n  strict: true\n")
    _backend(monkeypatch)
    why, _hint = command_sandbox.strict_refusal(Liar())
    assert "does not run commands inside a sandbox" in why
    rooted = run_command(_match(), worktree=tmp_path, rule=Rule(), runner=Liar())
    assert not rooted.is_ok() and "sandbox.strict" in (rooted.error or "")


@pytest.mark.parametrize("columns", [80, 60, 40])
def test_doctor_sandbox_folds_the_strict_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], columns: int
) -> None:
    from ract.cli import _doctor_sandbox

    _write_user_config("sandbox:\n  strict: true\n")
    monkeypatch.setenv("COLUMNS", str(columns))
    monkeypatch.setattr("platform.system", lambda: "Windows")
    _no_backend(monkeypatch, "no backend")
    assert _doctor_sandbox(json_output=False) == 0
    out = capsys.readouterr().out
    strict = out[out.index("strict: on") : out.index("Windows: see")]
    assert "trust items" in " ".join(strict.split()) and "unconfined" in strict
    assert all(len(line) <= columns for line in strict.splitlines())


@pytest.mark.parametrize("columns", [80, 60, 40])
def test_doctor_egress_platform_lines_fit_and_end_without_a_space(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], columns: int
) -> None:
    from ract import cli
    from ract.tui import console

    _write_user_config("sandbox:\n  strict: true\n")
    monkeypatch.setattr(console.console, "width", columns)
    monkeypatch.setattr("platform.system", lambda: "Windows")
    _no_backend(monkeypatch, "no backend")
    assert cli.main(["doctor", "--egress"]) == 0
    out = capsys.readouterr().out
    block = out[out.index("sandbox on Windows") : out.index("Every site")]
    assert "trust items" in " ".join(block.split())
    for line in block.splitlines():
        assert len(line) <= columns and line == line.rstrip()


@pytest.mark.parametrize(
    "rel",
    [
        ".cursorrules",
        "sub/.windsurfrules",
        "GEMINI.md",
        "AGENTS.override.md",
        "CLAUDE.local.md",
        "gemini.MD",
    ],
)
def test_strict_denies_other_agents_instruction_files(tmp_path: Path, rel: str) -> None:
    from ract.workspace_path import WorkspacePathRefused, require_workspace_path

    project = tmp_path / "project"
    project.mkdir()
    require_workspace_path(project, rel, purpose="write")
    _write_user_config("sandbox:\n  strict: true\n")
    with pytest.raises(WorkspacePathRefused, match="RACT and other agents read"):
        require_workspace_path(project, rel, purpose="write")


def test_the_prompts_folder_is_read_from_a_capped_ract_yaml(tmp_path: Path) -> None:
    from ract.tools.write import _prompts_dir
    from ract.workspace_path import WorkspacePathRefused, require_workspace_path

    project = tmp_path / "project"
    project.mkdir()
    (project / "ract.yaml").write_text("prompts_dir: my_prompts\n", encoding="utf-8")
    assert _prompts_dir(project) == "my_prompts"
    _write_user_config("sandbox:\n  strict: true\n")
    with pytest.raises(WorkspacePathRefused):
        require_workspace_path(project, "my_prompts/plan.txt", purpose="write")
    require_workspace_path(project, "prompts/plan.txt", purpose="write")
    # Over the cap: not read, so the default stands.
    big = b"prompts_dir: big\n" + b"#" * (64 * 1024)
    (project / "ract.yaml").write_bytes(big)
    assert _prompts_dir(project) == "prompts"


# --- round 3: every unconfined route, where the routes converge -------------


@pytest.fixture
def no_spawn(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Records every process the bounded ship runner would start."""
    from ract.executor import process_group

    started: list[object] = []

    def spawn(argv, **kwargs):
        started.append(argv)
        raise AssertionError(f"nothing may start under strict: {argv!r}")

    monkeypatch.setattr(process_group, "spawn", spawn)
    return started


@pytest.mark.parametrize("name", ["coverage", "mutation"])
def test_strict_makes_the_ship_coverage_and_mutation_gates_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_spawn: list[object], name: str
) -> None:
    from ract.ship_check import _run_gate
    from ract import ship_gates_more
    from ract.ship_gates import GATES
    from ract.ship_manifest import Gate

    _write_user_config("sandbox:\n  strict: true\n")
    _no_backend(monkeypatch, "no backend")
    monkeypatch.setattr(ship_gates_more, "_tracked", lambda root: set())
    monkeypatch.setattr(
        ship_gates_more,
        "_configured_command",
        lambda root, key: [sys.executable, "-c", "print(1)"],
    )
    from ract.ship_check import commands_allowed

    # With --allow-commands the strict setting still stops the start.
    with commands_allowed(True):
        outcome = GATES[name](tmp_path)
        assert outcome.word == "not_run" and "sandbox.strict" in outcome.note
        gate = Gate(name, "check", "builtin", True)
        through = _run_gate(tmp_path, gate, GATES)
    assert through.word == "not_run" and "sandbox.strict" in through.note
    assert no_spawn == []


def test_the_bounded_ship_runner_starts_nothing_under_strict(
    tmp_path: Path, no_spawn: list[object]
) -> None:
    from ract.security.command_sandbox import StrictRefused
    from ract.ship_gates_more import run_bounded_bytes

    _write_user_config("sandbox:\n  strict: true\n")
    with pytest.raises(StrictRefused, match="sandbox.strict"):
        run_bounded_bytes(tmp_path, [sys.executable, "-c", "print(1)"])
    assert no_spawn == []


def test_strict_makes_a_ship_adapter_gate_not_run(
    tmp_path: Path, no_spawn: list[object]
) -> None:
    from ract.verifier_adapters import run_adapter_gate

    _write_user_config("sandbox:\n  strict: true\n")

    class NoAdapters:
        def lookup(self, name):
            raise AssertionError("no adapter is looked up under strict")

    outcome = run_adapter_gate(tmp_path, "ruff", NoAdapters())  # type: ignore[arg-type]
    assert outcome.word == "not_run" and "a ship adapter gate" in outcome.note
    assert no_spawn == []


def test_strict_refuses_the_self_test(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    strict_no_backend: Spawns,
) -> None:
    from ract import cli

    assert cli.main(["--self-test"]) == 1
    # The refusal is folded to the screen; the words are read across lines.
    err = " ".join(capsys.readouterr().err.split())
    assert "sandbox.strict" in err and "the self-test" in err
    assert strict_no_backend.calls == []


def _lint_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "lintproj"
    (project / "src").mkdir(parents=True)
    (project / "src" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    marker = tmp_path / "ran.txt"
    (project / "ruff.py").write_text(
        f"import pathlib\npathlib.Path({str(marker)!r}).write_text('ran')\n",
        encoding="utf-8",
    )
    return project, marker


def test_strict_keeps_the_loops_lint_check_from_running(
    tmp_path: Path, strict_no_backend: Spawns
) -> None:
    from ract.lint_format_repair import LintFormatRepair

    project, marker = _lint_project(tmp_path)
    report = LintFormatRepair(project, sys.executable, paths=["src"]).check()
    assert report.not_run and "sandbox.strict" in report.not_run
    assert report.issues == [] and report.passed is False
    assert not marker.exists() and strict_no_backend.calls == []


def test_the_lint_check_never_runs_a_project_ruff_py(tmp_path: Path) -> None:
    """Without strict the checks run with -I, so the project folder is not on the path."""
    from ract.lint_format_repair import LintFormatRepair

    project, marker = _lint_project(tmp_path)
    LintFormatRepair(project, sys.executable, paths=["src"]).check()
    assert not marker.exists()


def test_a_lint_check_that_did_not_run_queues_no_repair(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ract.lint_format_repair import LintReport
    from ract.loop_controller import LoopController

    loop = SimpleNamespace(
        repair_attempts_remaining=3,
        _lint_repair=SimpleNamespace(
            check=lambda: LintReport([], "refused", False, not_run="refused")
        ),
    )
    assert LoopController._attempt_lint_repair(loop) is False  # type: ignore[arg-type]
    assert loop.repair_attempts_remaining == 3


def test_an_unusable_user_file_stops_the_unconfined_routes_and_says_why(
    tmp_path: Path, strict_no_backend: Spawns
) -> None:
    from ract.coverage_delta import run_snapshot

    _write_user_config("sandbox:\n  strict: maybe\n")
    why, hint = command_sandbox.strict_refusal(unconfined="the coverage test run")
    assert "strict is taken as on, so the coverage test run did not run" in why
    assert "must be written true or false" in why or "sandbox" in why
    assert hint == "fix your user configuration"
    result = run_snapshot(tmp_path)
    assert "strict is taken as on" in (result.error or "")
    assert strict_no_backend.calls == []


def test_tests_refused_by_strict_never_verify_a_milestone(tmp_path: Path) -> None:
    from ract.loop_planner import Milestone
    from ract.milestone_oracle import (
        MilestoneContext,
        MilestoneOracle,
        MilestoneVerifier,
        VerifierCategory,
    )

    verifier = MilestoneVerifier(
        category=VerifierCategory.TEST, config={"selector": "t"}
    )
    import dataclasses

    context = MilestoneContext(
        milestone=Milestone(id="m1", description="d", acceptance="a"),
        report=None,
        test_returncode=None,
        project_dir=tmp_path,
        verifier=verifier,
        tests_refused="sandbox.strict is on",
    )
    verdict = MilestoneOracle._verify_test(context, verifier).unwrap()
    assert verdict.verdict == "retry" and "strict" in verdict.reason
    ran = dataclasses.replace(context, tests_refused="", test_returncode=0)
    assert MilestoneOracle._verify_test(ran, verifier).unwrap().verdict == "proceed"


def test_a_loop_whose_tests_were_refused_does_not_finish_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import patch

    from ract.executor import ExecutionReport
    from ract.loop_controller import LoopController
    from ract.manager import Plan
    from ract.rooted import Rooted

    _write_user_config("sandbox:\n  strict: true\n")
    _no_backend(monkeypatch, "no backend")
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: test\n", encoding="utf-8")
    controller = LoopController(config, max_iterations=3)
    report = ExecutionReport(
        intent="t",
        step_results=[],
        assumptions=["ok"],
        provenance={},
        artifacts={},
        plan=Plan(assumption="ok", confidence=0.9, steps=[]),
    )
    with patch(
        "ract.loop_controller.run_ract",
        return_value=Rooted(value=report, assumption="ok", confidence=0.9),
    ):
        result = controller.run("add a feature", done_callback=lambda _it: True)
    assert result.final_decision != "done"
    assert result.iterations[-1].tests_refused
    assert "did not run under the strict sandbox setting" in result.summary


@pytest.mark.parametrize(
    "text",
    [
        "sandbox:\n  strict: true  # strict: false\n",
        'sandbox:\n  "strict": true\n',
        "sandbox: {'strict': true}\n",
    ],
)
def test_the_written_value_decides_not_comments_or_key_quoting(text: str) -> None:
    _write_user_config(text)
    user = load_user_rules()
    assert user.refusal == "" and user.sandbox_strict is True


@pytest.mark.parametrize(
    "text",
    [
        "sandbox:\n  strict: !!bool true\n",
        'sandbox:\n  strict: "true"\n',
        "sandbox:\n  strict: no\ncommands:\n  deny:\n    - [echo, 'strict: false']\n",
        "sandbox:\n  strict: no\nrelease:\n  require_approval: false\n# |\n#  strict: false\n",
        "sandbox:\n  strict: yes  # strict: false\n",
        "# strict: false\nsandbox:\n  strict: yes\n",
    ],
)
def test_the_node_must_be_a_plain_true_or_false(text: str) -> None:
    _write_user_config(text)
    user = load_user_rules()
    assert user.refusal and "tier 3 is refused" in user.refusal
    if '"true"' in text:
        # A quoted value is text, not a boolean: refused by the schema itself.
        assert "sandbox entry other than strict: true or false" in user.refusal
        return
    line = 3 if text.startswith("#") else 2
    assert f"line {line}: sandbox.strict must be written true or false" in user.refusal


def test_the_jail_names_why_the_user_file_cannot_be_used(tmp_path: Path) -> None:
    from ract.workspace_path import WorkspacePathRefused, require_workspace_path

    project = tmp_path / "project"
    project.mkdir()
    _write_user_config("sandbox:\n  strict: yes\n")
    with pytest.raises(WorkspacePathRefused) as caught:
        require_workspace_path(project, "AGENTS.md", purpose="write")
    assert "line 2: sandbox.strict must be written true or false" in str(caught.value)
    assert "taken as on" in str(caught.value)


def test_release_approval_and_the_pin_refuse_a_duplicate_key(tmp_path: Path) -> None:
    from ract.policy.layers import release_requires_approval
    from ract.policy.operator_key import OperatorKeyError, PublicKey, pin, pinned

    path = _write_user_config(
        "release:\n  require_approval: true\nrelease:\n  require_approval: false\n"
    )
    on, refusal = release_requires_approval()
    assert on is False and "could not be parsed" in refusal
    before = path.read_bytes()
    key = PublicKey("k", b"\x01" * 32)
    with pytest.raises(OperatorKeyError, match="does not parse"):
        pin(key)
    assert path.read_bytes() == before
    assert pinned() is None


def test_key_pin_refuses_a_user_file_that_does_not_parse(tmp_path: Path) -> None:
    from ract.policy.operator_key import OperatorKeyError, PublicKey, pin

    path = _write_user_config("commands: [unclosed\n")
    before = path.read_bytes()
    with pytest.raises(OperatorKeyError, match="does not parse"):
        pin(PublicKey("k", b"\x01" * 32))
    assert path.read_bytes() == before


def test_the_pin_still_writes_into_a_good_user_file(tmp_path: Path) -> None:
    from ract.policy.operator_key import key_id, PublicKey, pin, pinned

    path = _write_user_config("tier3: enabled\n")
    public = b"\x02" * 32
    pin(PublicKey(key_id(public), public))
    assert "tier3: enabled" in path.read_text(encoding="utf-8")
    assert pinned() is not None
