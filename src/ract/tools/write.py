"""The write tools and the repository map (ADR-0047 D1, D3, D4; B-110 D1).

LR:: A write tool changes files only inside the root it is given (the step
worktree, in the agent loop), only through the one path resolver, and only
on what the model has read: an existing file is changed only when the
caller passes the digest the file has now, so a model cannot overwrite what
it did not see. Writes land through a temporary file in the same directory
and ``os.replace``. A file that is not clean UTF-8 can be read and not
edited. Edits keep the file's byte order mark and its line ending style.

The tier of a call is the highest of the tool's declared tier and the tiers
of the paths it touches (D3): a control file or a file another program acts
on by itself is tier 2; ``.git``, ``.ract`` and the agent-configuration
directories of coding tools are refused for every tool. ``call_tier`` gives
that tier; the tier gate and the approvals are D6.

Changing or removing a test file that is already there (``is_test_path``:
a ``tests``, ``test`` or ``__tests__`` folder, ``test_*.py``,
``*_test.py``, ``conftest.py``, the test runner's own configuration, and
``*.test.*`` or ``*.spec.*`` files) is tier 2 as well, so a fix cannot
quietly rewrite the check that judges it; creating a new test file stays
tier 1, so writing tests first is not slowed. A file that exists with no
bytes is judged as a new file at its path, and is judged again when the
write happens. A held-out check
(``verify.held_out``) is refused for every write tool.
"""

from __future__ import annotations

import ast
import contextlib
import contextvars
import fnmatch
import hashlib
import os
import re
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ract import turn_context
from ract.core.threat_model import CapabilityTier
from ract.external_content import NONE
from ract.protected_paths import (
    EXECUTABLE_CONFIG_DIRS,
    EXECUTABLE_CONFIG_NAMES,
    INSTRUCTION_FILES,
    RUNNER_CONFIG_FILES,
)
from ract.tools import ToolRefused, ToolResult, ToolSpec
from ract.workspace_path import (
    AGENT_CONFIG_DIRS,
    require_workspace_path,
    WorkspacePathRefused,
)

WRITE_CAP_BYTES = 16 * 1024
MAP_CAP_BYTES = 64 * 1024
MAX_FILE_BYTES = 2 * 1024 * 1024
MAP_MAX_FILES = 2000
_BOM = b"\xef\xbb\xbf"

# D3: AGENT_CONFIG_DIRS (refused for every tool, at any depth) and the
# instruction files live in the path jail (``workspace_path``), so every
# write route has them. RACT control files (ract.yaml itself stays refused
# by the path resolver):
GUIDANCE_FILES = INSTRUCTION_FILES
# D3: files some program acts on by itself.
# (The folders and names are the shared list in ``ract.protected_paths``.)
EXECUTABLE_CONFIG_GLOBS = tuple(f"{d}/*" for d in EXECUTABLE_CONFIG_DIRS) + tuple(
    EXECUTABLE_CONFIG_NAMES
)
# Test folders and files: changing one that exists is tier 2 (``path_tier``).
TEST_DIRS = frozenset({"tests", "test", "__tests__"})
TEST_FILE_GLOBS = (
    "test_*.py",
    "*_test.py",
    "conftest.py",
    "pytest.ini",
    "tox.ini",
    "noxfile.py",
    "*.test.*",
    "*.spec.*",
    "*_test.go",
    "*_spec.rb",
)
# Files that decide how tests, builds and packages run: tier 2 at any depth,
# even when new, so a step cannot add one that changes what the check does.
RUNNER_CONFIG_GLOBS = (
    "jest.config.*",
    "vitest.config.*",
    "vitest.workspace.*",
    ".mocharc*",
    "karma.conf.*",
)


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WriteFileArgs(_Args):
    path: str = Field(min_length=1, max_length=4096)
    content: str = Field(max_length=MAX_FILE_BYTES)
    expected_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    create: bool = False


