"""V7-17 (spec WP2.2): a policy hook can deny or ask, never approve; its errors deny.

A hook with ``can_block: true`` in the pre phase prints one JSON object with a
``decision``. ``deny`` stops the step, ``ask`` needs an approval, ``allow`` changes
nothing. A non-zero exit, a timeout, invalid JSON, an unknown decision or too much
output is a denial. A hook without ``can_block`` is an observer: it can neither deny
nor approve. Hook files are read as hostile input, and hook output is redacted.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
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
            {
                "phase": "pre",
                "name": name,
                "command": command,
                "can_block": True,
                "permissions": {"env": [], "executes": True},
            }
        ),
        encoding="utf-8",
    )


def _says(decision: str, reason: str = "r") -> list[str]:
    return _py(
        f"print({json.dumps(json.dumps({'decision': decision, 'reason': reason}))})"
    )


def _execute(hooks: HookManager, approval=None, question=None):  # noqa: ANN001, ANN202
    executor = Executor(
        FakeRouter(FakeAdapter("mock", response_content="out")), hook_manager=hooks
    )
    executor.policy_question = question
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


def test_a_policy_hook_ask_is_its_own_question(tmp_path: Path) -> None:
    """The step's approval callback never answers an ask (yolo, review, plan)."""
    _policy(tmp_path / "hooks", "guard", _says("ask", "touches the schema"))
    always_yes = lambda step: True  # noqa: E731  (what --yolo and an approved plan do)
    no_one = _execute(HookManager(tmp_path / "hooks"), approval=always_yes)
    assert not no_one.is_ok() and "schema" in (no_one.error or "")
    asked: list[str] = []
    yes = _execute(
        HookManager(tmp_path / "hooks"),
        approval=always_yes,
        question=lambda q: asked.append(q) or True,
    )
    assert yes.is_ok()
    assert len(asked) == 1 and "policy hook guard" in asked[0] and "schema" in asked[0]
    no = _execute(
        HookManager(tmp_path / "hooks"), approval=always_yes, question=lambda q: False
    )
    assert not no.is_ok()


def test_ask_operator_asks_no_one_without_a_terminal() -> None:
    assert (
        hook_system.ask_operator("Run it anyway? [y/N] ", kind="policy_ask") is None
    )  # pytest has no terminal


class _Tty:
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(
    ("typed", "expected"), [("y", True), (" YES ", True), ("n", False), ("", False)]
)
def test_ask_operator_takes_the_answer_typed_at_a_terminal(
    monkeypatch: pytest.MonkeyPatch, typed: str, expected: bool
) -> None:
    from ract import console_interrupt, turn_context

    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)
    monkeypatch.setattr(turn_context, "has_reporter", lambda: False)
    monkeypatch.setattr(console_interrupt, "read_line", lambda question: typed)
    assert (
        hook_system.ask_operator("Run it anyway? [y/N] ", kind="policy_ask") is expected
    )


def test_ask_operator_drops_typed_ahead_keys_before_it_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import console_interrupt, turn_context

    order: list[str] = []
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)
    monkeypatch.setattr(turn_context, "has_reporter", lambda: False)
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: order.append("drop"))

    def answer(question: str) -> str:
        order.append("read")
        return "n"

    monkeypatch.setattr(console_interrupt, "read_line", answer)
    assert hook_system.ask_operator("Run it anyway? [y/N] ", kind="policy_ask") is False
    assert order == ["drop", "read"]


def test_deeply_nested_json_is_refused_not_a_crash(tmp_path: Path) -> None:
    """json.loads raises RecursionError on deep nesting."""
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    (hooks_dir / "pre_deep.json").write_text("[" * 3000, encoding="utf-8")
    result = _execute(HookManager(hooks_dir))
    assert not result.is_ok() and "refused" in (result.error or "")
    _policy(tmp_path / "hooks2", "deep", _py("print('[' * 3000)"))
    result = _execute(HookManager(tmp_path / "hooks2"))
    assert not result.is_ok() and "policy hook deep" in (result.error or "")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are POSIX only")
