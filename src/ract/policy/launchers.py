"""One list of the programs that start another program.

An interpreter runs any code it is given, a shell runs any command, and a
launcher or runner (``uv run``, ``coverage run``, ``dotenv run``, ``pdm run``,
``npx``) runs any program that follows it. The matcher and the grant read
this one list, so a rule written for the one is judged the same by the other.

``too_broad`` says why an allow rule's words are only such a head, or such a
head followed only by its own run word, and so would allow any program.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import PurePosixPath

# Programs that run code they are given.
INTERPRETERS = frozenset(
    {
        "python",
        "py",
        "pypy",
        "node",
        "deno",
        "bun",
        "ruby",
        "perl",
        "php",
        "lua",
        "rscript",
        "osascript",
    }
)
SHELLS = frozenset(
    {"sh", "bash", "zsh", "fish", "dash", "ksh", "cmd", "powershell", "pwsh"}
)
# Fetch a program by name and run it: never narrow, with or without more words.
ALWAYS_BROAD = frozenset({"npx", "pnpx", "bunx", "uvx", "pipx"})
# Launchers and runners: the words (after the head and its options) that make
# the head run whatever program comes next.
RUN_WORDS: dict[str, tuple[tuple[str, ...], ...]] = {
    "uv": (("tool", "run"), ("run",)),
    "pipenv": (("run",),),
    "poetry": (("run",),),
    "pdm": (("run",),),
    "hatch": (("run",),),
    "rye": (("run",),),
    "conda": (("run",),),
    "mamba": (("run",),),
    "micromamba": (("run",),),
    "dotenv": (("run",),),
    "coverage": (("run",),),
    "pyenv": (("exec",),),
    "pnpm": (("exec",), ("dlx",), ("x",)),
    "npm": (("exec",), ("x",)),
    "yarn": (("exec",), ("dlx",)),
    "bun": (("x",),),
    "deno": (("run",),),
}
# Programs that, named alone, start whatever the project's own files say (a
# test runner's environments, a build tool's default target) or any program.
OTHER_HEADS = frozenset(
    {"env", "make", "tox", "nox", "npm", "pnpm", "yarn", "cprofile", "pyenv"}
)
HEADS = frozenset(
    INTERPRETERS | SHELLS | ALWAYS_BROAD | OTHER_HEADS | frozenset(RUN_WORDS)
)
# ``python -m <module>``: modules that run code the next word names.
CODE_MODULES = frozenset(
    {
        "pip",
        "ensurepip",
        "runpy",
        "code",
        "idlelib",
        "cprofile",
        "profile",
        "trace",
        "pdb",
        "timeit",
    }
)
# The ``py`` launcher's own first option: a version (-3, -3.12, -3.13t), with
# a bit width or ``arm64`` (-3-64, -3.12-32, -3.12-arm64), a company and tag
# (-V:Company/Tag), or a listing (-0, -0p, --list, --list-paths).
PY_LAUNCHER_TAG = re.compile(
    r"^(-\d(\.\d+)?t?(-(32|64|arm64))?|-V:\S*|-0p?|--list(-paths)?)$"
)
_SUFFIXES = (".exe", ".cmd", ".bat", ".com")
_FAMILY = re.compile(r"^(python|pypy)w?[0-9.]*[tw]?$")


def program_name(arg: str) -> str:
    """The program as matched: base name, lower case, no ``.exe``, one family.

    A versioned or windowed interpreter is its family: ``python3.12``,
    ``python3.13t``, ``pythonw``, ``pythonw3`` are ``python``; ``pypy3`` is
    ``pypy``; ``pyw`` is the ``py`` launcher.
    """
    base = PurePosixPath(arg.replace("\\", "/")).name.lower()
    for suffix in _SUFFIXES:
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    match = _FAMILY.match(base)
    if match:
        return match.group(1)
    if base in {"pyw", "py3", "pyw3"}:
        return "py"
    return base


def _skip_options(words: Sequence[str]) -> int:
    index = 0
    while index < len(words) and words[index].startswith("-"):
        index += 1
    return index


def _module_after_dash_m(words: Sequence[str]) -> tuple[str, list[str]] | None:
    """The module an interpreter's ``-m`` names, and the words after it."""
    for index, word in enumerate(words):
        if word == "-m":
            if index + 1 < len(words):
                return words[index + 1], list(words[index + 2 :])
            return None
        if word.startswith("-m") and not word.startswith("--"):
            return word[2:], list(words[index + 1 :])
    return None


