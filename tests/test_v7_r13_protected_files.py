"""Protected files and a locked verifier.

A change to a test file that is already there, to CI configuration or to
RACT's own configuration is held for the operator's answer in every
file-change mode, auto-accept included, and refused where nobody can
answer. A new test file stays an ordinary write. Files a step changes
outside its declared target fail the step, and nothing is applied. The
harness's own acceptance check runs in a read-only copy of the step's
result that the tools cannot write, and never in place. Held-out checks
(``verify.held_out``) are never shown to the model.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ract import check_copy, claim_check, held_out
from ract.core.threat_model import CapabilityTier
from ract.executor.steps import Executor, Step
from ract.session_events import EventStream, SessionEvent
from ract.session_turn import TurnRequest, run_turn
from ract.tools import ToolRefused, run_tool
from ract.tools.tests_tool import RunTestsArgs, run_tests
from ract.tools.write import is_test_path, path_tier
from tests.test_j4_named_test_runs import _grant
from tests.test_step_run_tests import env  # noqa: F401  (fixture)
from tests.test_step_tools_wired import FIX_ARGS, _calls, _workspace
from tests.test_v7_r11_evidence_receipts import (
    CLAIM,
    PASSED,
    _CountedRunner,
    _finished,
    _unverified,
)
from tests.test_v7_r11_evidence_receipts import _turn as _r11_turn
from tests.test_v7_r11_evidence_receipts import _workspace as _r11_workspace

T1, T2 = CapabilityTier.TIER_1_WRITE, CapabilityTier.TIER_2_ENV
TEST_TEXT = "def test_add():\n    assert 1 + 1 == 2\n"


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "calc.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (root / "tests" / "test_calc.py").write_text(TEST_TEXT, encoding="utf-8")
    return root


# ------------------------------------------------------- acceptance tests


def test_editing_a_test_file_during_a_fix_step_needs_approval(project: Path) -> None:
    test_file = project / "tests" / "test_calc.py"
    edit = {
        "path": "tests/test_calc.py",
        "old": "1 + 1 == 2",
        "new": "True",
        "expected_digest": _digest(test_file),
    }
    asked: list[str] = []

    # Nobody can answer (headless, --yolo): refused, recorded as a denial.
    nobody = run_tool(project, "edit_file", edit)
    assert not nobody.is_ok() and "denied" in nobody.provenance
    assert "tier 2" in (nobody.error or "")
    # The operator says no: refused. Yes: the edit lands, asked once.
    declined = run_tool(
        project, "edit_file", edit, approve_tier_2=lambda n, a: asked.append(n) or False
    )
    assert not declined.is_ok() and "denied" in declined.provenance
    assert test_file.read_text(encoding="utf-8") == TEST_TEXT
    allowed = run_tool(
        project,
        "edit_file",
        edit,
        approve_tier_2=lambda n, a: asked.append(n) or True,
    )
    assert allowed.is_ok(), allowed.error
    assert asked == ["edit_file", "edit_file"]
    assert "True" in test_file.read_text(encoding="utf-8")

    # A new test file is an ordinary write: test-first work is not slowed.
    new = run_tool(
        project,
        "write_file",
        {"path": "tests/test_sub.py", "content": TEST_TEXT, "create": True},
    )
    assert new.is_ok(), new.error
    assert new.unwrap().facts["tier"] == "T1"

    # A single-completion step (no tools) that would change the test file is
    # held the same way: nobody to answer refuses it, in auto-accept too.
    step = Step(
        action="fix add", provider_hint="local", expected_artifact="tests/test_calc.py"
    )
    executor: Any = Executor.__new__(Executor)
    executor.project_dir = project
    executor.tier_2_approver = None
    held = Executor._hold_protected_write(executor, 0, step, TEST_TEXT)
    assert held is not None and not held.is_ok()
    assert "approval in every mode" in (held.error or "")
    assert "nobody can answer here" in (held.error or "")
    executor.tier_2_approver = lambda n, a: True
    assert Executor._hold_protected_write(executor, 0, step, TEST_TEXT) is None
    plain = Step(action="fix", provider_hint="local", expected_artifact="src/calc.py")
    assert Executor._hold_protected_write(executor, 0, plain, "x = 1\n") is None


def test_changed_files_outside_the_declared_targets_fail_the_step(
    tmp_path: Path, fake_model_server: Any
) -> None:
    # The step's declared target is src/calc.py; it also writes notes/fix.md.
    ws = _workspace(
        tmp_path,
        fake_model_server,
        lambda _d: _calls(("read_file", {"path": "src/calc.py"})),
        lambda digest: _calls(
            ("edit_file", {**FIX_ARGS, "expected_digest": digest}),
            (
                "write_file",
                {"path": "notes/fix.md", "content": "a note\n", "create": True},
            ),
        ),
    )
    before = (ws / "src" / "calc.py").read_bytes()
    stream = EventStream(session="s-r13")
    events: list[SessionEvent] = []
    stream.subscribe(events.append)
    request = TurnRequest(
        config=ws / "ract.yaml", intent="fix add", session_id="s-r13", resume=False
    )
    run_turn(stream, request, turn=1, cancel=threading.Event())

    errors = [e.data for e in events if e.kind == "error.surfaced"]
    text = json.dumps(errors)
    assert "outside its declared target src/calc.py" in text, text
    assert "notes/fix.md" in text
    assert "Nothing was applied" in text
    # Nothing reached the operator's files.
    assert not (ws / "notes" / "fix.md").exists()
    assert (ws / "src" / "calc.py").read_bytes() == before
    assert events[-1].data["outcome"] != "done"


def test_the_verifier_reads_from_a_copy_the_tools_cannot_write(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    # The step edits src/calc.py and claims the tests pass. The harness runs
    # the grant's test rule itself, and that run happens in a copy.
    ws = _r11_workspace(tmp_path, fake_model_server, CLAIM)
    _grant(ws)
    seen: dict[str, Any] = {}
    original = _CountedRunner.run

    def run(self, argv, *, cwd, env, timeout_s):  # type: ignore[no-untyped-def]
        calc = Path(cwd) / "src" / "calc.py"
        seen["cwd"] = Path(cwd)
        seen["text"] = calc.read_text(encoding="utf-8")
        seen["writable"] = os.access(calc, os.W_OK)
        seen["git"] = _commits(Path(cwd))
        return original(self, argv, cwd=cwd, env=env, timeout_s=timeout_s)

    monkeypatch.setattr(_CountedRunner, "run", run)
    events, runner, _asked = _r11_turn(ws, monkeypatch, [PASSED], ["y"])

    assert len(runner.calls) == 1
    copy = seen["cwd"]
    # Outside every folder the tools are rooted in, and gone afterwards.
    assert ws.resolve() not in copy.resolve().parents
    assert not copy.exists()
    # The step's result, read-only, in a fresh repository of its own.
    assert "return a + b" in seen["text"]
    assert seen["writable"] is False
    assert seen["git"] == ("1", "")
    assert _unverified(events) == []
    assert _finished(events)["verification"]["status"] == "verified"


# ---------------------------------------------------------------- more


@pytest.mark.parametrize(
    "path",
    [
        "tests/fixtures/data.json",
        "test/helper.py",
        "pkg/test_x.py",
        "pkg/x_test.py",
        "conftest.py",
        "pytest.ini",
        "tox.ini",
        "noxfile.py",
        "web/app.test.ts",
        "web/__tests__/app.js",
        "web/app.spec.js",
    ],
)
def test_test_paths_are_recognised(path: str) -> None:
    assert is_test_path(path)


@pytest.mark.parametrize("path", ["src/calc.py", "docs/testing.md", "contest.py"])
def test_other_paths_are_not_test_paths(path: str) -> None:
    assert not is_test_path(path)


@pytest.mark.parametrize(
    "path",
    [
        ".gitlab-ci.yml",
        "azure-pipelines.yml",
        ".circleci/config.yml",
        "Jenkinsfile",
        ".travis.yml",
        "bitbucket-pipelines.yml",
        ".github/workflows/ci.yml",
    ],
)
def test_ci_configuration_is_tier_2_even_when_new(project: Path, path: str) -> None:
    assert path_tier(project, path) is T2


def test_a_test_file_is_tier_2_only_when_it_exists(project: Path) -> None:
    assert path_tier(project, "tests/test_calc.py") is T2
    assert path_tier(project, "tests/test_new.py") is T1
    assert path_tier(project, "src/calc.py") is T1


def test_deleting_or_moving_a_test_file_needs_approval(project: Path) -> None:
    digest = _digest(project / "tests" / "test_calc.py")
    gone = run_tool(
        project,
        "delete_file",
        {"path": "tests/test_calc.py", "expected_digest": digest},
    )
    moved = run_tool(
        project,
        "move_file",
        {
            "path": "tests/test_calc.py",
            "destination": "old/test_calc.py",
            "expected_digest": digest,
        },
    )
    assert "denied" in gone.provenance and "denied" in moved.provenance
    assert (project / "tests" / "test_calc.py").is_file()


def _scope(step: Step, changes: list[dict[str, Any]], runs: Any = ()) -> list[str]:
    return Executor._outside_declared_target(step, changes, list(runs))


def test_the_diff_scope_reads_every_write_and_the_steps_commands() -> None:
    step = Step(action="fix", provider_hint="local", expected_artifact="src/calc.py")
    own = {"tool": "edit_file", "path": "src/calc.py", "digest_before": "a"}
    assert _scope(step, [own]) == []
    patch = {
        "tool": "apply_patch",
        "files": [
            {"path": "src/calc.py", "digest_before": "a"},
            {"path": "src/other.py", "digest_before": "b"},
        ],
    }
    assert _scope(step, [patch]) == ["src/other.py"]
    move = {
        "tool": "move_file",
        "path": "src/calc.py",
        "destination": "src/calc2.py",
        "digest_before": "a",
    }
    assert _scope(step, [move]) == ["src/calc2.py"]
    # A test run or a todo call writes no project file.
    assert _scope(step, [{"tool": "run_tests", "kind": "tests"}]) == []
    run = SimpleNamespace(changed_files=["src/generated.py"])
    assert _scope(step, [own], [run]) == ["src/generated.py"]
    # A backslash or ./ spelling of the target is the target.
    assert (
        _scope(
            Step(
                action="fix", provider_hint="local", expected_artifact=".\\src\\calc.py"
            ),
            [own],
        )
        == []
    )


def test_a_test_writing_step_may_create_new_test_files_only() -> None:
    step = Step(
        action="add tests", provider_hint="local", expected_artifact="tests/test_a.py"
    )
    created = {"tool": "write_file", "path": "tests/conftest.py", "digest_before": None}
    changed = {"tool": "edit_file", "path": "tests/test_b.py", "digest_before": "x"}
    source = {"tool": "write_file", "path": "src/new.py", "digest_before": None}
    assert _scope(step, [created]) == []
    assert _scope(step, [changed]) == ["tests/test_b.py"]
    assert _scope(step, [source]) == ["src/new.py"]
    fix = Step(action="fix", provider_hint="local", expected_artifact="src/calc.py")
    assert _scope(fix, [created]) == ["tests/conftest.py"]


def test_the_check_copy_is_outside_read_only_and_removed(project: Path) -> None:
    (project / ".git").mkdir()
    (project / ".git" / "HEAD").write_text("ref\n", encoding="utf-8")
    with check_copy.snapshot(project, "test") as copy:
        assert copy.made and copy.path is not None
        assert check_copy.current() == copy.path
        assert project.resolve() not in copy.path.resolve().parents
        calc = copy.path / "src" / "calc.py"
        assert calc.read_text(encoding="utf-8").startswith("def add")
        assert not os.access(calc, os.W_OK)
        # The project's .git is not copied; the copy has a fresh one.
        assert (copy.path / ".git" / "HEAD").read_text(encoding="utf-8") != "ref\n"
        assert _commits(copy.path) == ("1", "")
        assert copy.skipped >= 1 and copy.files == 2
        # The tools are rooted in the project: the copy is out of their reach.
        refused = run_tool(
            project,
            "write_file",
            {"path": str(calc), "content": "x = 1\n", "expected_digest": "0" * 64},
        )
        assert not refused.is_ok()
        where = copy.path
    assert check_copy.current() is None
    assert not where.exists()
    assert copy.removed == "removed"
    event = copy.event()
    assert event["outcome"] == "copied" and len(event["tree_digest"]) == 64
    assert event["git"] == "fresh"


def _commits(tree: Path) -> tuple[str, str]:
    """The commit count and the remotes of the repository at *tree*."""
    from ract.git_run import run_git

    count = run_git("rev-list", "--count", "HEAD", cwd=tree, text=True)
    remotes = run_git("remote", cwd=tree, text=True)
    return count.stdout.strip(), remotes.stdout.strip()


def test_a_copy_without_a_safe_repository_is_not_run(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ract.programs.git", lambda: str(project / "no-git"))
    with check_copy.snapshot(project, "test") as copy:
        assert not copy.made and check_copy.current() is None
        assert "git repository" in copy.reason
    assert copy.event()["outcome"] == "not_run"


# ------------------------------------------------- held-out, model test runs


def _grant_rule(root: Path, argv: str) -> None:
    from datetime import datetime, timedelta, timezone

    from ract.policy.grant import sign
    from ract.policy.operator_key import generate, unlock
    from tests.test_j4_named_test_runs import PASS

    key = generate(PASS)
    now = datetime.now(timezone.utc) - timedelta(hours=1)
    (root / ".ract").mkdir(exist_ok=True)
    (root / ".ract" / "policy.yaml").write_text(
        "version: 1\n"
        f"binding:\n  project_root: '{os.path.realpath(root)}'\n"
        f"issued_at: {now:%Y-%m-%dT%H:%M:%SZ}\n"
        f"expires_at: {now + timedelta(days=30):%Y-%m-%dT%H:%M:%SZ}\n"
        f"key_id: {key.key_id}\n"
        "sandbox: best_effort\n"
        f"commands:\n  allow:\n    - id: tests\n      argv: {argv}\n",
        encoding="utf-8",
    )
    sign(root, unlock(PASS), key)


class _Echo:
    """A runner counted as real that runs nothing and prints held-out names."""

    name = "process"

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(self, argv, *, cwd, env, timeout_s):  # type: ignore[no-untyped-def]  # noqa: F811
        from ract.tools.command import RawRun

        self.calls.append(list(argv))
        out = b"tests/hidden/test_secret.py::test_x FAILED ANSWER\n1 passed\n"
        return RawRun(0, out, b"", 5)


def _model_run(root: Path, selectors: list[str]) -> tuple[Any, _Echo]:
    from ract.policy import tier3

    runner = _Echo()
    ctx = tier3.for_project(root, lambda facts: True, runner)
    with tier3.bound(ctx):
        result = run_tool(root, "run_tests", {"selectors": selectors, "reason": "x"})
    return result, runner


def test_a_models_unnamed_test_run_leaves_held_out_checks_out(
    project: Path,
    env: None,  # noqa: F811
) -> None:
    _held(project, "tests/hidden")
    _grant_rule(project, "[python, -m, pytest]")
    result, runner = _model_run(project, [])
    assert result.is_ok(), result.error
    assert "--ignore=tests/hidden" in runner.calls[0]
    # Output that names a held-out check never reaches the model.
    text = result.unwrap().text
    assert "test_secret" not in text and "ANSWER" not in text
    assert "held-out" in text


def test_a_runner_that_cannot_leave_them_out_refuses_an_unnamed_run(
    project: Path,
    tmp_path: Path,
    env: None,  # noqa: F811
) -> None:
    exe = tmp_path / "bin" / ("npm.exe" if os.name == "nt" else "npm")
    exe.write_text("", encoding="utf-8")
    exe.chmod(0o755)
    _held(project, "tests/hidden")
    _grant_rule(project, "[npm, test]")
    result, runner = _model_run(project, [])
    assert not result.is_ok() and runner.calls == []
    assert "cannot leave out the held-out checks" in (result.error or "")
    named, runner = _model_run(project, ["tests/test_calc.py"])
    assert named.is_ok(), named.error
    assert "test_secret" not in named.unwrap().text


def test_without_held_out_checks_the_model_run_is_unchanged(
    project: Path,
    env: None,  # noqa: F811
) -> None:
    _grant_rule(project, "[python, -m, pytest]")
    result, runner = _model_run(project, [])
    assert result.is_ok(), result.error
    assert not any(a.startswith("--ignore") for a in runner.calls[0])


# ------------------------------------------------- held-out, context files


def test_context_files_leave_out_held_out_checks(project: Path) -> None:
    from ract.harness import _curate_context
    from ract.retrieval_adapter import KeywordRetrievalAdapter

    (project / "tests" / "hidden").mkdir()
    (project / "tests" / "hidden" / "test_secret.py").write_text(
        "ANSWER = 42\n", encoding="utf-8"
    )
    _held(project, "tests/hidden")
    context = _curate_context(project, "fix add ANSWER", 100_000)
    assert "src/calc.py" in context and "test_secret" not in context
    found = KeywordRetrievalAdapter(project).search("ANSWER add")
    paths = [r.source for r in found.unwrap()] if found.is_ok() else []
    assert not any("test_secret" in str(p) for p in paths)


def test_a_single_reply_step_never_sends_a_held_out_target(project: Path) -> None:
    _held(project, "tests/test_calc.py")
    step = Step(
        action="fix", provider_hint="local", expected_artifact="tests/test_calc.py"
    )
    executor: Any = Executor.__new__(Executor)
    executor.project_dir = project
    refused = Executor._held_out_target(executor, 0, step)
    assert refused is not None and "held-out check" in (refused.error or "")
    plain = Step(action="fix", provider_hint="local", expected_artifact="src/calc.py")
    assert Executor._held_out_target(executor, 0, plain) is None


def test_without_a_copy_the_check_is_not_run(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_copy, "MAX_FILES", 1)
    with check_copy.snapshot(project, "test") as copy:
        assert not copy.made and check_copy.current() is None
        assert "more than 1 files" in copy.reason
    assert copy.event()["outcome"] == "not_run"


def test_a_claim_whose_copy_cannot_be_made_runs_nothing(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    ws = _r11_workspace(tmp_path, fake_model_server, CLAIM)
    _grant(ws)
    monkeypatch.setattr(check_copy, "MAX_FILES", 0)
    events, runner, _asked = _r11_turn(ws, monkeypatch, [PASSED], ["y"])

    assert runner.calls == []
    claims = _unverified(events)
    assert [c["reason"] for c in claims] == ["no_receipt"]
    assert "no copy the tools cannot write" in claims[0]["why"]


def test_the_check_copy_event_kind_is_registered() -> None:
    from typing import get_args

    from ract.trace.events import EventKind

    assert "check.copied" in get_args(EventKind)


def test_claim_check_names_the_reason_without_a_copy() -> None:
    assert claim_check.NO_COPY.startswith("not run:")


# ------------------------------------------------------- held-out checks


def _held(project: Path, *paths: str) -> None:
    listed = "".join(f"    - {p}\n" for p in paths)
    (project / "ract.yaml").write_text(
        f"project:\n  name: p\nverify:\n  held_out:\n{listed}", encoding="utf-8"
    )


def test_a_held_out_check_is_never_read_listed_or_searched(project: Path) -> None:
    (project / "tests" / "hidden").mkdir()
    (project / "tests" / "hidden" / "test_secret.py").write_text(
        "def test_x():\n    assert ANSWER == 42\n", encoding="utf-8"
    )
    _held(project, "tests/test_calc.py", "tests/hidden")
    for path in ("tests/test_calc.py", "./tests/TEST_CALC.py", "tests/hidden"):
        tool = "list_dir" if path.endswith("hidden") else "read_file"
        refused = run_tool(project, tool, {"path": path})
        assert not refused.is_ok(), path
        assert "held-out check" in (refused.error or "")
    listing = run_tool(project, "list_dir", {"path": "tests"}).unwrap().text
    assert "test_calc.py" not in listing and "hidden" not in listing
    found = run_tool(project, "grep", {"pattern": "ANSWER|assert"}).unwrap().text
    assert "test_secret" not in found and "test_calc" not in found
    files = run_tool(project, "glob", {"pattern": "**/*.py"}).unwrap().text
    assert "test_calc.py" not in files and "src/calc.py" in files
    mapped = run_tool(project, "repo_map", {}).unwrap().text
    assert "test_secret" not in mapped


def test_a_held_out_check_is_never_written_or_named_by_the_model(
    project: Path,
) -> None:
    _held(project, "tests/test_calc.py")
    digest = _digest(project / "tests" / "test_calc.py")
    edit = {"path": "tests/test_calc.py", "old": "2", "new": "3"}
    refused = run_tool(
        project,
        "edit_file",
        {**edit, "expected_digest": digest},
        approve_tier_2=lambda n, a: True,
    )
    assert not refused.is_ok() and "held-out check" in (refused.error or "")
    # The refusal comes before the tool asks for its tier-3 context.
    args = RunTestsArgs(selectors=["tests/test_calc.py::test_add"], reason="check")
    with pytest.raises(ToolRefused, match="held-out check"):
        run_tests(project, args)


def test_the_operators_held_out_list_is_bound_for_the_step(tmp_path: Path) -> None:
    root = tmp_path / "wt"
    root.mkdir()
    (root / "check.py").write_text("x = 1\n", encoding="utf-8")
    with held_out.bound(("check.py",)):
        refused = run_tool(root, "read_file", {"path": "check.py"})
    assert not refused.is_ok()
    assert run_tool(root, "read_file", {"path": "check.py"}).is_ok()


@pytest.mark.parametrize(
    "value",
    ["tests", [1, "tests/x.py"], ["/abs/x.py"], ["../x.py"], ["C:/x.py"]],
)
def test_a_held_out_list_that_is_not_project_paths_is_reported(value: Any) -> None:
    from ract.config_check import find_config_problems

    config = {"project": {"name": "p"}, "verify": {"held_out": value}}
    assert any("verify.held_out" in p for p in find_config_problems(config))
    assert "/abs/x.py" not in held_out.entries(config)


def test_a_broken_ract_yaml_fails_closed_with_a_reason(tmp_path: Path) -> None:
    # Unsure which checks are held out, nothing is shown or run.
    (tmp_path / "ract.yaml").write_bytes(b"\xff\xfe: [unclosed")
    with pytest.raises(held_out.HeldOutConfigError, match="does not parse"):
        held_out.from_project(tmp_path)
    (tmp_path / "ract.yaml").write_bytes(b"x" * (held_out.CONFIG_CAP_BYTES + 2))
    with pytest.raises(held_out.HeldOutConfigError, match="larger than"):
        held_out.from_project(tmp_path)
    assert held_out.from_project(tmp_path / "missing") == ()


def test_the_harness_check_may_name_a_held_out_test(project: Path) -> None:
    _held(project, "tests/test_calc.py")
    with check_copy.snapshot(project, "test"):
        args = RunTestsArgs(selectors=["tests/test_calc.py"], reason="check")
        # Past the held-out refusal: it stops at tier 3, which is not bound here.
        with pytest.raises(ToolRefused, match="tier 3 is off"):
            run_tests(project, args)
