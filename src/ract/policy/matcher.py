"""Command matching for tier 3 (ADR-0048 D4): refuse, ask, or match a rule.

LR:: A command the model asks for is classified before anything runs.
Some commands no rule can allow (the hard floor): shells and inline code
(``sh``, ``bash -lc``, ``python -c``, ``node -e``), privilege changes,
RACT governance from inside a run, package publishing; runners that pick
their command at run time (``xargs``, ``find -exec``) never match either.
A deny rule refuses. An argv whose name is not plain ASCII is refused (a
look-alike ``pуtest`` is not ``pytest``). ``argv[0]`` is resolved through a
``PATH`` with the project's folders removed, so a ``./pytest`` shim planted
in the repository does not satisfy a ``pytest`` rule; a path naming a file
in the project runs repository code and says so. Wrappers (``env``,
``nice``, ``nohup``, ``timeout``, ``time``, ``stdbuf``, ``ionice``) are
stripped and the inner command is matched. Global options before a
subcommand (``git -c``, ``git -C``, ``npm --prefix``) and known output or
execution flags (``git show --output``, ``--upload-pack``, ``--ext-diff``)
never match an allow rule; remote git always asks. A ``.bat`` or ``.cmd``
target runs through ``cmd.exe``, which reparses its arguments, so it runs
only when every argument is plain. Everything else asks in ``ask`` mode;
``matches`` names the allow rule it fits, for the prompt and for the
``allowlist`` mode of slice (d).
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ract.person_flags import PERSON_ONLY_FLAGS
from ract.policy import launchers
from ract.policy.grant import Policy

Outcome = Literal["refused", "asks", "matches"]

_WRAPPERS = {"env", "nice", "nohup", "timeout", "time", "stdbuf", "ionice"}
_NEVER = {
    "xargs": "runs a command chosen at run time",
    "parallel": "runs a command chosen at run time",
    "watch": "runs a command chosen at run time",
    "script": "runs a command chosen at run time",
    "sudo": "changes privilege",
    "doas": "changes privilege",
    "su": "changes privilege",
    "runas": "changes privilege",
    "pkexec": "changes privilege",
}
_SHELLS = launchers.SHELLS
# G-214 M1: how each interpreter takes code on its command line. A token
# among the interpreter's own options (before -m, --, or the script) that
# matches the pattern is inline code; clustered and attached forms included.
_EVAL = {
    "python": re.compile(r"^(-[A-Za-z]*c|--command)"),
    "pypy": re.compile(r"^(-[A-Za-z]*c|--command)"),
    "py": re.compile(r"^(-[A-Za-z]*c|--command)"),
    "node": re.compile(r"^(-[A-Za-z]*[eEp]|--eval|--print)"),
    "bun": re.compile(r"^(-[A-Za-z]*[ep]|--eval|--print)"),
    "perl": re.compile(r"^-[A-Za-z]*[eE]"),
    "ruby": re.compile(r"^-[A-Za-z]*e"),
    "php": re.compile(r"^-[A-Za-z]*r"),
    "lua": re.compile(r"^-[A-Za-z]*e"),
    "rscript": re.compile(r"^-[A-Za-z]*e"),
    "osascript": re.compile(r"^-[A-Za-z]*e"),
}
# Options that take the next token as their value (``python -X utf8 -c``).
_VALUE_OPTIONS = {
    "python": {"-X", "-W", "-Q"},
    "pypy": {"-X", "-W", "-Q"},
    "py": {"-X", "-W", "-Q"},
    "node": {"-r", "--require", "--import", "--loader"},
    "bun": {"-r", "--preload"},
}
# Programs whose argument is itself code, whatever its options.
_ALWAYS_CODE = {"awk", "gawk", "mawk", "nawk", "sed"}
_GOVERNANCE = {"policy", "handshakes", "intent", "operator-queue", "config", "provider"}
# Verbs a person runs and the model never does: trusting a repository and
# cutting a release (``ship approve`` is checked by ``names_governance``).
_GOVERNANCE_VERBS = {"trust", "release"}
_PUBLISH = [
    ("twine", "upload"),
    ("npm", "publish"),
    ("cargo", "publish"),
    ("poetry", "publish"),
    ("uv", "publish"),
    ("gh", "release"),
]
_SUBCOMMAND_TOOLS = {
    "git",
    "npm",
    "pnpm",
    "yarn",
    "pip",
    "uv",
    "cargo",
    "go",
    "dotnet",
    "docker",
    "kubectl",
}
# G-239 D12: the plumbing that talks to a remote asks too; ``archive``
# asks when it names ``--remote``.
_REMOTE_GIT = {
    "push",
    "pull",
    "fetch",
    "clone",
    "ls-remote",
    "remote",
    "submodule",
    "send-pack",
    "fetch-pack",
    "http-push",
    "http-fetch",
    "upload-pack",
    "receive-pack",
}
_DANGEROUS_FLAGS = {
    "--output",
    "--upload-pack",
    "--receive-pack",
    "--ext-diff",
    "--exec",
}
_FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir", "-delete"}
_PLAIN_ARG = re.compile(r"^[A-Za-z0-9_./:=@+-]+$")
from ract.policy.layers import PROJECT, USER, UserRules, load_user_rules, user_deny


@dataclass(frozen=True)
class Match:
    """How a command fares: refused, asks, or matches a rule, and why."""

    outcome: Outcome
    reason: str
    argv: tuple[str, ...] = ()
    executable: str | None = None
    rule_id: str | None = None
    repository_code: bool = False
    notes: tuple[str, ...] = field(default=())
    # G-215 C3: the executable's SHA-256 when it was resolved, so the run can
    # refuse a file that changed between the classification and the spawn.
    executable_sha256: str | None = None
    # V7-R01: the layer whose rule decided (user, project, session), empty
    # when no rule decided (the command asks, or a built-in check refused it).
    layer: str = ""


def file_digest(path: str) -> str | None:
    """The SHA-256 of the file at *path*, read in chunks, or None if it cannot be read."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1_048_576), b""):
                digest.update(chunk)
    except OSError as exc:
        print(f"[matcher] the executable was not hashed: {exc}", flush=True)
        return None
    return digest.hexdigest()


