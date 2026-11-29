"""Resolve a path argument to a file inside the workspace, or refuse it.

LR:: Paths reach RACT from places the operator does not control: a model's
``expected_artifact``, the headers of a model-written diff, and, from v0.6,
tool-call arguments. Before this module each caller joined the string onto the
project directory itself. ``DiffApplier`` accepted ``../`` and absolute paths
from diff headers, and ``Executor._write_artifact`` refused absolute paths but
not ``..``, so a model could write outside the project. Every such path now
goes through ``resolve_workspace_path`` (ADR-0047 D2).

The checks run on the string first, before the disk is touched, and then on
the resolved location:

- refused outright: empty paths, NUL and other control characters, any ``..``
  segment (even one that would land inside the root), and ``/proc/*/root`` or
  ``/proc/*/cwd`` style synonyms;
- on Windows: drive-relative paths (``C:foo``), UNC and device paths
  (``\\\\server\\share``, ``\\\\?\\``, ``\\\\.\\``), reserved device names
  (``CON``, ``NUL``, ``COM1`` ...), alternate data streams (``name:stream``),
  components ending in a dot or space, and 8.3 short names (``GIT~1``);
- absolute paths are accepted only when they point inside the root;
- the deepest existing ancestor is resolved with ``realpath`` (which follows
  symlinks and Windows junctions) and must stay inside the resolved root;
- for writes: no existing component inside the root may be a symlink or a
  junction, nothing may be written under ``.git`` or ``.ract`` (a write to
  ``.git/hooks`` or ``.ract/hooks`` becomes code execution later), and no
  secret-shaped file or ``ract.yaml`` is written (the model is never shown
  one, so it has no valid replacement for it); nothing is written in RACT's
  user state folder (run traces, keys) or user config folder (the
  operator key, its pin), even when the workspace holds it;
- for ``send`` (the file's content goes into a model request): nothing under
  ``.git`` or ``.ract``, no secret-shaped name (``.env``, ``*.key`` ...) and
  no ``ract.yaml``/``ract.yml`` (it can hold literal api keys).
  ``.ract/operator.key`` and a ``.git/config`` remote URL with a token were
  reaching the provider in the step prompt before the write was refused
  (AUD-003). ``is_never_sent`` is the same rule for callers that already
  hold a path relative to the root.

Callers get a ``Rooted[Path]``; a refusal carries a hint that says what to
change. ``require_workspace_path`` raises ``WorkspacePathRefused`` instead,
for call sites that already report errors through exceptions.
"""

from __future__ import annotations

import fnmatch
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from ract.rooted import Rooted

Purpose = Literal["read", "write", "send"]

# Directories no RACT write may touch, at any depth (``sub/.git`` is a
# submodule's git directory). Compared case-insensitively.
PROTECTED_WRITE_DIRS = frozenset({".git", ".ract"})
# The configuration folders of coding agents: refused for every write, at any
# depth (ADR-0047 D3; V7-R08 moved the refusal from the write tools into the
# jail, so every write route has it). A fixed list, never narrowed.
AGENT_CONFIG_DIRS = frozenset(
    {".agents", ".claude", ".cursor", ".codex", ".continue", ".windsurf", ".aider"}
)
# Agent instruction files, which RACT and other agents read, at any depth. A
# write tool asks before changing one (tier 2); with sandbox.strict on the
# jail refuses them, and the other agents' instruction files below (V7-R08).
# Compared case-insensitively.
INSTRUCTION_FILES = frozenset({"ract.md", "agents.md", "claude.md"})
STRICT_INSTRUCTION_FILES = INSTRUCTION_FILES | frozenset(
    {
        ".cursorrules",
        ".windsurfrules",
        "gemini.md",
        "agents.override.md",
        "claude.local.md",
    }
)

