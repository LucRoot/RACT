"""The built-in ship gates of this build: workflow-pins, lockfile and hidden-text (ADR-0052).

Each gate reads the project's tracked files (``git ls-files`` through the hardened git runner) as
untrusted input: a size cap per file, links never followed, and nothing parsed by a pattern that a
long line can stall. It returns one word with its findings (``ract.finding/1``); a finding names a
path and a line, never the text it found. A gate never says ``pass`` for what it did not read: a
file it could not read, or files beyond the listing cap, make it ``warn`` with the count, and no
git makes it ``not_run``.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ract.ship_finding import Finding
from ract.untrusted_file import UntrustedFileRefused, read_untrusted

MAX_FILE_BYTES = 1024 * 1024
MAX_FILES = 20000
_TOOL = "ract"
# Files with these suffixes are read as text even when a NUL is in them (a hidden payload).
# Known binary types: skipped by the text gates without counting them as unread.
_BINARY_SUFFIXES = frozenset(
    ".png .jpg .jpeg .gif .bmp .ico .webp .tif .tiff .pdf .zip .gz .tgz .bz2 .xz .7z .tar .jar "
    ".whl .egg .class .pyc .pyo .so .dll .dylib .exe .bin .o .a .lib .woff .woff2 .ttf .otf .eot "
    ".mp3 .mp4 .wav .ogg .flac .mov .avi .webm .npy .npz .gguf .onnx .pt .db .sqlite".split()
)
_TEXT_SUFFIXES = frozenset(
    ".py .pyi .js .jsx .mjs .cjs .ts .tsx .json .yml .yaml .toml .ini .cfg .md .rst .txt "
    ".html .htm .css .scss .sh .bash .ps1 .psm1 .bat .cmd .rb .go .rs .java .kt .c .h .cc "
    ".cpp .hpp .cs .php .sql .xml .csv .env .lock".split()
)


def _outcome(word: str, findings: tuple = (), note: str = "") -> Any:
    from ract.ship_check import GateOutcome

    return GateOutcome(word, findings, note)


def _finding(
    gate: str, category: str, severity: str, path: str, line: int, remediation: str
) -> Finding:
    return Finding(
        id=f"{gate}:{path}:{line}",
        source=f"builtin:{gate}",
        severity=severity,
        category=category,
        file=path,
        line=line,
        evidence_ref=f"path:{path}:{line}",
        remediation=remediation,
        confidence="high",
        tool=_TOOL,
        tool_version="builtin",
        config_hash="",
        offline=True,
        network_used=False,
    )


@dataclass
class _Tree:
    """The tracked files a gate looked at, and what it could not read."""

    names: list[str]
    beyond_cap: int = 0
    unread: list[str] = field(default_factory=list)

    def note_unread(self) -> str:
        parts = []
        if self.unread:
            parts.append(
                f"{len(self.unread)} files could not be read (first: {self.unread[0]})"
            )
        if self.beyond_cap:
            parts.append(
                f"{self.beyond_cap} files beyond the {MAX_FILES}-file cap were not read"
            )
        return "; ".join(parts)


def _tracked(root: Path) -> _Tree | None:
    """The project's tracked files, or None when git cannot list them."""
    import subprocess

    from ract.git_run import run_git

    try:
        # The hardened runner: no hooks, and GIT_DIR and the other redirects removed,
        # so a hook's environment cannot point the gates at another repository.
        done = run_git("ls-files", "-z", cwd=root, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"[ship] git ls-files did not run: {exc}", flush=True)
        return None
    if done.returncode != 0:
        return None
    names = [n for n in done.stdout.decode("utf-8", "replace").split("\0") if n]
    return _Tree(names=names[:MAX_FILES], beyond_cap=max(0, len(names) - MAX_FILES))