def _name(arg: str) -> str:
    """The command name as matched: the base name, lower case, without ``.exe``.

    A versioned or windowed interpreter is its family (``python3.12``,
    ``python3.13t``, ``pythonw``, ``pythonw3``, ``pypy3`` are ``python`` and
    ``pypy``; ``pyw`` is ``py``). The one rule is ``launchers.program_name``.
    """
    return launchers.program_name(arg)


def inline_code(name: str, args: list[str], start: int = 0) -> bool:
    """True when *args* (from *start*) give interpreter *name* code to run on the command line (M1)."""
    if name in _ALWAYS_CODE:
        return True
    if name == "deno":
        first = next(
            (args[i] for i in range(start, len(args)) if not args[i].startswith("-")),
            "",
        )
        return first == "eval"
    pattern = _EVAL.get(name)
    if pattern is None:
        return False
    skip = False
    for index in range(start, len(args)):
        token = args[index]
        if skip:
            skip = False
            continue
        if token in ("-m", "--") or not token.startswith("-"):
            return False  # the module, the end of options, or the script
        if pattern.match(token):
            return True
        if token in _VALUE_OPTIONS.get(name, set()):
            skip = True
    return False


def wrapped_code(args: list[str]) -> str | None:
    """A shell or inline interpreter anywhere after ``argv[0]`` (M2); its name, or None."""
    for i, token in enumerate(args):
        if token.startswith("-"):
            continue
        name = _name(token)
        if name in _SHELLS:
            return name
        if name in _EVAL or name in {"deno"} | _ALWAYS_CODE:
            if inline_code(name, args, i + 1):
                return name
    return None


