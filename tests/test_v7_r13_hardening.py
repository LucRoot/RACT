"""Protected files and the locked check, hardened after the first reading.

Each test here names the gap it closes: a held-out path spelled another
way, a model's own passing run taken as the step's acceptance, held-out
files present where model code runs, a command that changes a protected
file with no question, configuration that is new but protected, verify
settings that do not fail closed, a check copy without the project's
dependencies, and a run whose changes are not known.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ract import check_copy, held_out
from ract.core.threat_model import CapabilityTier
from ract.executor.steps import Executor, Step
from ract.tools import ToolRefused, run_tool
from ract.tools.tests_tool import RunTestsArgs, run_tests
from ract.tools.write import path_tier
from tests.test_j4_named_test_runs import _grant
from tests.test_step_run_tests import env  # noqa: F401  (fixture)
from tests.test_v7_r11_evidence_receipts import (
    CLAIM,
    PASSED,
    _CountedRunner,
    _finished,
    _unverified,
)
from tests.test_v7_r11_evidence_receipts import _turn as _r11_turn
from tests.test_v7_r11_evidence_receipts import _workspace as _r11_workspace
from tests.test_v7_r13_protected_files import (
    TEST_TEXT,
    _grant_rule,
    _held,
    _model_run,
)

T1, T2 = CapabilityTier.TIER_1_WRITE, CapabilityTier.TIER_2_ENV
WINDOWS = os.name == "nt"


def _executor(project: Path, approver: Any = None) -> Any:
    """An executor with only what the step checks read."""
    executor: Any = Executor.__new__(Executor)
    executor.project_dir = project
    executor.tier_2_approver = approver
    return executor


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "tests" / "held").mkdir(parents=True)
    (root / "src" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (root / "tests" / "test_calc.py").write_text(TEST_TEXT, encoding="utf-8")
    (root / "tests" / "held" / "test_h.py").write_text(
        "SECRET_EXPECTED = 42\n", encoding="utf-8"
    )
    _held(root, "tests/held")
    return root


# ------------------------------------------------ held-out path spellings

SPELLINGS = [
    "tests/./held/test_h.py",
    "tests//held/test_h.py",
    "tests/held/../held/test_h.py",
    "./tests/held",
    "TESTS/HELD/test_h.py",
] + (["tests/held./test_h.py", "tests/held /test_h.py"] if WINDOWS else [])


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_selector_spellings_of_a_held_out_check_are_refused(
    project: Path, spelling: str
) -> None:
    # pytest runs a path named on its command line even when --ignore names it.
    try:
        args = RunTestsArgs(selectors=[spelling], reason="x")
    except ValueError:
        return  # the selector is refused as a path before any check
    with pytest.raises(ToolRefused, match="held-out check"):
        run_tests(project, args)


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_read_spellings_of_a_held_out_check_are_refused(
    project: Path, spelling: str
) -> None:
    tool = "list_dir" if spelling.endswith("held") else "read_file"
    refused = run_tool(project, tool, {"path": spelling})
    assert not refused.is_ok()
    assert "SECRET" not in (refused.error or "")


@pytest.mark.parametrize("tool", ["list_dir", "grep", "repo_map"])
def test_a_folder_spelling_does_not_open_the_held_out_folder(
    project: Path, tool: str
) -> None:
    args = {"path": "tests//held"}
    if tool == "grep":
        args["pattern"] = "SECRET"
    result = run_tool(project, tool, args)
    shown = result.unwrap().text if result.is_ok() else ""
    assert "SECRET" not in shown and "test_h" not in shown


def test_a_hard_link_to_a_held_out_check_is_not_read(project: Path) -> None:
    os.link(project / "tests" / "held" / "test_h.py", project / "peek.txt")
    refused = run_tool(project, "read_file", {"path": "peek.txt"})
    assert not refused.is_ok() and "held-out check" in (refused.error or "")
    found = run_tool(project, "grep", {"pattern": "SECRET_EXPECTED"})
    assert "SECRET" not in found.unwrap().text.split("\n", 2)[-1]


# ----------------------------------- the step's acceptance is the copy run


_COUNTED_RUN = _CountedRunner.run


class _Recorder(_CountedRunner):
    """Records where each run happened and what the folder held."""

    seen: list[dict[str, Any]] = []

    def run(self, argv, *, cwd, env, timeout_s):  # type: ignore[no-untyped-def]  # noqa: F811
        here = Path(cwd)
        _Recorder.seen.append(
            {
                "cwd": here,
                "held": (here / "tests" / "held" / "test_h.py").exists(),
            }
        )
        return _COUNTED_RUN(self, argv, cwd=cwd, env=env, timeout_s=timeout_s)


def _inside(path: Path, root: Path) -> bool:
    return root.resolve() in path.resolve().parents


def test_a_models_passing_run_is_never_the_steps_acceptance(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    # The model edits, runs the tests itself (they pass) and claims so. The
    # harness still runs its own check in the copy, and only that backs it.
    ws = _r11_workspace(tmp_path, fake_model_server, CLAIM, run_after=True)
    _grant(ws)
    _Recorder.seen = []
    monkeypatch.setattr(_CountedRunner, "run", _Recorder.run)
    events, runner, _asked = _r11_turn(ws, monkeypatch, [PASSED], ["y"])

    places = [s["cwd"] for s in _Recorder.seen]
    assert len(places) == 2, places
    assert not _inside(places[1], ws), "the acceptance run was not in a copy"
    check = _finished(events)["verification"]["claim_checks"][0]
    assert check["backed"] is True
    assert _unverified(events) == []


def test_the_harness_runs_its_check_at_every_step_without_a_claim(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    ws = _r11_workspace(tmp_path, fake_model_server, "Fixed add().")
    _grant(ws)
    _Recorder.seen = []
    monkeypatch.setattr(_CountedRunner, "run", _Recorder.run)
    _r11_turn(ws, monkeypatch, [PASSED], ["y"])

    assert [_inside(s["cwd"], ws) for s in _Recorder.seen] == [False]


def test_a_model_run_alone_backs_no_claim() -> None:
    from ract import claim_check, turn_summary

    claim = next(c for c, k in turn_summary.CLAIM_KINDS.items() if k == "tests")
    model = SimpleNamespace(
        runner="process", passed=True, argv=["pytest"], changes_unknown=""
    )
    checked = claim_check.evaluate(claim, "tests pass", [("tests", model, 3)], 3, "s")
    assert checked.backed is False


# ------------------------------------ held-out checks absent from the step


def test_held_out_checks_are_not_in_the_step_worktree(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    ws = _r11_workspace(tmp_path, fake_model_server, CLAIM, run_after=True)
    held = ws / "tests" / "held" / "test_h.py"
    held.parent.mkdir(parents=True)
    held.write_text("SECRET_EXPECTED = 42\n", encoding="utf-8")
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "verify:\n  held_out: [tests/held]\n",
        encoding="utf-8",
    )
    # Held-out checks are untracked and ignored by git.
    (ws / ".gitignore").write_text("tests/held/\n", encoding="utf-8")
    for args in (["add", "-A"], ["commit", "-qm", "held"]):
        subprocess.run(
            ["git", *args],
            cwd=ws,
            check=True,
            capture_output=True,
            env={
                **os.environ,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
        )
    _grant(ws)
    _Recorder.seen = []
    monkeypatch.setattr(_CountedRunner, "run", _Recorder.run)
    events, _runner, _asked = _r11_turn(ws, monkeypatch, [PASSED], ["y"])

    model = [s for s in _Recorder.seen if _inside(s["cwd"], ws)]
    copy = [s for s in _Recorder.seen if not _inside(s["cwd"], ws)]
    assert model and all(not s["held"] for s in model), _Recorder.seen
    assert copy and all(s["held"] for s in copy), _Recorder.seen
    # The step never records the removal: the operator's file is still there.
    assert held.read_text(encoding="utf-8") == "SECRET_EXPECTED = 42\n"
    assert _finished(events)["outcome"] == "done", _finished(events)


def test_the_verifier_tools_leave_out_held_out_output(
    project: Path,
    env: None,  # noqa: F811
) -> None:
    from ract.policy import tier3

    from tests.test_v7_r13_protected_files import _Echo

    _held(project, "tests/held", "tests/hidden")
    lint_rule = "    - id: lint", "      argv: [python, -m, ruff, check]"
    _grant_rule(project, chr(10).join(("[python, -m, pytest]", *lint_rule)))
    runner = _Echo()
    ctx = tier3.for_project(project, lambda facts: True, runner)
    with tier3.bound(ctx):
        result = run_tool(project, "run_lint", {"paths": [], "reason": "x"})
        named = run_tool(
            project, "run_lint", {"paths": ["tests/./held/x.py"], "reason": "x"}
        )
    assert result.is_ok(), result.error
    assert "test_secret" not in result.unwrap().text
    assert not named.is_ok() and "held-out check" in (named.error or "")


# --------------------------------- protected files changed by any route


def test_a_command_that_changes_a_protected_target_is_held(project: Path) -> None:
    step = Step(
        action="fix", provider_hint="local", expected_artifact="tests/test_calc.py"
    )
    asked: list[str] = []
    executor = _executor(project, lambda n, a: asked.append(n) or False)
    executor._tier2_cleared = {}
    approved = "def test_add():\n    assert True\n"
    # The operator approved this exact text through the tools.
    executor._tier2_cleared["tests/test_calc.py"] = hashlib.sha256(
        approved.encode("utf-8")
    ).hexdigest()
    assert Executor._hold_protected_write(executor, 0, step, approved) is None
    assert asked == []
    # A command then rewrote it: different bytes, so it is asked again.
    rewritten = approved + "# a hook rewrote this\n"
    held = Executor._hold_protected_write(executor, 0, step, rewritten)
    assert held is not None and not held.is_ok() and asked == ["write_file"]


def test_check_and_write_has_no_route_that_skips_the_hold() -> None:
    import inspect

    assert "gated" not in inspect.signature(Executor._check_and_write).parameters


def test_a_command_change_to_a_protected_file_is_held_without_a_target(
    project: Path,
) -> None:
    run = SimpleNamespace(changed_files=["tests/test_calc.py"], changes_unknown="")
    executor = _executor(project)
    held = Executor._hold_command_changes(executor, 0, [run])
    assert held is not None and "tests/test_calc.py" in (held.error or "")
    executor.tier_2_approver = lambda n, a: True
    assert Executor._hold_command_changes(executor, 0, [run]) is None
    plain = SimpleNamespace(changed_files=["src/calc.py"], changes_unknown="")
    executor.tier_2_approver = None
    assert Executor._hold_command_changes(executor, 0, [plain]) is None


def test_a_run_whose_changes_are_unknown_fails_closed(project: Path) -> None:
    run = SimpleNamespace(changed_files=[], changes_unknown="git status failed")
    executor = _executor(project, lambda n, a: True)
    held = Executor._hold_command_changes(executor, 0, [run])
    assert held is not None and "could not tell" in (held.error or "")


@pytest.mark.parametrize(
    "path",
    [
        "conftest.py",
        "tests/new/conftest.py",
        "pytest.ini",
        "tox.ini",
        "setup.cfg",
        "pyproject.toml",
        "package.json",
        "jest.config.js",
        "vitest.config.ts",
        ".mocharc.yml",
        "Makefile",
        ".github/dependabot.yml",
        "sub/ract.yaml",
    ],
)
def test_runner_and_build_configuration_is_tier_2_even_when_new(
    project: Path, path: str
) -> None:
    assert path_tier(project, path) is T2


@pytest.mark.parametrize(
    "path", ["pkg/foo_test.go", "spec/models/foo_spec.rb", "web/a.test.ts"]
)
def test_more_test_conventions_are_tier_2_when_they_exist(
    project: Path, path: str
) -> None:
    assert path_tier(project, path) is T1
    (project / path).parent.mkdir(parents=True, exist_ok=True)
    (project / path).write_text("x", encoding="utf-8")
    assert path_tier(project, path) is T2


@pytest.mark.parametrize(
    "spelling",
    ["tests/x/../test_calc.py", "src/../conftest.py"]
    + (
        ["tests/test_calc.py.", "TESTS/TEST_CALC.PY", "conftest.py.", "conftest.py "]
        if WINDOWS
        else []
    ),
)
def test_a_protected_path_spelled_another_way_is_still_tier_2(
    project: Path, spelling: str
) -> None:
    (project / "conftest.py").write_text("x", encoding="utf-8")
    assert path_tier(project, spelling) is T2


# ------------------------------------------- verify settings fail closed


@pytest.mark.parametrize(
    "config",
    [
        "verify:\n  heldout: [tests/held]\n",
        "verify:\n  held_out: [../x]\n",
        "verify:\n  held_out: tests/held\n",
        "verify: [tests]\n",
        "verify:\n  held_out: [tests\n",
    ],
)
def test_bad_verify_settings_refuse(tmp_path: Path, config: str) -> None:
    (tmp_path / "ract.yaml").write_text(config, encoding="utf-8")
    with pytest.raises(held_out.HeldOutConfigError):
        held_out.from_project(tmp_path)
    refused = run_tool(tmp_path, "list_dir", {"path": "."})
    assert not refused.is_ok() and "verify" in (refused.error or "")


def test_an_oversized_ract_yaml_refuses(tmp_path: Path) -> None:
    (tmp_path / "ract.yaml").write_bytes(b"#" * (held_out.CONFIG_CAP_BYTES + 2))
    with pytest.raises(held_out.HeldOutConfigError):
        held_out.from_project(tmp_path)


def test_a_run_with_bad_verify_settings_is_refused(tmp_path: Path) -> None:
    from ract.harness import Harness

    (tmp_path / "ract.yaml").write_text(
        "project:\n  name: p\nmanager_provider: local\nproviders:\n  local:\n"
        "    adapter: local_http\n    url: http://127.0.0.1:9/v1\n"
        "    model: m\nverify:\n  heldout: [tests]\n",
        encoding="utf-8",
    )
    built = Harness.from_config_path(tmp_path / "ract.yaml")
    assert not built.is_ok() and "verify" in (built.error or "")


# ---------------------------------------------- the copy on real projects


def test_the_copy_holds_dependency_folders_under_their_own_limit(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / "node_modules" / "lib").mkdir(parents=True)
    (project / "node_modules" / "lib" / "index.js").write_text("x", encoding="utf-8")
    (project / ".venv").mkdir()
    (project / ".venv" / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
    (project / ".env").write_text("API_KEY=x\n", encoding="utf-8")
    (project / "server.pem").write_text("k\n", encoding="utf-8")
    (project / "id.key").write_text("k\n", encoding="utf-8")
    monkeypatch.setattr(check_copy, "MAX_FILES", 8)
    with check_copy.snapshot(project, "t") as copy:
        assert copy.made, copy.reason
        assert copy.path is not None
        assert (copy.path / "node_modules" / "lib" / "index.js").is_file()
        assert (copy.path / ".venv" / "pyvenv.cfg").is_file()
        assert (copy.path / ".env").is_file()
        tracked = subprocess.run(
            ["git", "ls-files"], cwd=copy.path, capture_output=True, text=True
        ).stdout.split()
    assert "src/calc.py" in tracked
    for name in (".env", "server.pem", "id.key", "node_modules/lib/index.js"):
        assert name not in tracked, name
    monkeypatch.setattr(check_copy, "DEP_MAX_FILES", 1)
    with check_copy.snapshot(project, "t") as copy:
        assert not copy.made and "dependency" in copy.reason


def test_the_copy_takes_held_out_checks_from_the_project(
    project: Path, tmp_path: Path
) -> None:
    step = tmp_path / "step"
    (step / "src").mkdir(parents=True)
    (step / "src" / "calc.py").write_text("x = 1\n", encoding="utf-8")
    with check_copy.snapshot(step, "t", held_from=project) as copy:
        assert copy.path is not None
        held = copy.path / "tests" / "held" / "test_h.py"
        assert held.read_text(encoding="utf-8") == "SECRET_EXPECTED = 42\n"


def test_a_model_test_run_shows_no_held_out_path_in_any_spelling(
    project: Path,
    env: None,  # noqa: F811
) -> None:
    _grant_rule(project, "[python, -m, pytest]")
    result, runner = _model_run(project, [])
    assert result.is_ok(), result.error
    assert any(a.startswith("--ignore=") for a in runner.calls[0])
