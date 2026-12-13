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
_SHELLS = {"sh", "bash", "zsh", "fish", "dash", "ksh", "cmd", "powershell", "pwsh"}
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
# cutting a release (``ship approve`` is checked by ``_is_governance``).
_GOVERNANCE_VERBS = {"trust", "release"}
# Switches ``ract`` removes from its arguments wherever they stand.
_DROPPED_SWITCHES = {"--no-color", "--no-network", "--plain"}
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
    ``pythonw``, ``pypy3`` are ``python`` and ``pypy``; G-214 M1).
    """
    base = Path(arg.replace("\\", "/")).name.lower()
    for suffix in (".exe", ".cmd", ".bat", ".com"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return re.sub(r"^(python|pypy)[0-9.]*w?$", r"\1", base)


def inline_code(name: str, args: list[str]) -> bool:
    """True when *args* give interpreter *name* code to run on the command line (M1)."""
    if name in _ALWAYS_CODE:
        return True
    if name == "deno":
        return next((a for a in args if not a.startswith("-")), "") == "eval"
    pattern = _EVAL.get(name)
    if pattern is None:
        return False
    skip = False
    for token in args:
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
            if inline_code(name, args[i + 1 :]):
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
    while argv and _name(argv[0]) in _WRAPPERS:
        wrapper = _name(argv[0])
        rest = argv[1:]
        if wrapper == "env":
            while rest and "=" in rest[0] and not rest[0].startswith("-"):
                names.append(rest[0].split("=", 1)[0])
                rest = rest[1:]
            if rest and rest[0].startswith("-"):
                return [], names, "env options change the environment (env -i, -u, -S)"
        elif wrapper == "timeout":
            while rest and rest[0].startswith("-"):
                rest = rest[1:]
            rest = rest[1:]  # the duration
        else:
            while rest and rest[0].startswith("-"):
                rest = rest[1:]
                if (
                    wrapper in {"nice", "ionice"}
                    and rest
                    and rest[0].lstrip("-").isdigit()
                ):
                    rest = rest[1:]
        argv = rest
    return argv, names, None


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
    interpreter = _name(str(argv[0])) in {"python", "pypy"}
    if interpreter:
        words = _split_interpreter_options(words)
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


def _split_interpreter_options(words: list[str]) -> list[str]:
    """``-Im`` as ``-I -m`` and ``-mpip`` as ``-m pip``, as the interpreter reads them.

    Only the leading options (before the first operand) are split; ``-m`` and
    ``-c`` end the cluster, and the rest of the word is their value.
    """
    out: list[str] = []
    index = 0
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


def _is_governance(ract_args: list[str]) -> bool:
    """True when these arguments to ``ract`` are a step only a person takes.

    The switches ``ract`` drops wherever they stand (``--no-color``,
    ``--no-network``, ``--plain``) do not hide the verb. ``ract trust``,
    ``ract release`` and ``ract ship approve`` are governance too: a model
    must never trust a repository, approve a ship report or cut a release.
    """
    words = [a for a in ract_args if a not in _DROPPED_SWITCHES]
    # ``ract run <verb>`` is ``ract <verb>``: the CLI drops a leading ``run``.
    while words and words[0] == "run":
        words = words[1:]
    if not words:
        return False
    if words[0] in _GOVERNANCE or words[0] in _GOVERNANCE_VERBS:
        return True
    if words[0] == "ship":
        sub = next((w for w in words[1:] if not w.startswith("-")), None)
        return sub == "approve"
    return False


_RACT_MODULES = {"ract", "ract.cli", "ract.__main__"}
# Runners that start another program by name (``uv run ract trust``).
_RUNNERS = {"uv", "uvx", "pipx", "pipenv", "poetry"}
# Where a runner's package spec ends and its version or extras begin.
_RUNNER_PACKAGE_SPEC = re.compile(r"[@=<>~!\[;]")
_PY_LAUNCHER_VERSION = re.compile(r"^-(3(\.\d+)?|2(\.\d+)?|V:.*)$")


def ract_arguments(name: str, args: list[str], depth: int = 0) -> list[str] | None:
    """The arguments RACT would get when program *name* with *args* starts RACT.

    None when it does not. Covers ``ract`` itself, ``python -m ract.cli`` after
    any interpreter options (and the ``py`` launcher's version option), and a
    runner (uv, uvx, pipx, pipenv, poetry, or one of them as ``python -m``)
    whose target is RACT, however deep the runner's own options and words go.
    For a runner this is the first reading; :func:`ract_argument_readings`
    gives every reading, which the governance check uses.
    """
    readings = ract_argument_readings(name, args, depth)
    return readings[0] if readings else None


def ract_argument_readings(
    name: str, args: list[str], depth: int = 0
) -> list[list[str]]:
    """Every way program *name* with *args* could start RACT, as RACT's arguments.

    A runner's option values are not told apart from its program here: in
    ``uvx --from ract ract trust`` the word ``ract`` after ``--from`` is a
    package name, and the program is the second ``ract``. Each word that
    could be the program gives a reading, so a check that refuses when ANY
    reading is refused cannot be steered by an option value.
    """
    if depth > 4:
        # Not reachable through a runner: its one pass reads every later word
        # at depth one, so no reading hides behind this limit.
        return []
    if name == "ract":
        return [args]
    if name in _RUNNERS:
        # One pass over the words (never a word per word per runner, which
        # grows without bound on a long command): each word that names ract
        # gives a reading, and each that names python reads on from there.
        # A runner's program word may carry a version or extras
        # (``ract@1.0``, ``ract==0.7``, ``ract[x]``); that is still ract.
        found: list[list[str]] = []
        for index, word in enumerate(args):
            program = _name(_RUNNER_PACKAGE_SPEC.split(word, maxsplit=1)[0])
            rest = args[index + 1 :]
            if program == "ract":
                found.append(rest)
            elif program in {"python", "py"}:
                found.extend(
                    _python_ract_arguments(program, rest, depth + 1, in_runner=True)
                    or []
                )
        return found
    single = _python_ract_arguments(name, args, depth)
    return [] if single is None else single


def _python_ract_arguments(
    name: str, args: list[str], depth: int, *, in_runner: bool = False
) -> list[list[str]] | None:
    """The readings when *name* is python or the py launcher; None otherwise.

    With *in_runner* (a python word met inside a runner's one-pass scan), a
    ``-m <runner>`` gives no reading of its own: the scan already reads
    every later word as a possible program, so reading the rest again would
    only repeat it, and repeating it once per python word is what made a long
    hostile command slow.
    """
    if name not in {"python", "py"}:
        return None
    words = args
    if name == "py" and words and _PY_LAUNCHER_VERSION.match(words[0]):
        words = words[1:]
    split = _split_interpreter_options(words)
    index = 0
    while index < len(split):
        word = split[index]
        if word == "-m":
            if index + 1 >= len(split):
                return None
            module, rest = split[index + 1], split[index + 2 :]
            if module in _RACT_MODULES:
                return [rest]
            if module in _RUNNERS:
                # ``python -m uv run ract ...``, and pipx, poetry, pipenv the same.
                if in_runner:
                    return []
                return ract_argument_readings(module, rest, depth + 1)
            return None
        if word in {"-X", "-W", "-Q"}:
            index += 2
        elif word.startswith("-") and word != "-":
            index += 1
        else:
            return None
    return None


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
    # Every reading counts: an option value that names ract cannot stand in
    # for the program and hide a governance verb behind it.
    if any(_is_governance(reading) for reading in ract_argument_readings(name, args)):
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