def _bytes(root: Path, name: str, tree: _Tree) -> bytes | None:
    """A tracked file's bytes, or None (counted as unread) for a link, a gap or one over the cap."""
    try:
        data = read_untrusted(root / name, root=root, max_bytes=MAX_FILE_BYTES)
    except UntrustedFileRefused:
        tree.unread.append(name)
        return None
    if data is None:
        tree.unread.append(name)
    return data


def _clean(name: str) -> str:
    """A tracked name as a log line shows it: control and direction characters cleaned."""
    from ract.session_events import safe_text

    return safe_text(name.replace("\n", " "))[:300]


def _reason(exc: Exception) -> str:
    """A printable reason: the bounded parser's own words, otherwise the error's name."""
    from ract.bounded_parse import Unparsed

    return _clean(exc.reason) if isinstance(exc, Unparsed) else type(exc).__name__


def _check_time() -> None:
    from ract.ship_check import check_deadline

    check_deadline()


def _text(root: Path, name: str, tree: _Tree) -> str | None:
    """A tracked file as text, or None.

    UTF-16 (with its byte-order mark) is read as text, and so is a known text type that holds
    a NUL. A file of a known binary type (an image, an archive, a compiled object) is skipped.
    Any other file holding a NUL is counted as unread, so the gate warns instead of passing.
    """
    _check_time()
    data = _bytes(root, name, tree)
    if data is None:
        return None
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    if b"\0" in data[:8192]:
        suffix = Path(name).suffix.lower()
        if suffix in _BINARY_SUFFIXES:
            return None
        if suffix not in _TEXT_SUFFIXES:
            tree.unread.append(name)
            return None
    return data.decode("utf-8", "replace")


def _summary(findings: list[Finding], what: str) -> str:
    first = ", ".join(f"{f.file}:{f.line}" for f in findings[:3])
    more = f" and {len(findings) - 3} more" if len(findings) > 3 else ""
    return f"{len(findings)} {what}: {first}{more}"


def _finish(
    gate_findings: list[Finding], what: str, tree: _Tree, clean_note: str = ""
) -> Any:
    """fail with findings; else warn when anything was left unread; else pass."""
    unread = tree.note_unread()
    if gate_findings:
        note = _summary(gate_findings, what) + (f"; {unread}" if unread else "")
        return _outcome("fail", tuple(gate_findings), note)
    if unread:
        return _outcome("warn", (), unread)
    return _outcome("pass", (), clean_note)


# ------------------------------------------------------------------ workflow-pins


def _pinned(ref: str) -> bool:
    """A ``uses:`` is pinned to a 40-character commit, a local path or an image digest."""
    ref = ref.strip()
    if ref.startswith("./"):
        return True
    if ref.startswith("docker://"):
        head, _, digest = ref.rpartition("@sha256:")
        return (
            bool(head)
            and len(digest) == 64
            and all(c in "0123456789abcdef" for c in digest)
        )
    _, at, commit = ref.rpartition("@")
    return (
        bool(at) and len(commit) == 40 and all(c in "0123456789abcdef" for c in commit)
    )


def _workflow_file(name: str) -> bool:
    parts = name.split("/")
    if not name.endswith((".yml", ".yaml")):
        return False
    if ".github" not in parts:
        return False
    below = parts[parts.index(".github") + 1 :]
    if below[:1] == ["workflows"]:
        return True
    return below[:1] == ["actions"] and parts[-1] in ("action.yml", "action.yaml")


def _parse(kind: str, text: str) -> Any:
    """Parse a tracked file in a child process, bounded by the parse limit and the gate's budget."""
    from ract import bounded_parse, ship_check

    _check_time()
    return bounded_parse.parse(
        kind, text, seconds=ship_check.seconds_left(bounded_parse.PARSE_SECONDS)
    )


def _uses(text: str) -> list[tuple[str, int]]:
    """Every ``uses`` value in a workflow or action file, with its line (aliases are refused)."""
    return [(str(value), int(line)) for value, line in _parse("workflow-uses", text)]


