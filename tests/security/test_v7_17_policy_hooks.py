"""V7-17 (spec WP2.2): a policy hook can deny or ask, never approve; its errors deny.

A hook with ``can_block: true`` in the pre phase prints one JSON object with a
``decision``. ``deny`` stops the step, ``ask`` needs an approval, ``allow`` changes
nothing. A non-zero exit, a timeout, invalid JSON, an unknown decision or too much
output is a denial. A hook without ``can_block`` is an observer: it can neither deny
nor approve. Hook files are read as hostile input, and hook output is redacted.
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


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _policy(hooks_dir: Path, name: str, command: list[str]) -> None:
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / f"pre_{name}.json").write_text(
        json.dumps(
            {"phase": "pre", "name": name, "command": command, "can_block": True}
        ),
        encoding="utf-8",
    )


def _says(decision: str, reason: str = "r") -> list[str]:
    return _py(
        f"print({json.dumps(json.dumps({'decision': decision, 'reason': reason}))})"
    )


def _execute(hooks: HookManager, approval=None):  # noqa: ANN001, ANN202
    executor = Executor(
        FakeRouter(FakeAdapter("mock", response_content="out")), hook_manager=hooks
    )
    plan = _make_plan(
        [Step(action="step one", provider_hint="mock", expected_artifact="one.txt")]
    )
    return executor.execute(intent="i", plan=plan, approval_callback=approval)


def test_a_policy_hook_deny_stops_the_step_with_its_reason(tmp_path: Path) -> None:
    _policy(tmp_path / "hooks", "guard", _says("deny", "no writes on Fridays"))
    result = _execute(HookManager(tmp_path / "hooks"))
    assert not result.is_ok()
    assert "policy hook guard" in (result.error or "") and "Fridays" in (
        result.error or ""
    )


def test_a_policy_hook_allow_does_not_skip_approval(tmp_path: Path) -> None:
    _policy(tmp_path / "hooks", "guard", _says("allow"))
    result = _execute(HookManager(tmp_path / "hooks"), approval=lambda step: False)
    assert not result.is_ok() and "Approval denied" in (result.error or "")


def test_a_policy_hook_allow_lets_an_approved_step_run(tmp_path: Path) -> None:
    _policy(tmp_path / "hooks", "guard", _says("allow"))
    assert _execute(HookManager(tmp_path / "hooks"), approval=lambda step: True).is_ok()


def test_a_policy_hook_ask_needs_an_approval(tmp_path: Path) -> None:
    _policy(tmp_path / "hooks", "guard", _says("ask", "touches the schema"))
    unattended = _execute(HookManager(tmp_path / "hooks"))
    assert not unattended.is_ok() and "schema" in (unattended.error or "")
    asked: list[str] = []
    approved = _execute(
        HookManager(tmp_path / "hooks"), approval=lambda step: asked.append("y") or True
    )
    assert (
        approved.is_ok() and len(asked) == 2
    )  # the step's approval, then the hook's ask
    refused = _execute(
        HookManager(tmp_path / "hooks"),
        approval=lambda step: not asked.append("n") and len(asked) < 4,
    )
    assert not refused.is_ok()


@pytest.mark.parametrize(
    "command",
    [
        _py("import sys; sys.exit(2)"),
        _py("print('not json')"),
        _py('print(\'{"decision": "approve"}\')'),
        _py("print('[1, 2]')"),
        _py(
            f'print(\'{{"decision": "allow", "reason": "\' + \'x\' * {hook_system.MAX_HOOK_OUTPUT_CHARS} + \'"}}\')'
        ),
    ],
    ids=["nonzero", "not-json", "unknown-decision", "not-an-object", "oversized"],
)
def test_a_policy_hook_error_denies(tmp_path: Path, command: list[str]) -> None:
    _policy(tmp_path / "hooks", "guard", command)
    result = _execute(HookManager(tmp_path / "hooks"))
    assert not result.is_ok() and "policy hook guard" in (result.error or "")


def test_a_policy_hook_timeout_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _policy(tmp_path / "hooks", "guard", _says("allow"))

    def timeout(*args: object, **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd="hook", timeout=30)

    monkeypatch.setattr(hook_system.subprocess, "run", timeout)
    result = _execute(HookManager(tmp_path / "hooks"))
    assert not result.is_ok() and "policy hook guard" in (result.error or "")


def test_an_observer_hook_cannot_deny_or_approve(tmp_path: Path) -> None:
    hooks = HookManager(tmp_path / "hooks")
    hooks.register("pre", "watcher", _says("deny", "observer says no"))
    assert _execute(hooks).is_ok()  # an observer's deny is only recorded
    assert not _execute(
        hooks, approval=lambda step: False
    ).is_ok()  # nor can it approve


def test_a_post_phase_hook_cannot_block(tmp_path: Path) -> None:
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    (hooks_dir / "post_after.json").write_text(
        json.dumps(
            {
                "phase": "post",
                "name": "after",
                "command": _says("deny"),
                "can_block": True,
            }
        ),
        encoding="utf-8",
    )
    assert _execute(HookManager(hooks_dir)).is_ok()


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ({"phase": "pre", "name": "x", "command": ["a"], "extra": 1}, "unknown keys"),
        ({"phase": "post", "name": "x", "command": ["a"]}, "phase"),
        ({"phase": "pre", "name": "../x", "command": ["a"]}, "plain name"),
        ({"phase": "pre", "name": "x", "command": "rm -rf /"}, "list of words"),
        (
            {"phase": "pre", "name": "x", "command": ["a"], "can_block": "yes"},
            "can_block",
        ),
    ],
)
def test_a_hook_file_outside_the_schema_is_not_run(
    tmp_path: Path, body: dict, why: str
) -> None:
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    (hooks_dir / "pre_x.json").write_text(json.dumps(body), encoding="utf-8")
    [result] = HookManager(hooks_dir).run_hooks("pre", {"intent": "i"})
    assert result["returncode"] == -2 and why in result["stderr"]


def test_an_oversized_hook_file_is_not_parsed(tmp_path: Path) -> None:
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    (hooks_dir / "pre_big.json").write_bytes(
        b" " * (hook_system.MAX_HOOK_FILE_BYTES + 1)
    )
    [result] = HookManager(hooks_dir).run_hooks("pre", {"intent": "i"})
    assert result["returncode"] == -2 and "larger than" in result["stderr"]


def test_hook_output_is_redacted_in_the_report(tmp_path: Path) -> None:
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"
    hooks = HookManager(tmp_path / "hooks")
    hooks.register("pre", "leaky", _py(f"print('{key}')"))
    result = _execute(hooks)
    assert result.is_ok()
    assert key not in json.dumps(result.unwrap().artifacts["hook_results"])
