"""An allow rule may not be only a program that starts any other program.

One list (``ract.policy.launchers``) serves the matcher and the grant: an
interpreter, a shell, a launcher or a runner alone, or a launcher followed
only by its own run word (``uv run``, ``coverage run``, ``dotenv run``,
``pdm run``, ``conda run``), wraps any program, so the rule is refused when
the policy loads. A rule that names a fixed module or program after the
interpreter (``python -m pytest``) still loads.
"""

from __future__ import annotations

import pytest

from ract.policy import launchers
from ract.policy.grant import PolicyInvalid, parse_policy


def _policy(argv: list[str]) -> str:
    quoted = ", ".join(f"'{part}'" for part in argv)
    return (
        "version: 1\n"
        "binding:\n  project_root: 'x'\n"
        "issued_at: 2026-10-30T10:00:00Z\n"
        "expires_at: 2026-11-30T10:00:00Z\n"
        "key_id: ed25519:0123456789abcdef\n"
        "sandbox: best_effort\n"
        f"commands:\n  allow:\n    - id: r\n      argv: [{quoted}]\n"
    )


REFUSED = [
    # a bare head
    ["python"],
    ["python3.12"],
    ["PYTHON.EXE"],
    ["py"],
    ["pypy"],
    ["pypy3"],
    ["pyw"],
    ["pythonw"],
    ["pythonw3"],
    ["node"],
    ["deno"],
    ["bun"],
    ["ruby"],
    ["perl"],
    ["php"],
    ["bash"],
    ["sh"],
    ["uv"],
    ["uvx"],
    ["pipx"],
    ["pipenv"],
    ["poetry"],
    ["pdm"],
    ["hatch"],
    ["rye"],
    ["conda"],
    ["mamba"],
    ["micromamba"],
    ["tox"],
    ["nox"],
    ["pnpm"],
    ["npm"],
    ["npx"],
    ["bunx"],
    ["yarn"],
    ["dotenv"],
    ["coverage"],
    ["cProfile"],
    ["pyenv"],
    ["make"],
    ["env"],
    # a head and only its own run word
    ["uv", "run"],
    ["uv", "tool", "run"],
    ["uv", "--quiet", "run"],
    ["uv", "run", "--quiet"],
    ["coverage", "run"],
    ["coverage", "run", "--branch"],
    ["dotenv", "run"],
    ["pdm", "run"],
    ["hatch", "run"],
    ["rye", "run"],
    ["poetry", "run"],
    ["pipenv", "run"],
    ["conda", "run"],
    ["conda", "run", "-n", "x"],
    ["mamba", "run"],
    ["micromamba", "run"],
    ["pyenv", "exec"],
    ["pnpm", "exec"],
    ["pnpm", "dlx"],
    ["npm", "exec"],
    ["yarn", "dlx"],
    ["bun", "x"],
    ["deno", "run"],
    ["npx", "jest"],
    ["uvx", "ruff"],
    # a launcher reached through python -m, and the module that runs code
    ["python", "-m", "uv", "run"],
    ["python", "-m", "coverage", "run"],
    ["python", "-m", "coverage"],
    ["python", "-m", "tox"],
    ["python", "-m", "cProfile"],
    ["python", "-m", "profile"],
    ["python", "-m", "trace"],
    ["python", "-m", "pdb"],
    ["python", "-m", "timeit"],
    ["python", "-m", "runpy"],
    ["python", "-m", "pip"],
    ["py", "-3.12-arm64", "-m", "coverage", "run"],
    # a runner that then runs an interpreter or another launcher alone
    ["poetry", "run", "python"],
    ["pdm", "run", "bash"],
    ["conda", "run", "uv", "run"],
    ["dotenv", "run", "--", "python"],
    ["dotenv", "run", "--"],
    ["coverage", "run", "-m"],
    ["coverage", "run", "-m", "pip"],
    ["coverage", "run", "-m", "cProfile"],
    ["coverage", "run", "-m", "uv", "run"],
    ["coverage", "run", "-mpip"],
]