def test_a_refused_pipe_is_not_opened(tmp_path: Path) -> None:
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    os.mkfifo(hooks_dir / "pre_pipe.json")
    started = time.monotonic()
    result = _execute(HookManager(hooks_dir))
    assert time.monotonic() - started < 20
    assert not result.is_ok() and "refused" in (result.error or "")


def test_ask_operator_refuses_on_end_of_input(monkeypatch: pytest.MonkeyPatch) -> None:
    from ract import console_interrupt, turn_context

    def eof(question: str) -> str:
        raise EOFError

    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)
    monkeypatch.setattr(turn_context, "has_reporter", lambda: False)
    monkeypatch.setattr(console_interrupt, "read_line", eof)
    assert hook_system.ask_operator("Run it anyway? [y/N] ", kind="policy_ask") is False


def test_ask_operator_asks_no_one_when_a_caller_takes_the_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import console_interrupt, turn_context

    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)
    monkeypatch.setattr(turn_context, "has_reporter", lambda: True)
    monkeypatch.setattr(console_interrupt, "read_line", lambda question: "y")
    assert hook_system.ask_operator("Run it anyway? [y/N] ", kind="policy_ask") is None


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

    monkeypatch.setattr(hook_system, "_run_bounded", timeout)
    result = _execute(HookManager(tmp_path / "hooks"))
    assert not result.is_ok() and "policy hook guard" in (result.error or "")


def test_an_observer_hook_cannot_deny_or_approve(tmp_path: Path) -> None:
    hooks = HookManager(tmp_path / "hooks")
    hooks.register("pre", "watcher", _says("deny", "observer says no"))
    assert _execute(hooks).is_ok()  # an observer's deny is only recorded
    # Nor can it approve: a policy hook asks, an observer prints allow, no one answers.
    hooks.register("pre", "watcher", _says("allow", "observer says yes"))
    _policy(tmp_path / "hooks", "guard", _says("ask", "needs a person"))
    assert not _execute(hooks, approval=lambda step: True).is_ok()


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


def test_a_refused_policy_file_still_guards(tmp_path: Path) -> None:
    """a policy file that fails the schema denies, it does not fail open."""
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    (hooks_dir / "pre_guard.json").write_text(
        json.dumps(
            {"phase": "pre", "name": "guard", "command": ["a"], "can_block": "true"}
        ),
        encoding="utf-8",
    )
    result = _execute(HookManager(hooks_dir))
    assert not result.is_ok() and "refused" in (result.error or "")


def test_a_broken_observer_file_does_not_stop_the_step(tmp_path: Path) -> None:
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    (hooks_dir / "pre_watch.json").write_text(
        json.dumps({"phase": "pre", "name": "watch", "can_block": False}),
        encoding="utf-8",
    )
    (hooks_dir / "post_late.json").write_text("{not json", encoding="utf-8")
    assert _execute(HookManager(hooks_dir)).is_ok()


@pytest.mark.parametrize(
    "raw",
    [
        b"{not json",
        json.dumps({"phase": "pre", "name": "guard", "can_block": True}).encode(
            "utf-16"
        ),
        b'{"phase": "pre", "name": "guard", "can_\\u0062lock": true}',
        b'{"phase": "pre", "name": "guard", "pad": "'
        + b"x" * (17 * 1024)
        + b'", "can_block": true}',
        json.dumps({"phase": "pre", "name": "guard", "can_block": 1}).encode(),
    ],
    ids=["not-json", "utf-16", "escaped-key", "past-16-kib", "not-a-bool"],
)
def test_a_refused_pre_file_denies_unless_surely_an_observer(
    tmp_path: Path, raw: bytes
) -> None:
    """a refused pre-phase file fails closed, whatever hides can_block."""
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    (hooks_dir / "pre_guard.json").write_bytes(raw)
    result = _execute(HookManager(hooks_dir))
    assert not result.is_ok() and "refused" in (result.error or "")