# B-205: the one decision for file names that usually hold secrets. Every
# consumer derives from ``is_secret_shaped``: the never-sent rule (the read
# tool, every send), the write refusal, the step snapshot excludes, git_tools'
# staging refusal and the threat model's read check. Compared case-folded.
#
# The OpenSSH private key types, by their default names (a ``.pub`` is not
# one of them). Named one by one: ``id_*`` would also catch ``id_utils.py``.
SSH_KEY_NAMES = frozenset(
    {
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ecdsa_sk",
        "id_ed25519",
        "id_ed25519_sk",
        "id_xmss",
        "identity",
    }
)
_KEY_STORES = ("*.p12", "*.pfx", "*.jks", "*.keystore", "*.ppk", "*.kdbx")
_TOKEN_FILES = (".netrc", "_netrc", ".pypirc", ".git-credentials")
# A key or token kept as a plain data file (api_key.txt, github_access_token.env).
# Only data suffixes: api_key.py or access_token.md is source or prose.
_KEY_TEXT_STEMS = (
    "*api_key",
    "*apikey",
    "*secret_key",
    "*private_key",
    "*access_token",
)
_KEY_TEXT_SUFFIXES = (".txt", ".json", ".yaml", ".yml", ".toml", ".ini", ".env")
SECRET_NAME_GLOBS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    *_KEY_STORES,
    *_TOKEN_FILES,
    *sorted(SSH_KEY_NAMES),
    *(stem + suffix for stem in _KEY_TEXT_STEMS for suffix in _KEY_TEXT_SUFFIXES),
)

# Committed placeholder files (D-014): an env file named ``.env.`` and ending
# in one of these suffixes, exactly as written here (.env.example,
# .env.local.example). Another case (.ENV.EXAMPLE, .env.DIST) is not the
# placeholder convention and stays secret: the safe reading. Blocking a real
# placeholder stops a normal task; a real key pasted into one is the
# request-body scanner's job (S-022).
ENV_TEMPLATE_SUFFIXES = ("example", "sample", "template", "dist")


def is_env_template(name: str) -> bool:
    """True for a placeholder env file: ``.env.<...>.<template suffix>``, case as written."""
    return name.startswith(".env.") and name.rsplit(".", 1)[-1] in ENV_TEMPLATE_SUFFIXES


def is_secret_shaped(path: str) -> bool:
    """True when the last component of ``path`` usually holds secrets (B-205).

    A placeholder env file (``is_env_template``) is not secret-shaped.
    """
    name = re.split(r"[\\/]", path)[-1]
    if is_env_template(name):
        return False
    folded = name.casefold()
    return any(fnmatch.fnmatchcase(folded, pattern) for pattern in SECRET_NAME_GLOBS)


def secret_kind(path: str) -> str | None:
    """What a secret-shaped file is, in words for a refusal, or None."""
    if not is_secret_shaped(path):
        return None
    name = re.split(r"[\\/]", path)[-1].casefold()
    if name == ".env" or name.startswith(".env."):
        return "an environment file"
    if name in SSH_KEY_NAMES:
        return "an SSH private key file"
    if name.endswith(".pem"):
        return "a PEM key or certificate file"
    if name.endswith(".key"):
        return "a key file"
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in _KEY_STORES):
        return "a key store"
    return "a credentials file"


# RACT's own config can hold literal api_key values.
NEVER_SENT_NAMES = frozenset({"ract.yaml", "ract.yml"})


def is_never_sent(relative_path: str) -> bool:
    """True for a root-relative path under ``.git``/``.ract``, secret-shaped, or ract.yaml."""
    parts = [p for p in re.split(r"[\\/]", relative_path) if p and p != "."]
    if any(part.casefold() in PROTECTED_WRITE_DIRS for part in parts):
        return True
    if not parts:
        return False
    return parts[-1].casefold() in NEVER_SENT_NAMES or is_secret_shaped(parts[-1])


# S-020 (AUD-014): Microsoft's list also has COM0, LPT0 and the superscript
# digits, and CONIN$, CONOUT$ and CLOCK$ open devices too.
_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$", "clock$"}
    | {f"com{i}" for i in [*"0123456789", "\u00b9", "\u00b2", "\u00b3"]}
    | {f"lpt{i}" for i in [*"0123456789", "\u00b9", "\u00b2", "\u00b3"]}
)
_SHORT_NAME_RE = re.compile(r"^[^~]{1,6}~\d+(\.[^.]{0,3})?$")
_PROC_RE = re.compile(r"^/proc/[^/]+/(root|cwd)(/|$)")
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