KEPT = [
    ["python", "-m", "pytest"],
    ["python3.12", "-m", "pytest"],
    ["py", "-3.12-arm64", "-m", "pytest"],
    ["pypy3", "-m", "pytest"],
    ["python", "-m", "coverage", "report"],
    ["python", "-m", "mypy"],
    ["pytest"],
    ["npm", "test"],
    ["make", "test"],
    ["tox", "-e", "py312"],
    ["nox", "-s", "tests"],
    ["coverage", "report"],
    ["coverage", "html"],
    ["pnpm", "test"],
    ["yarn", "test"],
    ["poetry", "run", "pytest"],
    ["pdm", "run", "pytest"],
    ["conda", "run", "pytest"],
    ["git", "status"],
    ["cargo", "test"],
    ["ruff", "check"],
    ["coverage", "run", "-m", "pytest"],
    ["coverage", "run", "-mpytest"],
    ["dotenv", "run", "--", "pytest"],
    ["python", "-m", "coverage", "run", "-m", "pytest"],
]

HINTS = [
    (["make"], "name the target, for example [make, test]"),
    (["tox"], "name the target, for example [make, test]"),
    (["nox"], "name the target, for example [make, test]"),
    (["npm"], "name the target, for example [make, test]"),
    (["pnpm"], "name the target, for example [make, test]"),
    (["yarn"], "name the target, for example [make, test]"),
    (["pnpm", "exec"], "name the program, for example [poetry, run, pytest]"),
    (["uv", "run"], "name the program, for example [poetry, run, pytest]"),
    (["coverage", "run"], "name the program, for example [poetry, run, pytest]"),
    (["dotenv", "run"], "name the program, for example [poetry, run, pytest]"),
    (["conda", "run"], "name the program, for example [poetry, run, pytest]"),
    (["uvx", "ruff"], "name the program, for example [poetry, run, pytest]"),
    (["npx"], "name the program, for example [poetry, run, pytest]"),
    (["python"], "name the module or script, for example [python, -m, pytest]"),
    (["python3.12"], "name the module or script, for example [python, -m, pytest]"),
    (["python", "-m", "cProfile"], "[python, -m, pytest]"),
    (["python", "-m", "tox"], "name the target, for example [make, test]"),
    (["bash"], "for example [python, -m, pytest]"),
]


@pytest.mark.parametrize(
    ("argv", "hint"),
    HINTS,
    ids=lambda v: " ".join(v) if isinstance(v, list) else "hint",
)
def test_the_hint_fits_the_head(argv, hint) -> None:
    with pytest.raises(PolicyInvalid) as err:
        parse_policy(_policy(argv))
    assert "hint: " in str(err.value) and hint in str(err.value)


@pytest.mark.parametrize("argv", REFUSED, ids=lambda a: " ".join(a))
def test_a_rule_that_wraps_any_program_is_refused_at_load(argv) -> None:
    with pytest.raises(PolicyInvalid):
        parse_policy(_policy(argv))


@pytest.mark.parametrize("argv", KEPT, ids=lambda a: " ".join(a))
def test_a_rule_that_names_a_fixed_program_still_loads(argv) -> None:
    parse_policy(_policy(argv))


def test_the_message_for_an_interpreter_alone_is_unchanged() -> None:
    with pytest.raises(PolicyInvalid) as err:
        parse_policy(_policy(["python"]))
    assert "['python'] is too broad: an interpreter alone runs any code" in str(
        err.value
    )


def test_a_bare_launcher_gets_a_message_that_names_what_to_do() -> None:
    with pytest.raises(PolicyInvalid) as err:
        parse_policy(_policy(["coverage", "run"]))
    text = str(err.value)
    assert "coverage" in text and "hint:" in text


def test_the_matcher_and_the_grant_read_one_list() -> None:
    from ract.policy import grant, matcher

    assert matcher._SHELLS is launchers.SHELLS
    assert grant.launchers is launchers
    for head in (
        "python py pypy node deno bun ruby perl php uv uvx pipx pipenv poetry pdm "
        "hatch rye conda mamba micromamba tox nox pnpm npm npx bunx yarn dotenv "
        "coverage cprofile pyenv make env"
    ).split():
        assert head in launchers.HEADS, head