# What to write instead, by the kind of head that made the rule too broad.
HINT_CODE = "name the module or script, for example [python, -m, pytest]"
HINT_TARGET = "name the target, for example [make, test]"
HINT_PROGRAM = "name the program, for example [poetry, run, pytest]"
# Heads that run only the repository's own targets, until given an exec word.
_TARGET_HEADS = frozenset({"make", "tox", "nox", "npm", "pnpm", "yarn"})


def _judge(argv: Sequence[str]) -> tuple[str, str] | None:
    """(reason, hint) when *argv*, as an allow rule, allows any program; else None."""
    if not argv:
        return None
    name = program_name(argv[0])
    rest = list(argv[1:])
    if name in ALWAYS_BROAD:
        return f"{name} fetches and runs a program chosen at run time", HINT_PROGRAM
    if name not in HEADS:
        return None
    if not rest:
        if name in INTERPRETERS or name in SHELLS:
            return "an interpreter alone runs any code", HINT_CODE
        hint = HINT_TARGET if name in _TARGET_HEADS else HINT_PROGRAM
        return f"{name} alone runs any program or whatever the next word names", hint
    for sequence in RUN_WORDS.get(name, ()):
        size = len(sequence)
        for index in range(len(rest) - size + 1):
            if tuple(rest[index : index + size]) != sequence:
                continue
            words = " ".join((name, *sequence))
            tail = rest[index + size :]
            if tail and tail[0] == "--":
                tail = tail[1:]  # the end of the launcher's options
            if tail and tail[0].startswith("-m") and not tail[0].startswith("--"):
                # ``coverage run -m pytest``: python's -m names the program.
                found = _module_after_dash_m(tail)
                if found is not None and found[0]:
                    module, after = found
                    if module.lower() in CODE_MODULES:
                        return (
                            f"{words} then python -m {module} runs any code",
                            HINT_CODE,
                        )
                    inner = _judge([module, *after])
                    return (
                        None
                        if inner is None
                        else (f"{words} then {inner[0]}", inner[1])
                    )
            if not tail or tail[0].startswith("-"):
                return f"{words} runs any program that follows", HINT_PROGRAM
            inner = _judge(tail)
            return None if inner is None else (f"{words} then {inner[0]}", inner[1])
    if name in INTERPRETERS:
        found = _module_after_dash_m(rest)
        if found is not None:
            module, after = found
            if module.lower() in CODE_MODULES:
                return f"python -m {module} runs arbitrary code", HINT_CODE
            return _judge([module, *after])
    if not _names_a_program(name, rest):
        return (
            f"{name} with only options names no program, so whatever the model "
            "adds after them runs",
            HINT_PROGRAM if name not in INTERPRETERS else HINT_CODE,
        )
    return None


# Options of an interpreter that take the next word as their value.
_VALUE_OPTIONS = frozenset({"-X", "-W", "-Q", "--check-hash-based-pycs"})


def _names_a_program(name: str, rest: Sequence[str]) -> bool:
    """False when *rest* is only options (and their values) or a start of a run word.

    ``[uv, tool]``, ``[uv, --quiet]``, ``[python, -B]``, ``[python, -X, utf8]``
    and ``[coverage, --rcfile=x]`` name no program, so a rule made of them
    matches what the model adds after them. ``-m`` and a script are programs.
    """
    words: list[str] = []
    skip = False
    for word in rest:
        if skip:
            skip = False
            continue
        if name in INTERPRETERS and word in _VALUE_OPTIONS:
            skip = True
            continue
        if word.startswith("-"):
            continue
        words.append(word)
    if not words:
        return False
    for sequence in RUN_WORDS.get(name, ()):
        if len(words) < len(sequence) and tuple(words) == sequence[: len(words)]:
            return False
    return True


def too_broad(argv: Sequence[str]) -> str | None:
    """Why *argv*, as an allow rule, would allow any program; None when it names one."""
    judged = _judge(argv)
    return None if judged is None else judged[0]


def too_broad_hint(argv: Sequence[str]) -> str:
    """What to write instead for a rule *argv* that ``too_broad`` refused."""
    judged = _judge(argv)
    return HINT_CODE if judged is None else judged[1]
