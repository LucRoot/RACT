"""V7-17, step one: what hooks do today, pinned before policy hooks change it (spec WP2.2).

Today every hook is an observer. Pre-step and post-step hooks run with a scrubbed
environment and a 30-second timeout; their exit code, output and errors go into the
report's ``hook_results``; nothing an observer hook does or prints stops a step or
approves anything. A hook file that was not JSON was skipped, and one without a
``command`` key raised; V7-17 records both as not run (the last two tests), and a
refused pre-phase file that may be a policy hook denies.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ract import hook_system
from ract.executor import Executor
from ract.hook_system import HookManager
from ract.manager import Step
from tests.test_executor import FakeAdapter, FakeRouter, _make_plan


def _run(hooks: HookManager) -> dict:
    executor = Executor(
        FakeRouter(FakeAdapter("mock", response_content="out")), hook_manager=hooks
    )
    plan = _make_plan(
        [Step(action="step one", provider_hint="mock", expected_artifact="one.txt")]
    )
    result = executor.execute(intent="test intent", plan=plan)
    assert result.is_ok(), result.error
    return result.unwrap().artifacts


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_a_failing_pre_hook_does_not_stop_the_step(tmp_path: Path) -> None:
    hooks = HookManager(tmp_path / "hooks")
    hooks.register("pre", "fails", _py("import sys; sys.exit(3)"))
    artifacts = _run(hooks)
    [pre, post] = artifacts["hook_results"] + [None]
    assert pre["name"] == "fails" and pre["returncode"] == 3
    assert post is None  # no post hook registered


def test_a_hook_that_prints_deny_does_not_deny_today(tmp_path: Path) -> None:
    hooks = HookManager(tmp_path / "hooks")
    hooks.register(
        "pre", "says_deny", _py('print(\'{"decision": "deny", "reason": "no"}\')')
    )
    artifacts = _run(hooks)
    assert (
        artifacts["hook_results"][0]["stdout"].strip().startswith('{"decision": "deny"')
    )


def test_a_timed_out_hook_is_recorded_and_the_step_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hooks = HookManager(tmp_path / "hooks")
    hooks.register("pre", "slow", _py("pass"))

    def timeout(*args: object, **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd="hook", timeout=30)

    monkeypatch.setattr(hook_system, "_run_bounded", timeout)
    artifacts = _run(hooks)
    result = artifacts["hook_results"][0]
    assert result["returncode"] == -1 and "timed out" in result["stderr"]


def test_a_missing_hook_program_is_recorded_as_127(tmp_path: Path) -> None:
    hooks = HookManager(tmp_path / "hooks")
    hooks.register("pre", "missing", ["ract-no-such-program-v7-17"])
    artifacts = _run(hooks)
    assert artifacts["hook_results"][0]["returncode"] == 127


def test_a_hook_file_that_is_not_json_is_recorded_and_not_run(tmp_path: Path) -> None:
    """Changed by V7-17: it was skipped silently; it is now named in hook_results.

    A post-phase file here: a pre-phase file that is not JSON also denies the step
    (it may have been meant as a policy hook; see the security tests).
    """
    hooks = HookManager(tmp_path / "hooks")
    (tmp_path / "hooks" / "post_broken.json").write_text("{not json", encoding="utf-8")
    [result] = _run(hooks)["hook_results"]
    assert result["returncode"] == -2 and "not JSON" in result["stderr"]


def test_a_hook_file_without_a_command_is_refused_not_a_crash(tmp_path: Path) -> None:
    """Changed by V7-17: it raised KeyError and crashed the run; it is now refused."""
    hooks = HookManager(tmp_path / "hooks")
    (tmp_path / "hooks" / "pre_nocommand.json").write_text(
        json.dumps({"phase": "pre", "name": "nocommand"}), encoding="utf-8"
    )
    [result] = hooks.run_hooks("pre", {"intent": "i"})
    assert result["returncode"] == -2 and "command" in result["stderr"]