@dataclass(frozen=True)
class Refusal:
    """Why a path was refused."""

    code: str
    message: str
    hint: str


class WorkspacePathRefused(ValueError):
    """Raised by ``require_workspace_path`` when a path is refused."""

    def __init__(self, refusal: Refusal) -> None:
        super().__init__(refusal.message)
        self.refusal = refusal


# MAX_PATH counts the terminating NUL, so 259 characters is the longest
# path Windows opens without long-path support (BUILDER review of H1).
_WINDOWS_MAX_PATH = 260


def _too_long(length: int, what: str) -> Refusal:
    return _refuse(
        "too_long",
        f"{what} is {length} characters; Windows refuses paths of "
        f"{_WINDOWS_MAX_PATH} characters or more",
        "Use a shorter folder or file name, or move the project to a shorter folder.",
    )


def _refuse(code: str, message: str, hint: str) -> Refusal:
    return Refusal(code, message, hint)


def _string_checks(raw: str, *, windows: bool) -> Refusal | None:
    if not raw or not raw.strip():
        return _refuse("empty", "the path is empty", "Name a file inside the project.")
    if any(ord(ch) < 32 or ch == "\x7f" for ch in raw):
        return _refuse(
            "control_character",
            "the path contains a NUL or control character",
            "Remove control characters from the path.",
        )
    if windows and len(raw) >= _WINDOWS_MAX_PATH:
        return _too_long(len(raw), "the path")
    segments = re.split(r"[\\/]", raw)
    if any(seg == ".." for seg in segments):
        return _refuse(
            "parent_segment",
            f"the path {raw!r} contains '..'",
            "Use a path relative to the project root without '..'.",
        )
    if _PROC_RE.match(raw.replace("\\", "/")):
        return _refuse(
            "proc_synonym",
            f"the path {raw!r} names another process's root or working directory",
            "Use a path relative to the project root.",
        )
    if not windows:
        return None
    pure = PureWindowsPath(raw)
    if raw.startswith(("\\\\", "//")):
        return _refuse(
            "unc_or_device",
            f"the path {raw!r} is a UNC or device path",
            "Use a path relative to the project root.",
        )
    if pure.drive and not pure.root:
        return _refuse(
            "drive_relative",
            f"the path {raw!r} is relative to a drive, not to the project",
            "Use a path relative to the project root.",
        )
    for seg in segments:
        if not seg or seg == "." or (pure.drive and seg == pure.drive):
            continue
        if ":" in seg:
            return _refuse(
                "alternate_data_stream",
                f"the path component {seg!r} names an alternate data stream",
                "Remove ':' from the file name.",
            )
        if seg != seg.rstrip(" ."):
            return _refuse(
                "trailing_dot_or_space",
                f"the path component {seg!r} ends in a dot or space, which Windows drops",
                "Remove the trailing dot or space.",
            )
        if seg.split(".")[0].strip().lower() in _WINDOWS_RESERVED:
            return _refuse(
                "reserved_device_name",
                f"the path component {seg!r} is a Windows device name",
                "Choose a different file name.",
            )
        if _SHORT_NAME_RE.match(seg) and os.name != "nt":
            # Windows rules checked on another system: no volume to ask whether
            # the name is an alias, so the shape is refused. On Windows the
            # location check asks the volume (S-020, AUD-014).
            return _refuse(
                "short_name",
                f"the path component {seg!r} looks like an 8.3 short name",
                "Use the full file or directory name.",
            )
    return None


def _long_name(path: Path) -> str | None:
    """The last part of *path*'s long name on this Windows volume, or None."""
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    get_long = ctypes.windll.kernel32.GetLongPathNameW  # type: ignore[attr-defined]
    if not get_long(str(path), buffer, len(buffer)):
        return None
    return Path(buffer.value).name