def _inside(path: Path, roots: list[Path]) -> bool:
    real = Path(os.path.realpath(path))
    for root in roots:
        try:
            real.relative_to(Path(os.path.realpath(root)))
            return True
        except ValueError:
            continue
    return False


def resolve_executable(name: str, path_env: str, outside: list[Path]) -> str | None:
    """*name* on *path_env*, as an absolute path outside every folder in *outside* (M3).

    Walks the PATH itself with PATHEXT on Windows: ``shutil.which`` looks in
    the current folder first there, so a ``pytest.cmd`` the model wrote into
    the step worktree would be chosen. The current folder is never searched,
    and a result inside the project or the worktree (through a link too) is
    never returned.
    """
    if os.name == "nt":
        exts = [
            e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e
        ]
        # B-214: "python3.11" has the suffix ".11", which is no extension:
        # only a PATHEXT suffix means the name is already complete.
        has_ext = Path(name).suffix.casefold() in {e.casefold() for e in exts}
        names = [name] if has_ext else [name + e for e in exts]
    else:
        names = [name]
    for entry in path_env.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue  # a relative PATH entry means the current folder: never
        for candidate in names:
            full = Path(entry) / candidate
            if not full.is_file():
                continue
            if os.name != "nt" and not os.access(full, os.X_OK):
                continue
            if _inside(full, outside):
                continue
            return str(full.absolute())
    return None


def _strip_wrappers(argv: list[str]) -> tuple[list[str], list[str], str | None]:
    """The inner command, the ``VAR=value`` names set, or a refusal reason."""
    names: list[str] = []
    # An index, never a slice per wrapper word: a long chain of wrappers is
    # read in one pass.
    index = 0
    total = len(argv)
    while index < total and _name(argv[index]) in _WRAPPERS:
        wrapper = _name(argv[index])
        index += 1
        if wrapper == "env":
            while (
                index < total and "=" in argv[index] and not argv[index].startswith("-")
            ):
                names.append(argv[index].split("=", 1)[0])
                index += 1
            if index < total and argv[index].startswith("-"):
                return [], names, "env options change the environment (env -i, -u, -S)"
        elif wrapper == "timeout":
            while index < total and argv[index].startswith("-"):
                index += 1
            index += 1  # the duration
        else:
            while index < total and argv[index].startswith("-"):
                index += 1
                if (
                    wrapper in {"nice", "ionice"}
                    and index < total
                    and argv[index].lstrip("-").isdigit()
                ):
                    index += 1
    return argv[index:], names, None


def _scrubbed_path(project: Path, path_env: str | None) -> str:
    """``PATH`` without the project and every folder inside it (D4)."""
    root = os.path.normcase(os.path.realpath(project))
    kept = []
    for entry in (
        path_env if path_env is not None else os.environ.get("PATH", "")
    ).split(os.pathsep):
        if not entry:
            continue
        real = os.path.normcase(os.path.realpath(entry))
        if real == root or real.startswith(root + os.sep):
            continue
        kept.append(entry)
    return os.pathsep.join(kept)


def _prefix(rule: list[str], argv: list[str]) -> bool:
    if len(rule) > len(argv):
        return False

    def is_path(arg: str) -> bool:
        return "/" in arg or "\\" in arg

    # A path in the project matches only a rule that names that path (D4: a
    # planted ./pytest is not pytest); a bare name matches only a bare name.
    if is_path(rule[0]) != is_path(argv[0]):
        return False
    if is_path(argv[0]):
        if os.path.normpath(rule[0]).lower() != os.path.normpath(argv[0]).lower():
            return False
    elif _name(rule[0]) != _name(argv[0]):
        return False
    return all(a == b for a, b in zip(rule[1:], argv[1 : len(rule)]))


