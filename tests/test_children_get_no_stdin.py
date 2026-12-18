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
# that file is changed only with its own review.
_LEFT_AS_THEY_ARE = {"policy/operator_key.py"}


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


def _unfed_children() -> list[str]:
    found: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel in _LEFT_AS_THEY_ARE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _starts_a_process(node):
                if not _chooses_its_input(node):
                    found.append(f"{rel}:{node.lineno}")
    return found


def test_every_child_process_chooses_its_standard_input() -> None:
    assert _unfed_children() == []


def test_nothing_imports_a_process_starter_by_its_bare_name() -> None:
    # ``from subprocess import run`` would hide a call from the check above.
    found: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                names = {a.name for a in node.names}
                if names & _STARTERS:
                    found.append(f"{path.relative_to(SRC).as_posix()}:{node.lineno}")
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

    with patch("ract.loop_controller.subprocess.run", side_effect=fake_run):
        LoopController(config)._run_tests()
    assert seen.get("stdin") is subprocess.DEVNULL