class EditFileArgs(_Args):
    path: str = Field(min_length=1, max_length=4096)
    old: str = Field(min_length=1, max_length=MAX_FILE_BYTES)
    new: str = Field(max_length=MAX_FILE_BYTES)
    expected_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    replace_all: bool = False


class DeleteFileArgs(_Args):
    path: str = Field(min_length=1, max_length=4096)
    expected_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class MoveFileArgs(_Args):
    path: str = Field(min_length=1, max_length=4096)
    destination: str = Field(min_length=1, max_length=4096)
    expected_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class ApplyPatchArgs(_Args):
    patch: str = Field(min_length=1, max_length=MAX_FILE_BYTES)


class RepoMapArgs(_Args):
    path: str = Field(default=".", min_length=1, max_length=4096)
    include_ignored: bool = False


# ------------------------------------------------------------------ tiers


_prompts_seen: dict[str, tuple[str, str]] = {}


def _prompts_dir(root: Path) -> str:
    """The configured ``prompts_dir`` (relative, posix), or "prompts".

    ``ract.yaml`` is read capped (``untrusted_file``) and parsed in a bounded
    child process; the answer is kept by the SHA-256 of its bytes, so an
    unchanged file is parsed once. A missing, refused or broken file gives
    "prompts"; it is reported where the config is loaded.
    """
    from ract import untrusted_file
    from ract.bounded_parse import Unparsed, parse
    from ract.trust import MAX_CONFIG_BYTES

    path = Path(root) / "ract.yaml"
    try:
        raw = untrusted_file.read_untrusted(path, max_bytes=MAX_CONFIG_BYTES)
    except untrusted_file.UntrustedFileRefused:
        raw = None  # refused here as where the config is loaded
    if raw is None:
        return "prompts"
    digest = hashlib.sha256(raw).hexdigest()
    seen = _prompts_seen.get(str(path))
    if seen is not None and seen[0] == digest:
        return seen[1]
    try:
        data = parse("yaml-config", raw.decode("utf-8", "replace")) or {}
    except Unparsed:
        data = {}  # a broken ract.yaml is reported where it is loaded
    value = data.get("prompts_dir") if isinstance(data, dict) else None
    text = str(value or "prompts").replace("\\", "/").strip("/") or "prompts"
    _prompts_seen[str(path)] = (digest, text)
    return text


def _in_venv(root: Path, rel: str) -> bool:
    """True when a folder above *rel* holds ``pyvenv.cfg`` (a virtual environment)."""
    parts = rel.split("/")[:-1]
    for i in range(1, len(parts) + 1):
        if (root.joinpath(*parts[:i]) / "pyvenv.cfg").is_file():
            return True
    return False


def is_test_path(rel: str) -> bool:
    """True when *rel* is a test file or sits in a test folder."""
    from ract.held_out import path_key

    parts = [p.casefold() for p in path_key(rel).split("/") if p]
    if not parts:
        return False
    if any(p in TEST_DIRS for p in parts[:-1]):
        return True
    return any(fnmatch.fnmatchcase(parts[-1], g) for g in TEST_FILE_GLOBS)


def is_runner_config(rel: str) -> bool:
    """True for a file that decides how tests, builds or packages run."""
    from ract.held_out import path_key

    name = path_key(rel).rsplit("/", 1)[-1].casefold()
    return name in RUNNER_CONFIG_FILES or any(
        fnmatch.fnmatchcase(name, g) for g in RUNNER_CONFIG_GLOBS
    )