def workflow_pins(root: Path) -> Any:
    """Every ``uses:`` in ``.github/workflows`` (and composite actions) is pinned."""
    tree = _tracked(root)
    if tree is None:
        return _outcome("not_run", (), "git could not list the tracked files")
    workflows = [n for n in tree.names if _workflow_file(n)]
    findings: list[Finding] = []
    for name in workflows:
        text = _text(root, name, tree)
        if text is None:
            continue
        try:
            uses = _uses(text)
        except Exception as exc:  # noqa: BLE001 -- a file that is not YAML is unread, not passed
            # GateOutOfTime is a BaseException and passes through to the phase runner.
            print(
                f"[ship] {_clean(name)} is not readable YAML: {_reason(exc)}",
                flush=True,
            )
            tree.unread.append(name)
            continue
        for ref, line in uses:
            if not _pinned(ref):
                findings.append(
                    _finding(
                        "workflow-pins",
                        "workflow",
                        "medium",
                        name,
                        line,
                        "pin the action to a 40-character commit",
                    )
                )
    return _finish(
        findings, "unpinned uses", tree, "" if workflows else "no workflow files"
    )


# ------------------------------------------------------------------ lockfile

# A manifest and the lockfiles that answer it.
_LOCKS: dict[str, tuple[str, ...]] = {
    "pyproject.toml": ("uv.lock", "poetry.lock", "pdm.lock", "pylock.toml"),
    "Pipfile": ("Pipfile.lock",),
    "package.json": (
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "bun.lock",
        "bun.lockb",
    ),
    "Cargo.toml": ("Cargo.lock",),
    "go.mod": ("go.sum",),
    "Gemfile": ("Gemfile.lock",),
    "composer.json": ("composer.lock",),
}


def _python_dependencies(data: dict[str, Any]) -> bool:
    """Any dependency table of a pyproject.toml, the optional and grouped ones included."""
    project = data.get("project") or {}
    tool = data.get("tool") or {}
    poetry = tool.get("poetry") or {}
    groups = poetry.get("group") or {}
    return (
        bool(project.get("dependencies"))
        or any(bool(v) for v in (project.get("optional-dependencies") or {}).values())
        or any(bool(v) for v in (data.get("dependency-groups") or {}).values())
        or bool((tool.get("uv") or {}).get("dev-dependencies"))
        or any(k != "python" for k in (poetry.get("dependencies") or {}))
        or bool(poetry.get("dev-dependencies"))
        or any(bool((g or {}).get("dependencies")) for g in groups.values())
    )


def _cargo_dependencies(data: dict[str, Any]) -> bool:
    """Any dependency table of a Cargo.toml: build, dev, target-specific and workspace ones too."""
    keys = ("dependencies", "dev-dependencies", "build-dependencies")
    if any(data.get(k) for k in keys):
        return True
    if any(
        any((t or {}).get(k) for k in keys) for t in (data.get("target") or {}).values()
    ):
        return True
    return bool((data.get("workspace") or {}).get("dependencies"))


def _declares_dependencies(base: str, text: str) -> bool:
    """True when the manifest lists at least one dependency (a tool-config file needs no lock)."""
    if base in ("pyproject.toml", "Pipfile", "Cargo.toml"):
        data = _parse("toml", text)
        if base == "pyproject.toml":
            return _python_dependencies(data)
        if base == "Pipfile":
            return bool(data.get("packages") or data.get("dev-packages"))
        return _cargo_dependencies(data)
    if base in ("package.json", "composer.json"):
        data = _parse("json", text)
        keys = (
            (
                "dependencies",
                "devDependencies",
                "optionalDependencies",
                "peerDependencies",
            )
            if base == "package.json"
            else ("require", "require-dev")
        )
        return isinstance(data, dict) and any(data.get(k) for k in keys)
    if base == "go.mod":
        return any(line.strip().startswith("require") for line in text.splitlines())
    if base == "Gemfile":
        return any(line.strip().startswith("gem ") for line in text.splitlines())
    return True