def deny_matches(rule: list[str] | tuple[str, ...], argv: list[str]) -> bool:
    """True when a deny rule covers *argv* (V7-R01): it leans toward matching.

    The program is compared by its normalised name whether either side is
    written as a path (``bin/git.exe`` is ``git``). The rule's other words
    must then appear in *argv* in order; the only words skipped between them
    are options (``-c``, ``--no-pager``, ``-I``) and the value right after an
    option that takes one (``-c k=v``, ``-C dir``). So ``[git, push]`` covers
    ``git -c k=v push origin`` and ``git -C . push``, and ``[python, -m, pip]``
    covers ``python -I -m pip``, but ``git log push`` is not a push.
    """
    if not rule or not argv or _name(str(rule[0])) != _name(str(argv[0])):
        return False
    need = [str(word) for word in rule[1:]]
    words = [str(word) for word in argv[1:]]
    program = _name(str(argv[0]))
    interpreter = program in {"python", "pypy", "py"}
    if interpreter:
        words = _split_interpreter_options(words, launcher=program == "py")
    if not need:
        return True
    # The first rule word: only options and option values may come before it.
    after_option = False
    start = None
    for index, word in enumerate(words):
        if word == need[0]:
            start = index
            break
        if need[0].startswith("-") and not interpreter:
            # A rule that starts with an option ([rm, -rf]) finds it anywhere:
            # many programs read options after their operands. An interpreter's
            # own options end at its script; later ones belong to the script.
            continue
        if word.startswith("-") and len(word) > 1:
            after_option = "=" not in word
        elif after_option:
            after_option = False
        else:
            return False
    if start is None:
        return False
    # The rest, in order, anywhere after it: [git, push, --force] covers
    # ``git push origin main --force``.
    rest = iter(words[start + 1 :])
    return all(word in rest for word in need[1:])


def _split_interpreter_options(words: list[str], launcher: bool = False) -> list[str]:
    """``-Im`` as ``-I -m`` and ``-mpip`` as ``-m pip``, as the interpreter reads them.

    Only the leading options (before the first operand) are split; ``-m`` and
    ``-c`` end the cluster, and the rest of the word is their value. With
    *launcher* (the ``py`` launcher), a leading version tag (``-3.12-arm64``)
    is the launcher's own and is kept whole, never read as ``-m 64``.
    """
    out: list[str] = []
    index = 0
    if launcher and words and launchers.PY_LAUNCHER_TAG.match(words[0]):
        out.append(words[0])
        index = 1
    while index < len(words):
        word = words[index]
        if not word.startswith("-") or word == "-":
            # An operand (the script) ends the interpreter's own options.
            out.extend(words[index:])
            return out
        if word.startswith("--"):
            out.append(word)
            index += 1
            continue
        letters = word[1:]
        for position, letter in enumerate(letters):
            out.append(f"-{letter}")
            if letter in "mcWX":
                tail = letters[position + 1 :]
                if tail:
                    out.append(tail)
                elif index + 1 < len(words):
                    # A bare -X, -W, -m or -c takes the next word as its value.
                    index += 1
                    out.append(words[index])
                if letter in "mc":
                    out.extend(words[index + 1 :])
                    return out
                break
        index += 1
    return out