def path_tier(root: Path, rel: str, *, existed: bool | None = None) -> CapabilityTier:
    """The tier of writing *rel* (D3). Raises ToolRefused for a protected path.

    *rel* is read the way the file system reads it in *root* (``path_key``:
    links followed, ``.``, ``..``, repeated slashes and, on Windows, trailing
    dots and spaces folded), so another spelling of a file has its tier. A
    test file that exists (``is_test_path``; *existed* says so when the file
    may since have changed) is tier 2 and a new one tier 1; a runner or
    build configuration file (``is_runner_config``) is tier 2 even when new.
    A file of zero bytes is judged as a new file at that path; a link, or a
    size that cannot be read, is judged as a file that exists. The file is
    read both as written (its own name, not followed) and where it leads.
    """
    from ract.held_out import path_key

    posix = path_key(rel, root)
    if posix == ".." or posix.startswith("../"):
        raise ToolRefused(f"{rel} is outside the project", "use a path inside it")
    parts = [p.casefold() for p in posix.split("/") if p]
    if not parts:
        raise ToolRefused("the project root itself cannot be written", "name a file")
    if any(p in (".git", ".ract") for p in parts) or any(
        p in AGENT_CONFIG_DIRS for p in parts
    ):
        raise ToolRefused(
            f"{posix} is under a protected directory (.git, .ract or an agent "
            "configuration directory) and no tool writes there",
            "write a project file instead",
        )
    folded = "/".join(parts)
    prompts = _prompts_dir(root).casefold()
    if parts[-1] in GUIDANCE_FILES or folded == "ract.yaml":
        return CapabilityTier.TIER_2_ENV
    if folded == prompts or folded.startswith(prompts + "/"):
        return CapabilityTier.TIER_2_ENV
    for pattern in EXECUTABLE_CONFIG_GLOBS:
        if fnmatch.fnmatchcase(folded, pattern) or (
            pattern.endswith("/*") and folded.startswith(pattern[:-1])
        ):
            return CapabilityTier.TIER_2_ENV
    if _in_venv(root, posix):
        return CapabilityTier.TIER_2_ENV
    if is_runner_config(posix):
        return CapabilityTier.TIER_2_ENV
    # The path as written is read too: ``posix`` has links followed, so a
    # link to a file of zero bytes would read as that empty file, not a link.
    there = (
        (_is_link(root, rel) or _exists_for_tier(root / posix))
        if existed is None
        else existed
    )
    if is_test_path(posix) and there:
        return CapabilityTier.TIER_2_ENV
    return CapabilityTier.TIER_1_WRITE