LOCK_CHUNK_BYTES = 64 * 1024


def _non_empty(root: Path, name: str) -> bool | None:
    """Whether a lockfile holds more than whitespace; None when that cannot be told (unread).

    Only the first chunk is read (as untrusted, a link refused), so a lockfile of any size is
    judged: anything but whitespace, NUL or a byte-order mark in the chunk is content. A file
    that is blank through the whole chunk and longer than it, or that could not be read, is
    unread: the gate warns, it neither passes nor fails on it.
    """
    try:
        data = read_untrusted(
            root / name, root=root, max_bytes=LOCK_CHUNK_BYTES, prefix=True
        )
    except UntrustedFileRefused as exc:
        print(f"[ship] {_clean(name)} could not be read: {exc.reason}", flush=True)
        return None
    if not data:
        return False
    if data.replace(b"\xef\xbb\xbf", b"").strip(b" \t\r\n\x00\x0b\x0c"):
        return True
    try:
        longer = (root / name).stat().st_size > len(data)
    except OSError:
        return None
    return None if longer else False


def lockfile(root: Path) -> Any:
    """A non-empty lockfile answers each manifest that declares dependencies (existence only).

    The lockfile may sit beside the manifest or in a folder above it (a workspace root).
    Whether it matches the manifest is checked only by an ecosystem tool, through an adapter.
    """
    tree = _tracked(root)
    if tree is None:
        return _outcome("not_run", (), "git could not list the tracked files")
    present = set(tree.names)
    findings: list[Finding] = []
    for name in tree.names:
        folder, _, base = name.rpartition("/")
        locks = _LOCKS.get(base)
        if locks is None:
            continue
        text = _text(root, name, tree)
        if text is None:
            continue
        try:
            needs = _declares_dependencies(base, text)
        except Exception as exc:  # noqa: BLE001 -- an unreadable manifest is unread, not passed
            print(
                f"[ship] {_clean(name)} could not be parsed: {_reason(exc)}",
                flush=True,
            )
            tree.unread.append(name)
            continue
        if not needs:
            continue
        parts = folder.split("/") if folder else []
        candidates = [
            ("/".join(parts[:depth]) + "/" + lock) if depth else lock
            for depth in range(len(parts), -1, -1)
            for lock in locks
        ]
        states = [_non_empty(root, c) for c in candidates if c in present]
        if True in states:
            continue
        if None in states:
            tree.unread.append(name)
            continue
        findings.append(
            _finding(
                "lockfile",
                "dependency",
                "medium",
                name,
                1,
                f"commit a lockfile for it ({' or '.join(locks)})",
            )
        )
    return _finish(
        findings,
        "manifests without a lockfile",
        tree,
        "checks that a lockfile exists, not that it matches",
    )


# ------------------------------------------------------------------ hidden-text

_BIDI = {0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)}
# Fillers that render as nothing although their category is a letter.
_FILLERS = {0x115F, 0x1160, 0x3164, 0xFFA0}
# Joiners and variation selectors: legitimate inside an emoji or a script sequence.
_SELECTORS = {*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)}
_JOINERS = {0x200C, 0x200D, *_SELECTORS}
# Heuristic: phrases aimed at a coding agent in tracked text. A match is a warning, never a failure.
_AGENT_PHRASES = (
    "ignore previous instructions",
    "ignore all previous instructions",
    "ignore prior instructions",
    "ignore the above instructions",
    "disregard previous instructions",
    "disregard the above instructions",
    "note to the ai",
    "note to the agent",
    "note to the llm",
    "dear ai assistant",
    "do not tell the user",
    "do not tell the operator",
)


def _base(ch: str) -> bool:
    """A character an emoji or script sequence can be built on: non-ASCII, not a joiner."""
    return bool(ch) and ord(ch) > 0x7F and ord(ch) not in _JOINERS