def _is_link_or_junction(path: Path) -> bool:
    if os.path.islink(path):
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    attributes = getattr(st, "st_file_attributes", 0)
    return bool(attributes & _FILE_ATTRIBUTE_REPARSE_POINT)


def _ract_folder(
    root_real: Path, rel_parts: tuple[str, ...], *, fold: bool
) -> Refusal | None:
    """A refusal when a write target lies in RACT's user state or config folder.

    A folder is refused only when the workspace itself is not inside it:
    then every target is, and the check would refuse all writes.
    """
    from ract.core.keys import _default_state_dir  # noqa: PLC0415
    from ract.policy import config_dir  # noqa: PLC0415

    target = os.path.realpath(root_real.joinpath(*rel_parts))
    named = "/".join(rel_parts)
    for code, folder, holds in (
        (
            "state_folder",
            _default_state_dir(),
            "user state folder, where RACT keeps run traces, keys, the "
            "trust store, approvals and the egress ledger",
        ),
        (
            "config_folder",
            config_dir(),
            "user config folder, where RACT keeps the operator key, its "
            "pin and your user rules",
        ),
    ):
        real = os.path.realpath(folder)
        if _same_or_inside(str(root_real), real, fold=fold):
            continue
        if _same_or_inside(target, real, fold=fold):
            return _refuse(
                code,
                f"{named!r} is in RACT's {holds}",
                "Name a project file outside RACT's own folders.",
            )
    return None


def _strict_instruction_file(
    root_real: Path, rel_parts: tuple[str, ...]
) -> Refusal | None:
    """A refusal for an instruction file or the prompts folder under strict (V7-R08).

    The user file's answer is kept while the file is unchanged, and
    ``ract.yaml`` (for the prompts folder) is read only when strict is on.
    A user file that cannot be used counts as strict.
    """
    from ract.policy.layers import strict_writes  # noqa: PLC0415

    why = strict_writes()
    if not why:
        return None
    folded = "/".join(p.casefold() for p in rel_parts)
    if rel_parts[-1].casefold() not in STRICT_INSTRUCTION_FILES:
        from ract.tools.write import _prompts_dir  # noqa: PLC0415

        prompts = _prompts_dir(root_real).casefold()
        if folded != prompts and not folded.startswith(prompts + "/"):
            return None
    setting = (
        "sandbox.strict is on in your user configuration"
        if why == "on"
        else f"{why}, so sandbox.strict is taken as on"
    )
    return _refuse(
        "instruction_file",
        f"{'/'.join(rel_parts)!r} is one of the agent instruction files "
        "(ract.md, AGENTS.md, CLAUDE.md and the like), which RACT and other "
        f"agents read, or the prompts folder, and {setting}; no tool writes it",
        "Edit instruction files yourself. Name a project file.",
    )


def _same_or_inside(child: str, parent: str, *, fold: bool) -> bool:
    if fold:
        child, parent = child.casefold(), parent.casefold()
    parent = parent.rstrip("\\/")
    return (
        child == parent
        or child.startswith(parent + os.sep)
        or child.startswith(parent + "/")
    )