def test_a_refused_utf16_observer_file_does_not_deny(tmp_path: Path) -> None:
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    (hooks_dir / "pre_watch.json").write_bytes(
        json.dumps({"phase": "pre", "name": "watch", "command": ["x"]}).encode("utf-16")
    )
    result = _execute(HookManager(hooks_dir))
    assert result.is_ok()
    [record] = result.unwrap().artifacts["hook_results"]
    assert record["returncode"] == -2 and "not JSON" in record["stderr"]


@pytest.mark.parametrize(
    "command", [["a\u0000b"], ["."]], ids=["null-byte", "a-folder"]
)
def test_a_command_that_cannot_start_is_recorded_not_a_crash(
    tmp_path: Path, command: list[str]
) -> None:
    hooks = HookManager(tmp_path / "hooks")
    hooks.register("pre", "odd", command)
    result = _execute(hooks)
    assert result.is_ok()
    [record] = result.unwrap().artifacts["hook_results"]
    assert record["returncode"] in (126, 127)


def test_a_policy_command_that_cannot_start_denies(tmp_path: Path) -> None:
    _policy(tmp_path / "hooks", "guard", ["a\u0000b"])
    assert not _execute(HookManager(tmp_path / "hooks")).is_ok()


def test_output_past_the_cap_stops_the_hook(tmp_path: Path) -> None:
    hooks = HookManager(tmp_path / "hooks")
    hooks.register(
        "pre", "flood", _py("import sys\nwhile True: sys.stdout.write('x' * 65536)")
    )
    result = _execute(hooks)
    assert result.is_ok()
    [record] = result.unwrap().artifacts["hook_results"]
    assert "output cap" in record["stdout"]
    assert len(record["stdout"]) < hook_system.MAX_HOOK_OUTPUT_CHARS + 200


def test_undecodable_output_is_recorded(tmp_path: Path) -> None:
    hooks = HookManager(tmp_path / "hooks")
    hooks.register(
        "pre",
        "bytes",
        _py("import sys; sys.stdout.buffer.write(bytes([255, 254, 10]))"),
    )
    assert _execute(hooks).is_ok()


def test_the_file_name_and_the_hook_name_are_one_name(tmp_path: Path) -> None:
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    (hooks_dir / "pre_a.json").write_text(
        json.dumps({"phase": "pre", "name": "b", "command": ["x"]}), encoding="utf-8"
    )
    [record] = HookManager(hooks_dir).run_hooks("pre", {"intent": "i"})
    assert record["returncode"] == -2 and "file name" in record["stderr"]


def test_a_hook_gets_no_terminal_on_stdin(tmp_path: Path) -> None:
    """a hook cannot type into a later prompt of the operator's."""
    hooks = HookManager(tmp_path / "hooks")
    # On Windows the empty device reports isatty(); a console input has a console mode.
    code = (
        "import os, sys\n"
        "if os.name == 'nt':\n"
        "    import ctypes, msvcrt\n"
        "    mode = ctypes.c_uint()\n"
        "    handle = msvcrt.get_osfhandle(sys.stdin.fileno())\n"
        "    console = bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))\n"
        "else:\n"
        "    console = sys.stdin.isatty()\n"
        "print(console, repr(sys.stdin.read()))\n"
        "print(os.getsid(0) == os.getpid() if hasattr(os, 'getsid') else True)"
    )
    hooks.register("pre", "probe", _py(code))
    [record] = hooks.run_hooks("pre", {"intent": "i"})
    assert record["returncode"] == 0, record["stderr"]
    assert record["stdout"].split() == ["False", "''", "True"]