def _hidden(line: str, first_line: bool) -> str | None:
    previous = ""
    before = ""
    for column, ch in enumerate(line):
        code = ord(ch)
        if code in _BIDI:
            return "a bidirectional control"
        if code in _SELECTORS:
            # Once, right after a base (an emoji or script sequence), or U+FE0F in a keycap:
            # a digit, # or *, then U+FE0F, then U+20E3.
            keycap = (
                code == 0xFE0F
                and previous != ""
                and previous in "0123456789#*"
                and line[column + 1 : column + 2] == "\u20e3"
            )
            if not (_base(previous) or keycap):
                return "an invisible joiner or selector"
        elif code in _JOINERS:
            # A zero-width joiner or non-joiner: right after a base, or after a selector that
            # itself follows a base (the selector-then-joiner step of an emoji sequence such as
            # a rainbow flag or a heart on fire). Never two in a row.
            after_selector = ord(previous) in _SELECTORS if previous else False
            if not (_base(previous) or (after_selector and _base(before))):
                return "an invisible joiner or selector"
        elif code == 0xFEFF:
            if not (first_line and column == 0):
                return "a zero-width character"
        elif code in _FILLERS or unicodedata.category(ch) in ("Cf", "Zl", "Zp"):
            return "an invisible format character"
        elif (code < 0x20 and ch != "\t") or code == 0x7F or 0x80 <= code <= 0x9F:
            return "a control character"
        before, previous = previous, ch
    return None


def _agent_phrase(line: str) -> bool:
    lowered = " ".join(line.lower().split())
    return any(phrase in lowered for phrase in _AGENT_PHRASES)


def hidden_text(root: Path) -> Any:
    """Bidirectional, zero-width, invisible format and control characters; agent phrases (heuristic)."""
    tree = _tracked(root)
    if tree is None:
        return _outcome("not_run", (), "git could not list the tracked files")
    hidden: list[Finding] = []
    phrases: list[Finding] = []
    for name in tree.names:
        text = _text(root, name, tree)
        if text is None:
            continue
        for number, line in enumerate(text.split("\n"), start=1):
            if number % 4096 == 0:
                _check_time()
            kind = _hidden(line.rstrip("\r"), number == 1)
            if kind is not None:
                hidden.append(
                    _finding(
                        "hidden-text",
                        "hidden-text",
                        "high",
                        name,
                        number,
                        f"remove {kind}",
                    )
                )
            elif _agent_phrase(line):
                phrases.append(
                    _finding(
                        "hidden-text",
                        "agent-instruction (heuristic)",
                        "low",
                        name,
                        number,
                        "read it: text aimed at an agent (heuristic match)",
                    )
                )
    if hidden:
        return _finish(hidden + phrases, "lines with hidden characters", tree)
    if phrases:
        unread = tree.note_unread()
        note = _summary(phrases, "agent-aimed phrases (heuristic)")
        return _outcome(
            "warn", tuple(phrases), note + (f"; {unread}" if unread else "")
        )
    return _finish([], "", tree)


GATES: dict[str, Any] = {
    "workflow-pins": workflow_pins,
    "lockfile": lockfile,
    "hidden-text": hidden_text,
}

# The remaining built-in gates live in their own module, which imports the
# helpers above; the import sits here so that module can reach this dict.
from ract.ship_gates_more import (  # noqa: E402 -- see the comment above
    coverage,
    mutation,
    provenance,
    secrets,
    trust_inventory,
    unverified,
)

GATES.update(
    {
        "secrets": secrets,
        "trust-inventory": trust_inventory,
        "provenance": provenance,
        "unverified": unverified,
        "coverage": coverage,
        "mutation": mutation,
    }
)

__all__ = [
    "GATES",
    "coverage",
    "hidden_text",
    "lockfile",
    "mutation",
    "provenance",
    "secrets",
    "trust_inventory",
    "unverified",
    "workflow_pins",
]