# ---- the structural rule: RACT named, then a step only a person takes ----
#
# Spelling lists miss spellings (a launcher tag, a runner nobody listed, a
# version after a name). So the rule reads words, not command shapes: when ANY
# word of the command names RACT and ANY LATER word is a governance verb or a
# flag only a person may choose, the command is refused, whatever words stand
# between. It reads each word once.
_GOVERNANCE_WORDS = frozenset(_GOVERNANCE | _GOVERNANCE_VERBS)
# Where a name ends and its version, extras or marker begin (``ract@1``,
# ``ract==0.7``, ``ract>=0.7``, ``ract[x]``, ``ract;python_version>'3'``).
_VERSION_CUT = re.compile(r"[@=<>~!\[;]")
# A file or archive suffix taken off a program or package spec.
_SPEC_SUFFIXES = (
    ".tar.gz",
    ".tar.bz2",
    ".tar.xz",
    ".tgz",
    ".tar",
    ".whl",
    ".zip",
    ".git",
    ".exe",
    ".cmd",
    ".bat",
    ".com",
    ".py",
)
_RACT_NAMES = frozenset({"ract", "ract.cli", "ract.__main__", "ract-script"})
# The package's own entry files, as the last two parts of a script path.
_RACT_SCRIPTS = ("ract/cli.py", "ract/__main__.py")
# A wheel or source archive file name: ``ract-0.7.0-py3-none-any``, ``ract-0.7.0``.
_RACT_FILE = re.compile(r"^ract-\d")
_PERSON_FLAGS = tuple(sorted(PERSON_ONLY_FLAGS))
_PERSON_FLAG_SET = frozenset(_PERSON_FLAGS)


def _plain(word: str) -> str:
    """A word without surrounding space and quotes, in lower case."""
    return word.strip().strip("\"'").strip().casefold()


def _leaf(text: str) -> str:
    """The last part of a path or URL (either slash), without a trailing slash."""
    text = text.rstrip("/\\")
    return text[max(text.rfind("/"), text.rfind("\\")) + 1 :]


def _cut_version(text: str) -> str:
    found = _VERSION_CUT.search(text)
    return text if found is None else text[: found.start()]


def _is_ract_name(name: str) -> bool:
    for suffix in _SPEC_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            name = name[: -len(suffix)]
            break
    return name in _RACT_NAMES or _RACT_FILE.match(name) is not None


def _is_ract_script(text: str) -> bool:
    """True when the last two path parts are ``ract/cli.py`` or ``ract/__main__.py``.

    The path is read the way the system opens it: doubled separators and
    ``.`` parts are dropped, trailing dots and spaces leave a part (Windows
    drops them), and ``.pyw``/``.pyc`` count as ``.py``.
    """
    parts = [
        part.rstrip(". ")
        for part in text.replace("\\", "/").split("/")
        if part not in {"", "."}
    ]
    parts = [part for part in parts if part]
    if parts and re.search(r"\.py[wc]$", parts[-1]):
        parts[-1] = parts[-1][:-1]
    text = "/".join(parts)
    for tail in _RACT_SCRIPTS:
        if text.endswith(tail) and (
            len(text) == len(tail) or text[-len(tail) - 1] == "/"
        ):
            return True
    return False


def names_ract(word: str) -> bool:
    """True when argv word *word* names RACT, however it is spelled.

    Quotes, case, a path or URL (its last part), a suffix (``.exe``,
    ``.cmd``, ``.bat``, ``.com``, ``.py``, ``.whl``, ``.zip``, ``.tar.gz``,
    ``.git``), a version, extras or marker (``@ = < > ~ ! [ ;`` and what
    follows) are taken off, and ``ract.cli`` and ``ract.__main__`` are RACT.
    The value of ``--opt=value`` counts too (``--from=ract``). A name that
    only contains ``ract`` (``extract``, ``ract-ai``, ``ract.yaml``) does not.
    """
    plain = _plain(word)
    if not plain:
        return False
    candidates = [plain]
    if plain.startswith("-") and "=" in plain:
        candidates.append(_plain(plain.split("=", 1)[1]))
    return any(
        _is_ract_name(_cut_version(_leaf(c)))
        or _is_ract_name(_leaf(_cut_version(c)))
        or _is_ract_script(c)
        for c in candidates
    )


def person_flag(word: str) -> bool:
    """True when *word* is a flag only a person may choose, or an unambiguous
    start of one (argparse accepts ``--trust-pro`` for ``--trust-project``)."""
    name = _plain(word).split("=", 1)[0]
    if not name.startswith("--") or len(name) < 3:
        return False
    if name in _PERSON_FLAG_SET:
        return True
    return any(flag.startswith(name) for flag in _PERSON_FLAGS)