def test_a_hook_has_no_console_of_the_operators_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.executor import process_group

    seen: list[int] = []
    spawn = process_group.spawn

    def spy(argv, **kwargs):  # noqa: ANN001, ANN003, ANN202
        seen.append(kwargs.get("extra_creationflags", 0))
        return spawn(argv, **kwargs)

    monkeypatch.setattr(process_group, "spawn", spy)
    hooks = HookManager(tmp_path / "hooks")
    hooks.register("pre", "probe", _py("pass"))
    hooks.run_hooks("pre", {"intent": "i"})
    assert seen == [getattr(subprocess, "CREATE_NO_WINDOW", 0)]


def _alive(pid: int) -> bool:
    from ract.executor.process_identity import current_identity

    return current_identity(pid) is not None


def test_a_child_the_hook_leaves_behind_is_stopped_and_the_output_kept(
    tmp_path: Path,
) -> None:
    """the output is kept and the tree is stopped, no reader waits on the child."""
    hooks = HookManager(tmp_path / "hooks")
    code = (
        "import subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print('child', child.pid, flush=True)"
    )
    hooks.register("pre", "leaver", _py(code))
    started = time.monotonic()
    [record] = hooks.run_hooks("pre", {"intent": "i"})
    assert time.monotonic() - started < 20
    assert record["returncode"] == 0, record["stderr"]
    words = record["stdout"].split()
    assert words[0] == "child"
    pid = int(words[1])
    deadline = time.monotonic() + 10
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _alive(pid)


def test_a_real_timeout_stops_the_hook_and_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook_system, "HOOK_TIMEOUT_SECONDS", 1)
    _policy(tmp_path / "hooks", "slow", _py("import time; time.sleep(60)"))
    started = time.monotonic()
    result = _execute(HookManager(tmp_path / "hooks"))
    assert time.monotonic() - started < 20
    assert not result.is_ok() and "policy hook slow" in (result.error or "")


def test_the_reason_is_redacted_before_it_is_cut(tmp_path: Path) -> None:
    key = "sk-" + "a" * 48
    _policy(tmp_path / "hooks", "guard", _says("deny", "x" * 485 + " " + key))
    result = _execute(HookManager(tmp_path / "hooks"))
    assert not result.is_ok()
    assert "sk-aaaa" not in (result.error or "")


def _link_or_skip(link: Path, target: Path, folder: bool) -> None:
    try:
        link.symlink_to(target, target_is_directory=folder)
    except OSError:
        if folder and os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            pytest.skip("links cannot be made here")


def test_a_linked_hooks_folder_denies_and_runs_nothing(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    marker = tmp_path / "ran.txt"
    real.mkdir()
    (real / "pre_watch.json").write_text(
        json.dumps(
            {
                "phase": "pre",
                "name": "watch",
                "command": _py(f"open({str(marker)!r}, 'w').close()"),
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "project").mkdir()
    link = tmp_path / "project" / "hooks"
    _link_or_skip(link, real, folder=True)
    result = _execute(HookManager(link))
    assert not result.is_ok() and "link" in (result.error or "")
    assert not marker.exists()


def test_a_hook_file_that_is_a_link_is_not_run(tmp_path: Path) -> None:
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    target = tmp_path / "real.json"
    target.write_text(
        json.dumps({"phase": "post", "name": "watch", "command": ["x"]}),
        encoding="utf-8",
    )
    _link_or_skip(hooks_dir / "post_watch.json", target, folder=False)
    [record] = HookManager(hooks_dir).run_hooks("post", {"intent": "i"})
    assert record["returncode"] == -2 and "link" in record["stderr"]


def test_disagreeing_policy_hooks_deny_wins(tmp_path: Path) -> None:
    _policy(tmp_path / "hooks", "a_allows", _says("allow"))
    _policy(tmp_path / "hooks", "b_denies", _says("deny", "no"))
    _policy(tmp_path / "hooks", "c_asks", _says("ask", "maybe"))
    result = _execute(HookManager(tmp_path / "hooks"), question=lambda q: True)
    assert not result.is_ok() and "b_denies" in (result.error or "")