def _is_link(root: Path, rel: str) -> bool:
    """Whether the file *rel* names in *root*, read as written, is a link.

    The folder it is in is resolved the way the file system opens it (links
    and ``..`` followed), and the file's own name is read there without
    following it. A file whose state cannot be read counts as a link (it
    fails closed); a file that is not there does not.
    """
    text = rel.replace(chr(92), "/").rstrip("/")
    name = text.rsplit("/", 1)[-1]
    if name in ("", ".", ".."):
        return False
    folder = os.path.realpath(os.path.dirname(os.path.join(root, text)))
    try:
        return stat.S_ISLNK(os.lstat(os.path.join(folder, name)).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _exists_for_tier(full: Path) -> bool:
    """Whether *full* counts as a file that exists, for its tier.

    A regular file of zero bytes counts as not there (it is judged as a new
    file at its path). A link, a folder, a file with bytes, or a path whose
    state cannot be read counts as there. The path is read once, without
    following a link.
    """
    try:
        info = os.lstat(full)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return not (stat.S_ISREG(info.st_mode) and info.st_size == 0)


_approved_tier: contextvars.ContextVar[CapabilityTier | None] = contextvars.ContextVar(
    "ract_write_approved_tier", default=None
)


def current_approved_tier() -> CapabilityTier | None:
    """The tier the tool gate judged for the write now running, or None."""
    return _approved_tier.get()


@contextlib.contextmanager
def approved_tier(tier: CapabilityTier) -> Iterator[None]:
    """Run a write under the tier the gate judged for it (see ``_still_judged``)."""
    token = _approved_tier.set(tier)
    try:
        yield
    finally:
        _approved_tier.reset(token)


def _still_judged(root: Path, rel: str, current: bytes) -> None:
    """Refuse a write whose file gained content after the gate judged it.

    LR:: The gate reads the size of an empty file once, to give it the tier a
    new file has. The write reads the file again: when it now has bytes and
    that tier is below tier 2 while the file would be tier 2, the file
    changed in between and the write is refused, so the tier is never stale.
    A write outside the gate (no judged tier) is not compared.
    """
    judged = _approved_tier.get()
    if judged is None or _ORDER[judged] >= _ORDER[CapabilityTier.TIER_2_ENV]:
        return
    if current and path_tier(root, rel, existed=True) is CapabilityTier.TIER_2_ENV:
        raise ToolRefused(
            f"{rel} changed since it was checked (it has content now) and is a "
            "tier 2 file",
            "re-read the file and ask again",
        )


_ORDER = {
    CapabilityTier.TIER_0_READ: 0,
    CapabilityTier.TIER_1_WRITE: 1,
    CapabilityTier.TIER_2_ENV: 2,
    CapabilityTier.TIER_3_EXTERNAL: 3,
}


def highest(*tiers: CapabilityTier) -> CapabilityTier:
    return max(tiers, key=lambda t: _ORDER[t])


def targets(name: str, args: BaseModel) -> list[str]:
    """The paths a call writes, removes or creates."""
    if isinstance(args, MoveFileArgs):
        return [args.path, args.destination]
    if isinstance(args, ApplyPatchArgs):
        return [f.path for f in _parse_patch(args.patch)]
    path = getattr(args, "path", None)
    return [path] if path and name != "repo_map" else []


def call_tier(spec: ToolSpec, args: BaseModel, root: Path) -> CapabilityTier:
    """The tier of this call: the declared tier raised by the paths it touches (D1, D3)."""
    tier = spec.tier
    if spec.mutates:
        for rel in targets(spec.name, args):
            tier = highest(tier, path_tier(root, rel))
    return tier


# ------------------------------------------------------------------ helpers


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _target(root: Path, raw: str) -> tuple[Path, str]:
    """The file *raw* names for a write, and its relative form; ToolRefused when refused."""
    try:
        full = require_workspace_path(root, raw, purpose="write")
    except WorkspacePathRefused as exc:
        raise ToolRefused(str(exc), "use a path inside the project") from exc
    rel = Path(os.path.relpath(full, os.path.realpath(root))).as_posix()
    path_tier(root, rel)  # raises for a protected path
    from ract import held_out

    held = held_out.paths_for(root)
    if held_out.is_held_out(rel, held, root) or held_out.is_held_out(raw, held, root):
        raise ToolRefused(f"{rel} {held_out.REFUSAL}", "change a project file instead")
    return full, rel


def _text_of(data: bytes, rel: str) -> str:
    """The file as text without its BOM; ToolRefused when it is not clean UTF-8."""
    try:
        return data.removeprefix(_BOM).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolRefused(
            f"{rel} is not clean UTF-8 (byte {exc.start}); it can be read and not edited",
            "edit a text file, or change this one yourself",
        ) from exc


def _existing(full: Path, rel: str, expected: str | None) -> bytes:
    """The bytes of an existing file whose digest is *expected*."""
    if not full.is_file():
        raise ToolRefused(f"{rel} does not exist", "list_dir shows what is there")
    data = full.read_bytes()
    if expected is None:
        raise ToolRefused(
            f"{rel} exists; changing it needs expected_digest",
            "read_file gives the file's digest; pass it as expected_digest",
        )
    now = _digest(data)
    if now != expected:
        raise ToolRefused(
            f"{rel} changed since it was read (digest {now[:12]}, expected {expected[:12]})",
            "re-read the file; it changed since your last read",
        )
    return data


def _styled(new_text: str, old: bytes | None) -> bytes:
    """*new_text* in the old file's style: its BOM and its line endings."""
    text = new_text.replace("\r\n", "\n")
    if old is not None and old.count(b"\r\n") * 2 > old.count(b"\n"):
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    if old is not None and old.startswith(_BOM):
        data = _BOM + data
    return data


def _replace(full: Path, data: bytes) -> None:
    """Write *data* to *full* through a fresh temporary file in the same folder.

    B-212: the temporary name was predictable (``.NAME.ract-tmp``), so a hard
    link planted at it sent the write to a file outside the workspace.
    """
    from ract.atomic_write import write_atomic

    write_atomic(full, data)


def _result(
    action: str, rel: str, before: bytes | None, after: bytes | None
) -> ToolResult:
    """The result of a write that happened; the path is offered to the verifier (B-192)."""
    turn_context.note_changed(rel, after)
    facts = {
        "path": rel,
        "digest_before": _digest(before) if before is not None else None,
        "digest_after": _digest(after) if after is not None else None,
    }
    return ToolResult(text=f"{action} {rel}", facts=facts)


# ------------------------------------------------------------------ the tools


def write_file(root: Path, args: WriteFileArgs) -> ToolResult:
    if not args.content.strip():
        raise ToolRefused("an empty body is refused", "write the file's full content")
    full, rel = _target(root, args.path)
    if full.exists():
        if args.create:
            raise ToolRefused(
                f"{rel} exists; create refuses it", "pass expected_digest to replace it"
            )
        old = _existing(full, rel, args.expected_digest)
        _still_judged(root, rel, old)
        _text_of(old, rel)
        data = _styled(args.content, old)
        _replace(full, data)
        return _result("wrote", rel, old, data)
    if not args.create:
        raise ToolRefused(
            f"{rel} does not exist", "pass create=true to make a new file"
        )
    data = _styled(args.content, None)
    _replace(full, data)
    return _result("created", rel, None, data)


def edit_file(root: Path, args: EditFileArgs) -> ToolResult:
    full, rel = _target(root, args.path)
    old = _existing(full, rel, args.expected_digest)
    _still_judged(root, rel, old)
    text = _text_of(old, rel).replace("\r\n", "\n")
    needle = args.old.replace("\r\n", "\n")
    count = text.count(needle)
    if count == 0:
        raise ToolRefused(
            f"the text to replace is not in {rel}",
            "re-read the file and copy the text exactly",
        )
    if count > 1 and not args.replace_all:
        raise ToolRefused(
            f"the text to replace occurs {count} times in {rel}",
            "add surrounding lines so it occurs once, or set replace_all",
        )
    new_text = text.replace(needle, args.new.replace("\r\n", "\n"))
    if not new_text.strip():
        raise ToolRefused(
            f"the edit would leave {rel} empty", "use delete_file to remove a file"
        )
    data = _styled(new_text, old)
    _replace(full, data)
    return _result("edited", rel, old, data)


def delete_file(root: Path, args: DeleteFileArgs) -> ToolResult:
    full, rel = _target(root, args.path)
    old = _existing(full, rel, args.expected_digest)
    _still_judged(root, rel, old)
    full.unlink()
    return _result("deleted", rel, old, None)


def move_file(root: Path, args: MoveFileArgs) -> ToolResult:
    full, rel = _target(root, args.path)
    dest, dest_rel = _target(root, args.destination)
    if dest.exists():
        raise ToolRefused(
            f"{dest_rel} exists; move_file refuses it", "choose a new destination"
        )
    old = _existing(full, rel, args.expected_digest)
    _still_judged(root, rel, old)
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(full, dest)
    result = _result("moved", rel, old, old)
    turn_context.note_changed(rel, None)
    turn_context.note_changed(dest_rel, old)
    return ToolResult(
        text=f"moved {rel} to {dest_rel}",
        facts={**result.facts, "destination": dest_rel},
    )


# ------------------------------------------------------------------ apply_patch


class _FilePatch:
    def __init__(self, old_path: str | None, new_path: str | None) -> None:
        self.old_path = old_path
        self.new_path = new_path
        self.hunks: list[tuple[int, list[str]]] = []

    @property
    def path(self) -> str:
        return self.new_path or self.old_path or ""


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _header_path(line: str) -> str | None:
    value = line[4:].split("\t")[0].strip()
    if value == "/dev/null":
        return None
    if value.startswith(("a/", "b/")):
        value = value[2:]
    return value


def _parse_patch(patch: str) -> list[_FilePatch]:
    """The files of a unified diff, with their hunks; ToolRefused when it is not one."""
    lines = patch.replace("\r\n", "\n").split("\n")
    files: list[_FilePatch] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if (
            line.startswith("--- ")
            and i + 1 < len(lines)
            and lines[i + 1].startswith("+++ ")
        ):
            current = _FilePatch(_header_path(line), _header_path(lines[i + 1]))
            files.append(current)
            i += 2
            while i < len(lines) and lines[i].startswith("@@"):
                match = _HUNK.match(lines[i])
                if match is None:
                    raise ToolRefused(
                        f"bad hunk header: {lines[i][:80]}", "send a unified diff"
                    )
                old_count = int(match.group(2) or "1")
                new_count = int(match.group(4) or "1")
                body: list[str] = []
                i += 1
                seen_old = seen_new = 0
                while i < len(lines) and (seen_old < old_count or seen_new < new_count):
                    piece = lines[i]
                    if piece.startswith("\\"):
                        i += 1
                        continue
                    mark = piece[:1] or " "
                    if mark not in " +-":
                        break
                    if mark in " -":
                        seen_old += 1
                    if mark in " +":
                        seen_new += 1
                    body.append(mark + piece[1:])
                    i += 1
                if seen_old != old_count or seen_new != new_count:
                    raise ToolRefused(
                        f"a hunk in {current.path} does not match its line counts",
                        "send the diff as git diff writes it",
                    )
                current.hunks.append((int(match.group(1)), body))
            continue
        i += 1
    if not files:
        raise ToolRefused(
            "the patch names no file", "send a unified diff with --- and +++ headers"
        )
    return files


def _patched(text: str, file: _FilePatch, rel: str) -> str:
    """*text* with every hunk of *file* applied; ToolRefused when a hunk does not fit."""
    lines = text.split("\n") if text else []
    trailing = text.endswith("\n")
    if trailing:
        lines = lines[:-1]
    out: list[str] = []
    pos = 0
    for start, body in file.hunks:
        at = max(start - 1, 0) if start else 0
        old_part = [b[1:] for b in body if b[0] in " -"]
        if lines[at : at + len(old_part)] != old_part:
            raise ToolRefused(
                f"a hunk of {rel} does not match the file at line {start}",
                "re-read the file",
            )
        if at < pos:
            raise ToolRefused(
                f"the hunks of {rel} overlap", "send the diff as git diff writes it"
            )
        out += lines[pos:at]
        out += [b[1:] for b in body if b[0] in " +"]
        pos = at + len(old_part)
    out += lines[pos:]
    return "\n".join(out) + ("\n" if trailing or not text else "")


def apply_patch(root: Path, args: ApplyPatchArgs) -> ToolResult:
    """All or nothing: every file is computed first, then written."""
    files = _parse_patch(args.patch)
    planned: list[tuple[Path, str, bytes | None, bytes | None]] = []
    for file in files:
        full, rel = _target(root, file.path)
        if file.old_path is None:  # a new file
            if full.exists():
                raise ToolRefused(
                    f"{rel} exists; the patch creates it", "re-read the project"
                )
            created = _patched("", file, rel)
            planned.append((full, rel, None, _styled(created, None)))
            continue
        if not full.is_file():
            raise ToolRefused(f"{rel} does not exist", "list_dir shows what is there")
        current = full.read_bytes()
        _still_judged(root, rel, current)
        text = _text_of(current, rel).replace("\r\n", "\n")
        if file.new_path is None:  # a deleted file
            if _patched(text, file, rel).strip():
                raise ToolRefused(
                    f"the patch deletes {rel} but does not remove all its lines",
                    "re-read the file",
                )
            planned.append((full, rel, current, None))
            continue
        planned.append(
            (full, rel, current, _styled(_patched(text, file, rel), current))
        )
    done: list[tuple[Path, bytes | None]] = []
    try:
        for full, _rel, old, new in planned:
            if new is None:
                full.unlink()
            else:
                _replace(full, new)
            done.append((full, old))
    except OSError as exc:
        for full, old in reversed(done):  # put back what was written
            if old is None:
                full.unlink(missing_ok=True)
            else:
                _replace(full, old)
        raise ToolRefused(
            f"the patch could not be written ({exc}); nothing changed", "try again"
        ) from exc
    changed: list[dict[str, Any]] = [
        {
            "path": rel,
            "digest_before": _digest(old) if old is not None else None,
            "digest_after": _digest(new) if new is not None else None,
        }
        for _full, rel, old, new in planned
    ]
    for _full, rel, _old, new in planned:
        turn_context.note_changed(rel, new)
    return ToolResult(
        text="patched " + ", ".join(c["path"] for c in changed),
        facts={"files": changed},
    )


# ------------------------------------------------------------------ repo_map


def repo_map(root: Path, args: RepoMapArgs) -> ToolResult:
    """Every project file, and the top-level classes and functions of each Python file."""
    from ract.tools.read import _resolve, _walk

    start, rel = _resolve(root, args.path)
    base = Path(os.path.realpath(root))
    files = _walk(base, start if start.is_dir() else start.parent, args.include_ignored)
    lines: list[str] = []
    for name in files[:MAP_MAX_FILES]:
        entry = name
        if name.endswith(".py"):
            try:
                tree = ast.parse((base / name).read_text(encoding="utf-8"))
                names = [
                    node.name
                    for node in tree.body
                    if isinstance(
                        node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
                    )
                ]
                if names:
                    entry += ": " + ", ".join(names[:40])
            except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
                entry += ": (not parsed)"
        lines.append(entry)
    more = len(files) - MAP_MAX_FILES
    if more > 0:
        lines.append(f"... and {more} more files")
    return ToolResult(
        text="\n".join(lines) or "no files",
        facts={"files": min(len(files), MAP_MAX_FILES), "root": rel},
        truncated=more > 0,
    )


# V7-R09 labels: none. Every write goes through the one path jail (inside the
# project, never .git, .ract, secret-shaped files or the state folder), and
# repo_map reads through the read tools' resolver.
WRITE_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "write_file",
        CapabilityTier.TIER_1_WRITE,
        WriteFileArgs,
        True,
        WRITE_CAP_BYTES,
        write_file,
        labels=NONE,
    ),
    ToolSpec(
        "edit_file",
        CapabilityTier.TIER_1_WRITE,
        EditFileArgs,
        True,
        WRITE_CAP_BYTES,
        edit_file,
        labels=NONE,
    ),
    ToolSpec(
        "delete_file",
        CapabilityTier.TIER_1_WRITE,
        DeleteFileArgs,
        True,
        WRITE_CAP_BYTES,
        delete_file,
        labels=NONE,
    ),
    ToolSpec(
        "move_file",
        CapabilityTier.TIER_1_WRITE,
        MoveFileArgs,
        True,
        WRITE_CAP_BYTES,
        move_file,
        labels=NONE,
    ),
    ToolSpec(
        "apply_patch",
        CapabilityTier.TIER_1_WRITE,
        ApplyPatchArgs,
        True,
        WRITE_CAP_BYTES,
        apply_patch,
        labels=NONE,
    ),
    ToolSpec(
        "repo_map",
        CapabilityTier.TIER_0_READ,
        RepoMapArgs,
        False,
        MAP_CAP_BYTES,
        repo_map,
        labels=NONE,
    ),
)