def names_governance(words: list[str] | tuple[str, ...]) -> bool:
    """True when a word names RACT and a later word is a step only a person takes.

    Governance verbs (``trust``, ``release``, ``policy``, ``handshakes``,
    ``intent``, ``operator-queue``, ``config``, ``provider``), ``approve``
    after a word ``ship``, and the flags in ``ract.person_flags``. Words
    before the first RACT word never count.
    """
    named = False
    shipped = False
    for word in words:
        if not named:
            named = names_ract(word)
            continue
        plain = _plain(word)
        if plain in _GOVERNANCE_WORDS:
            return True
        if plain == "ship":
            shipped = True
        elif plain == "approve" and shipped:
            return True
        elif plain.startswith("--") and person_flag(plain):
            return True
    return False


def classify(
    argv: list[str] | tuple[str, ...],
    policy: Policy | None,
    project: Path | str,
    *,
    model_written: frozenset[str] = frozenset(),
    path_env: str | None = None,
    also_outside: tuple[Path, ...] = (),
    user: UserRules | None = None,
) -> Match:
    """Refuse, ask or match *argv* under *policy* for the project at *project* (D4).

    V7-R01: the user layer (*user*, read from the user config folder when not
    given) is consulted before the project's rules: its tier-3 switch and its
    deny rules win over any project allow, and a deny beats an allow in every
    layer whatever order the rules are written in.
    """
    project = Path(project)
    original = tuple(str(a) for a in argv)
    if user is None:
        user = load_user_rules()
    off = user.allows_tier3()
    if off:
        return Match("refused", off, original, layer=USER)
    if not original or not original[0]:
        return Match("refused", "the command is empty", original)
    if any("\x00" in a for a in original):
        return Match("refused", "an argument holds a NUL character", original)
    inner, env_names, why = _strip_wrappers(list(original))
    if why:
        return Match("refused", why, original)
    if not inner:
        return Match("refused", "the wrapper names no command", original)
    if not inner[0].isascii():
        return Match(
            "refused",
            f"{inner[0]!r} is not a plain ASCII name (a look-alike is not the command)",
            original,
        )
    name = _name(inner[0])
    args = inner[1:]

    # ---- the hard floor: no rule allows these in argv mode
    if name in _NEVER:
        return Match("refused", f"{name} never matches: it {_NEVER[name]}", original)
    if name in _SHELLS:
        return Match(
            "refused", f"{name} is a shell: shells run only in shell mode", original
        )
    if inline_code(name, args):
        # Only the interpreter's own options count, up to -m or the script:
        # ``python -m pytest -c conf.ini`` is pytest's -c.
        return Match(
            "refused", f"{name} with inline code runs only in shell mode", original
        )
    wrapped = wrapped_code(args)
    if wrapped:
        return Match(
            "refused",
            f"a wrapped {wrapped} with inline code or a shell runs only in shell mode",
            original,
        )
    if name == "find" and _FIND_EXEC & set(args):
        return Match(
            "refused", "find with -exec, -ok or -delete never matches", original
        )
    # The structural rule, read over every word as the model wrote it (the
    # wrappers too): RACT named, then a verb or flag only a person chooses.
    if names_governance(original):
        return Match(
            "refused", "RACT's own governance is not run from inside a run", original
        )
    for tool, sub in _PUBLISH:
        if name == tool and sub in args[:2]:
            return Match("refused", f"{tool} {sub} publishes a package", original)

    # ---- executable resolution through a PATH without the project
    in_repo = "/" in inner[0] or "\\" in inner[0]
    if in_repo:
        candidate = (project / inner[0]).resolve()
        try:
            candidate.relative_to(project.resolve())
        except ValueError:
            return Match("refused", f"{inner[0]} is outside the project", original)
        if not candidate.is_file():
            return Match(
                "refused", f"{inner[0]} does not exist in the project", original
            )
        executable = str(candidate)
    else:
        found = resolve_executable(
            inner[0], _scrubbed_path(project, path_env), [project, *also_outside]
        )
        if found is None:
            return Match(
                "refused",
                f"{inner[0]} is not found on PATH outside the project",
                original,
            )
        executable = found
    if Path(executable).suffix.lower() in {".bat", ".cmd"} and not all(
        _PLAIN_ARG.match(a) for a in args
    ):
        return Match(
            "refused",
            f"{Path(executable).name} runs through cmd.exe, which reparses arguments; "
            "an argument here is not plain. hint: use shell mode",
            original,
            executable,
        )

    # ---- the destructive-command floor (V7-R07): no rule lifts it
    from ract.policy.shell_guard import judge as destructive  # noqa: PLC0415

    floor = destructive(inner, project, original[: len(original) - len(inner)])
    if floor is not None:
        return Match("refused", floor, original, executable)

    # ---- deny rules win, the user layer's first (V7-R01)
    denied = user_deny(user, inner)
    if denied is not None:
        return Match(
            "refused",
            f"denied by your user rule {list(denied)} (user layer)",
            original,
            executable,
            " ".join(denied),
            layer=USER,
        )
    if policy is not None:
        for rule in policy.commands.deny:
            if deny_matches(rule.argv, inner):
                return Match(
                    "refused",
                    f"denied by the rule {rule.argv} (project layer)",
                    original,
                    executable,
                    " ".join(rule.argv),
                    layer=PROJECT,
                )

    notes: list[str] = []
    if in_repo:
        notes.append("it runs repository code")
    asks_because: str | None = None
    if name == "git" and args:
        sub = next((a for a in args if not a.startswith("-")), "")
        if args[0].startswith("-"):
            asks_because = "git global options change what the subcommand does"
        elif sub in _REMOTE_GIT or (
            sub == "archive"
            and any(a == "--remote" or a.startswith("--remote=") for a in args)
        ):
            asks_because = "remote git always asks"
    elif name in _SUBCOMMAND_TOOLS and args and args[0].startswith("-"):
        asks_because = f"{name} global options change what the subcommand does"
    if asks_because is None and any(
        a.split("=", 1)[0] in _DANGEROUS_FLAGS for a in args
    ):
        asks_because = "an output or execution flag changes what the command does"
    if asks_because is None and (
        name in {"pytest", "py.test"}
        or (name in {"python", "python3", "py"} and args[:2] == ["-m", "pytest"])
    ):
        plugin = next((args[i + 1] for i, a in enumerate(args[:-1]) if a == "-p"), None)
        if plugin and (project / (plugin.replace(".", "/") + ".py")).is_file():
            asks_because = "pytest -p loads a plugin from the project"
    # B-215: a written file named in another case is the same file on
    # Windows, macOS and WSL under /mnt/c.
    written_folded = {w.replace("\\", "/").casefold() for w in model_written}
    written = [a for a in args if a.replace("\\", "/").casefold() in written_folded]
    if asks_because is None and written:
        asks_because = f"it names a file written in this session ({written[0]})"

    if policy is not None and asks_because is None:
        for allow in policy.commands.allow:
            if not _prefix(allow.argv, inner):
                continue
            if any(n not in allow.env_extra for n in env_names):
                asks_because = "it sets an environment variable the rule does not name"
                break
            return Match(
                "matches",
                f"the rule {allow.id}",
                original,
                executable,
                allow.id,
                in_repo,
                tuple(notes),
                file_digest(executable),
                layer=PROJECT,
            )
    return Match(
        "asks",
        asks_because or "no rule matches it",
        original,
        executable,
        None,
        in_repo,
        tuple(notes),
        file_digest(executable),
    )


__all__ = ["Match", "classify", "file_digest"]
