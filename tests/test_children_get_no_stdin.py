"""Every child process RACT starts says what its standard input is.

A child that inherits RACT's standard input fails before it starts when that
input is not a usable handle (a background shell, a service, some CI
runners): Python cannot copy it, and the child never runs ("Bad file
descriptor", or "the handle is invalid" on Windows). A child RACT does not
feed gets the null device instead. This reads every place in the product
that starts a process, so a new one cannot leave it out.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "ract"

_STARTERS = {"run", "Popen", "check_output", "call", "check_call"}
_ASYNC_STARTERS = {"create_subprocess_exec", "create_subprocess_shell"}

# The operator key's own permission calls (icacls) are left as they are:
# that file is changed only with its own review. Pinned to its two calls,
# so a third one there is still found.
_LEFT_AS_THEY_ARE = {"policy/operator_key.py": 2}

# Files that take ``subprocess.run`` as an injected default; every call of
# that ``run`` (or ``self.run``) there must choose its input too.
_INJECTED_RUN = {"security/other_backends.py": 3}


def _starts_a_process(call: ast.Call) -> bool:
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    owner = func.value.id if isinstance(func.value, ast.Name) else ""
    if owner == "subprocess" and func.attr in _STARTERS:
        return True
    return owner == "asyncio" and func.attr in _ASYNC_STARTERS


def _chooses_its_input(call: ast.Call) -> bool:
    names = {k.arg for k in call.keywords}
    # ``**kwargs`` passes the caller's choice on (git_run sets it there).
    return bool(names & {"stdin", "input"}) or None in names


def _trees() -> list[tuple[str, ast.Module]]:
    return [
        (p.relative_to(SRC).as_posix(), ast.parse(p.read_text(encoding="utf-8")))
        for p in sorted(SRC.rglob("*.py"))
    ]


def _calls_injected_run(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id == "run"
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "run"
        and isinstance(func.value, ast.Name)
        and func.value.id == "self"
    )


def test_every_child_process_chooses_its_standard_input() -> None:
    found: list[str] = []
    for rel, tree in _trees():
        unfed = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and _starts_a_process(node)
            and not _chooses_its_input(node)
        ]
        if len(unfed) != _LEFT_AS_THEY_ARE.get(rel, 0):
            found += [f"{rel}:{line}" for line in unfed] or [f"{rel}: none left"]
    assert found == []


def _annotations(tree: ast.Module) -> list[ast.expr]:
    found: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign):
            found.append(node.annotation)
        elif isinstance(node, ast.arg) and node.annotation is not None:
            found.append(node.annotation)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.returns is not None:
                found.append(node.returns)
    return found


def test_a_starter_passed_as_a_value_is_called_with_its_input() -> None:
    # ``run: Run = subprocess.run`` hides the call from the check above.
    found: list[str] = []
    for rel, tree in _trees():
        called = {
            id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)
        }
        # ``subprocess.Popen`` as a type (``popen: subprocess.Popen[bytes]``)
        # starts nothing.
        called |= {id(n) for a in _annotations(tree) for n in ast.walk(a)}
        passed = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "subprocess"
            and node.attr in _STARTERS
            and id(node) not in called
        ]
        if len(passed) != _INJECTED_RUN.get(rel, 0):
            found.append(f"{rel}: {passed}")
        if rel in _INJECTED_RUN:
            found += [
                f"{rel}:{node.lineno}"
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and _calls_injected_run(node)
                and not _chooses_its_input(node)
            ]
    assert found == []


def test_no_other_way_of_starting_a_process_is_used() -> None:
    found: list[str] = []
    for rel, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in {"subprocess", "pty", "multiprocessing"} and (
                        alias.asname or alias.name != "subprocess"
                    ):
                        found.append(f"{rel}:{node.lineno} import {alias.name}")
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id in {"os", "_os"} and (
                    node.attr in {"system", "popen"} or node.attr.startswith("spawn")
                ):
                    found.append(f"{rel}:{node.lineno} os.{node.attr}")
    assert found == []


def test_nothing_imports_a_process_starter_by_its_bare_name() -> None:
    # ``from subprocess import run`` would hide a call from the check above.
    found: list[str] = []
    for rel, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                if {a.name for a in node.names} & _STARTERS:
                    found.append(f"{rel}:{node.lineno}")
    assert found == []


def test_the_check_finds_a_child_that_inherits_its_input() -> None:
    call = ast.parse("subprocess.run(['git'], capture_output=True)").body[0]
    assert isinstance(call, ast.Expr) and isinstance(call.value, ast.Call)
    assert _starts_a_process(call.value)
    assert not _chooses_its_input(call.value)


def test_the_loop_s_test_run_starts_with_no_usable_input(tmp_path: Path) -> None:
    # The loop's own test command is the child the field run met.
    import subprocess
    from unittest.mock import patch

    from ract.loop_controller import LoopController

    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: t\n", encoding="utf-8")
    seen: dict[str, object] = {}

    def fake_run(*_a: object, **kw: object) -> object:
        seen.update(kw)

        class Done:
            returncode = 0
            stdout = b"1 passed\n"
            stderr = b""

        return Done()

    # Replace the loop module's own name for subprocess, not the process-wide
    # subprocess.run: another module's child (the user config parse) must
    # still run for real and never reach this fake.
    from types import SimpleNamespace

    own = SimpleNamespace(
        run=fake_run,
        DEVNULL=subprocess.DEVNULL,
        TimeoutExpired=subprocess.TimeoutExpired,
    )
    with patch("ract.loop_controller.subprocess", own):
        LoopController(config)._run_tests()
    assert seen, "the loop's own test run was never reached"
    assert seen.get("stdin") is subprocess.DEVNULL