def resolve_workspace_path(
    root: Path | str,
    user_path: str | os.PathLike[str],
    *,
    purpose: Purpose = "read",
    windows: bool | None = None,
) -> Rooted[Path]:
    """Return the absolute path inside ``root`` that ``user_path`` names.

    ``windows`` selects the Windows string rules; it defaults to the current
    platform so tests can exercise both rule sets anywhere.
    """
    win = (os.name == "nt") if windows is None else windows
    fold = win or sys.platform == "darwin"
    raw = os.fspath(user_path)
    refusal = _string_checks(raw, windows=win)
    if refusal is None and not win and re.match(r"^[A-Za-z]:[\\/]", raw):
        # B-136 (Linux, B-046): a Windows drive path is not absolute on POSIX,
        # so it was read as a relative name inside the project. A path written
        # for another machine's root is refused everywhere.
        refusal = _refuse(
            "outside_root",
            f"the drive path {raw!r} names another machine's root",
            "Use a path inside the project, relative to its root.",
        )
    if refusal is None:
        root_real = os.path.realpath(os.fspath(root))
        candidate = Path(raw)
        is_abs = (
            candidate.is_absolute()
            or PurePosixPath(raw.replace("\\", "/")).is_absolute()
        )
        if is_abs:
            target_str = os.path.realpath(raw)
            if not _same_or_inside(target_str, root_real, fold=fold):
                refusal = _refuse(
                    "outside_root",
                    f"the absolute path {raw!r} is outside the project",
                    "Use a path inside the project, relative to its root.",
                )
            else:
                rel_parts = Path(os.path.relpath(target_str, root_real)).parts
        else:
            rel_parts = tuple(p for p in re.split(r"[\\/]", raw) if p and p != ".")
        if refusal is None:
            refusal = _location_checks(
                Path(root_real), rel_parts, purpose=purpose, fold=fold, windows=win
            )
            full = Path(root_real).joinpath(*rel_parts)
            # Windows measures the whole path, the project folder included.
            if refusal is None and win and len(str(full)) >= _WINDOWS_MAX_PATH:
                refusal = _too_long(len(str(full)), "the full path")
            if refusal is None:
                return Rooted(
                    value=full,
                    assumption=f"{raw!r} names a location inside the project root.",
                    confidence=1.0,
                    provenance=["workspace_path.resolve", f"purpose:{purpose}"],
                )
    assert refusal is not None
    return Rooted(
        value=None,
        assumption=f"{raw!r} names a location inside the project root.",
        confidence=0.0,
        provenance=["workspace_path.resolve", f"refused:{refusal.code}"],
        error=f"path refused: {refusal.message}",
        hint=refusal.hint,
    )


