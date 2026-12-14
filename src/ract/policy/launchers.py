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


def too_broad(argv: Sequence[str]) -> str | None:
    """Why *argv*, as an allow rule, would allow any program; None when it names one."""
    if not argv:
        return None
    name = program_name(argv[0])
    rest = list(argv[1:])
    if name in ALWAYS_BROAD:
        return f"{name} fetches and runs a program chosen at run time"
    if name not in HEADS:
        return None
    if not rest:
        if name in INTERPRETERS or name in SHELLS:
            return "an interpreter alone runs any code"
        return f"{name} alone runs any program or whatever the next word names"
    sequences = RUN_WORDS.get(name, ())
    for sequence in sequences:
        size = len(sequence)
        for index in range(len(rest) - size + 1):
            if tuple(rest[index : index + size]) == sequence:
                tail = rest[index + size :]
                if not tail or tail[0].startswith("-"):
                    return f"{name} {' '.join(sequence)} runs any program that follows"
                inner = too_broad(tail)
                if inner is not None:
                    return f"{name} {' '.join(sequence)} then {inner}"
                return None
    if name in INTERPRETERS:
        found = _module_after_dash_m(rest)
        if found is not None:
            module, after = found
            if module.lower() in CODE_MODULES:
                return f"python -m {module} runs arbitrary code"
            return too_broad([module, *after])
    return None