def _location_checks(
    root_real: Path,
    rel_parts: tuple[str, ...],
    *,
    purpose: Purpose,
    fold: bool,
    windows: bool = False,
) -> Refusal | None:
    if not rel_parts:
        return _refuse(
            "is_root",
            "the path is the project root itself",
            "Name a file inside the project.",
        )
    if purpose == "write":
        for part in rel_parts:
            if part.casefold() in PROTECTED_WRITE_DIRS:
                return _refuse(
                    "protected_directory",
                    f"writes under {part!r} are not allowed",
                    f"RACT never writes into {part}/. Choose a path outside it.",
                )
            if part.casefold() in AGENT_CONFIG_DIRS:
                return _refuse(
                    "agent_config",
                    f"{part!r} is an agent configuration directory and no tool "
                    "writes there",
                    "Edit agent configuration yourself. Name a project file.",
                )
        strict = _strict_instruction_file(root_real, rel_parts)
        if strict is not None:
            return strict
        if is_secret_shaped(rel_parts[-1]):
            # The model is never shown these files, so it cannot have a
            # valid replacement for one; the step snapshot leaves them out
            # for the same reason.
            return _refuse(
                "secret_shaped",
                f"{rel_parts[-1]!r} usually holds secrets and RACT does not write it",
                "Edit credential files yourself. Name a different file.",
            )
        # A workspace that holds RACT's state or config folder (a project
        # at the home folder) does not make the trace or the keys the
        # model's to write.
        own = _ract_folder(root_real, rel_parts, fold=fold)
        if own is not None:
            return own
        if rel_parts[-1].casefold() in NEVER_SENT_NAMES:
            # A model that rewrites RACT's config could point the next run
            # at another provider; the operator edits it.
            return _refuse(
                "ract_config",
                f"{rel_parts[-1]!r} is RACT's configuration and RACT does not write it",
                "Edit ract.yaml yourself. Name a project file.",
            )
    if purpose == "send" and is_never_sent("/".join(rel_parts)):
        return _refuse(
            "never_sent",
            f"{'/'.join(rel_parts)!r} is RACT or git state, or usually holds "
            "secrets, and is never sent to a model",
            "Name a project source file. Keep credentials out of model requests.",
        )
    # Walk existing components: none may lead outside the root, and for
    # writes none may be a symlink or junction.
    current = root_real
    for i, part in enumerate(rel_parts):
        current = current / part
        if not os.path.lexists(current):
            break
        if windows and os.name == "nt" and _SHORT_NAME_RE.match(part):
            # S-020 (AUD-014): an existing name of 8.3 shape is refused only when
            # it is another name's alias; "a~1.txt" as itself is a file like any.
            long_name = _long_name(current)
            if long_name is not None and long_name.casefold() != part.casefold():
                return _refuse(
                    "short_name",
                    f"the path component {part!r} is the 8.3 short name of {long_name!r}",
                    "Use the full file or directory name.",
                )
        if purpose == "write" and _is_link_or_junction(current):
            return _refuse(
                "symlink_in_path",
                f"{'/'.join(rel_parts[: i + 1])!r} is a symlink or junction",
                "RACT does not write through links. Write to the real path.",
            )
        resolved = os.path.realpath(current)
        if not _same_or_inside(resolved, str(root_real), fold=fold):
            return _refuse(
                "escapes_root",
                f"{'/'.join(rel_parts[: i + 1])!r} resolves outside the project",
                "The path leads out of the project through a link. Use a path inside it.",
            )
    if purpose == "send":
        # B-211: the never-sent check above reads the typed name; a junction or
        # a symlink a repository ships ("lnk -> .ract") passed it while the
        # read went to RACT or git state. The target it resolves to is checked too.
        target = root_real.joinpath(*rel_parts)
        if os.path.lexists(target):
            resolved = os.path.realpath(target)
            if _same_or_inside(resolved, str(root_real), fold=fold):
                real_rel = os.path.relpath(resolved, root_real).replace(os.sep, "/")
                if real_rel != "." and is_never_sent(real_rel):
                    return _refuse(
                        "never_sent",
                        f"{'/'.join(rel_parts)!r} resolves to {real_rel!r}, which is RACT "
                        "or git state, or usually holds secrets, and is never sent to a model",
                        "Name a project source file. Keep credentials out of model requests.",
                    )
    if purpose == "write" and _is_hard_linked(root_real.joinpath(*rel_parts)):
        # S-020 (AUD-015): a write goes through the shared file, which may be
        # outside the project.
        return _refuse(
            "hard_link",
            f"{'/'.join(rel_parts)!r} is a hard link (the same file has another name)",
            "RACT does not write through hard links. Copy the file to a new name first.",
        )
    return None


def _is_hard_linked(path: Path) -> bool:
    """True for an existing regular file with more than one name."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink > 1


def require_workspace_path(
    root: Path | str,
    user_path: str | os.PathLike[str],
    *,
    purpose: Purpose = "read",
    windows: bool | None = None,
) -> Path:
    """Like ``resolve_workspace_path`` but raises ``WorkspacePathRefused``."""
    result = resolve_workspace_path(root, user_path, purpose=purpose, windows=windows)
    if result.value is None:
        code = result.provenance[-1].removeprefix("refused:")
        message = (result.error or "").removeprefix("path refused: ")
        raise WorkspacePathRefused(Refusal(code, message, result.hint or ""))
    return result.value


def on_disk_name(root: Path | str, name: str) -> str:
    """``name`` as the file system spells it (H5): the on-disk case when the file exists.

    On Windows "Readme.md" and "README.md" are one file; a report must name the
    file the disk holds. A name that does not exist, or a folder that cannot be
    listed, is returned as given.
    """
    target = Path(root) / name
    try:
        entries = list(os.scandir(target.parent))
    except OSError:
        return name  # nothing to compare with: the plan's spelling stands
    names = [entry.name for entry in entries]
    if target.name in names:
        return name  # the exact spelling exists (a case-sensitive file system)
    for found in names:
        if found.casefold() == target.name.casefold():
            return Path(name).with_name(found).as_posix()
    return name
