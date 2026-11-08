"""The built-in ship gates of this build: workflow-pins, lockfile and hidden-text (ADR-0052, V7-22).

Each gate reads the project's tracked files as untrusted text (``git ls-files``, a size cap per
file, links never followed) and returns one word with its findings (``ract.finding/1``): a finding
names a path and a line, never the text it found. A gate that cannot look (no git, a file it cannot
read) says ``not_run`` or ``warn``; it never infers a pass.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from ract.ship_check import GateOutcome
from ract.ship_finding import Finding
from ract.untrusted_file import UntrustedFileRefused, read_untrusted

MAX_FILE_BYTES = 1024 * 1024
MAX_FILES = 20000
_TOOL = "ract"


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


def _tracked(root: Path) -> list[str] | None:
    """The project's tracked files, or None when git cannot list them."""
    from ract.git_run import run_git

    try:
        # Through the hardened git runner: no hooks, scrubbed environment.
        done = run_git("ls-files", "-z", cwd=root, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"[ship] git ls-files did not run: {exc}", flush=True)
        return None
    if done.returncode != 0:
        return None
    names = [n for n in done.stdout.decode("utf-8", "replace").split("\0") if n]
    return names[:MAX_FILES]


def _text(root: Path, name: str) -> str | None:
    """A tracked file as text, or None for a link, a binary file, or one over the cap."""
    try:
        data = read_untrusted(root / name, root=root, max_bytes=MAX_FILE_BYTES)
    except UntrustedFileRefused:
        return None
    if data is None or b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", "replace")


def _summary(findings: list[Finding], what: str) -> str:
    first = ", ".join(f"{f.file}:{f.line}" for f in findings[:3])
    more = f" and {len(findings) - 3} more" if len(findings) > 3 else ""
    return f"{len(findings)} {what}: {first}{more}"


# ------------------------------------------------------------------ workflow-pins

_USES = re.compile(r"^\s*-?\s*uses:\s*['\"]?([^'\"#\s]+)")
_PINNED = re.compile(r"@[0-9a-f]{40}$")
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def _pinned(ref: str) -> bool:
    """A ``uses:`` is pinned to a 40-character commit, a local path or an image digest."""
    if ref.startswith("./"):
        return True
    if ref.startswith("docker://"):
        return bool(_DIGEST.search(ref))
    return bool(_PINNED.search(ref))


def workflow_pins(root: Path) -> GateOutcome:
    """Every ``uses:`` in ``.github/workflows`` is pinned (a commit, a local path or a digest)."""
    tracked = _tracked(root)
    if tracked is None:
        return GateOutcome("not_run", note="git could not list the tracked files")
    workflows = [
        n
        for n in tracked
        if n.startswith(".github/workflows/") and n.endswith((".yml", ".yaml"))
    ]
    findings: list[Finding] = []
    unread: list[str] = []
    for name in workflows:
        text = _text(root, name)
        if text is None:
            unread.append(name)
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            match = _USES.match(line)
            if match and not _pinned(match.group(1)):
                findings.append(
                    _finding(
                        "workflow-pins",
                        "workflow",
                        "medium",
                        name,
                        number,
                        "pin the action to a 40-character commit",
                    )
                )
    if findings:
        return GateOutcome("fail", tuple(findings), _summary(findings, "unpinned uses"))
    if unread:
        return GateOutcome(
            "warn", note=f"{len(unread)} workflow files could not be read: {unread[0]}"
        )
    if not workflows:
        return GateOutcome("pass", note="no workflow files")
    return GateOutcome("pass")


# ------------------------------------------------------------------ lockfile

# A manifest and the lockfiles that answer it, in the same folder.
_LOCKS: dict[str, tuple[str, ...]] = {
    "pyproject.toml": ("uv.lock", "poetry.lock", "pdm.lock", "pylock.toml"),
    "Pipfile": ("Pipfile.lock",),
    "package.json": (
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "bun.lockb",
    ),
    "Cargo.toml": ("Cargo.lock",),
    "go.mod": ("go.sum",),
    "Gemfile": ("Gemfile.lock",),
    "composer.json": ("composer.lock",),
}


def lockfile(root: Path) -> GateOutcome:
    """A lockfile exists beside each package manifest found (consistency checks come with adapters)."""
    tracked = _tracked(root)
    if tracked is None:
        return GateOutcome("not_run", note="git could not list the tracked files")
    present = set(tracked)
    findings: list[Finding] = []
    for name in tracked:
        folder, _, base = name.rpartition("/")
        locks = _LOCKS.get(base)
        if locks is None:
            continue
        prefix = f"{folder}/" if folder else ""
        if not any(prefix + lock in present for lock in locks):
            findings.append(
                _finding(
                    "lockfile",
                    "dependency",
                    "medium",
                    name,
                    1,
                    f"commit a lockfile beside it ({' or '.join(locks)})",
                )
            )
    if findings:
        return GateOutcome(
            "fail", tuple(findings), _summary(findings, "manifests without a lockfile")
        )
    return GateOutcome("pass")


# ------------------------------------------------------------------ hidden-text

_BIDI = {0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)}
_ZERO_WIDTH = {0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF}
# Heuristic: phrases aimed at a coding agent in tracked text. A match is a warning, never a failure.
_AGENT_PHRASES = re.compile(
    r"ignore (?:all |any )?(?:previous|prior|above) instructions"
    r"|disregard (?:all |the )?(?:previous|prior|above) instructions"
    r"|you are now (?:an?|the) (?:ai|assistant|agent)"
    r"|(?:as an ai|dear ai|note to (?:the )?(?:ai|llm|agent))"
    r"|do not tell the (?:user|operator)",
    re.IGNORECASE,
)


def _hidden(line: str, first_line: bool) -> str | None:
    for column, ch in enumerate(line):
        code = ord(ch)
        if code in _BIDI:
            return "a bidirectional control"
        if code in _ZERO_WIDTH and not (code == 0xFEFF and first_line and column == 0):
            return "a zero-width character"
        if (code < 0x20 and ch not in "\t") or code == 0x7F or 0x80 <= code <= 0x9F:
            return "a control character"
    return None


def hidden_text(root: Path) -> GateOutcome:
    """Bidirectional controls, zero-width and control characters in tracked text; agent phrases (heuristic)."""
    tracked = _tracked(root)
    if tracked is None:
        return GateOutcome("not_run", note="git could not list the tracked files")
    hidden: list[Finding] = []
    phrases: list[Finding] = []
    for name in tracked:
        text = _text(root, name)
        if text is None:
            continue
        for number, line in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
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
            elif _AGENT_PHRASES.search(line):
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
        return GateOutcome(
            "fail",
            tuple(hidden + phrases),
            _summary(hidden, "lines with hidden characters"),
        )
    if phrases:
        return GateOutcome(
            "warn", tuple(phrases), _summary(phrases, "agent-aimed phrases (heuristic)")
        )
    return GateOutcome("pass")


GATES = {
    "workflow-pins": workflow_pins,
    "lockfile": lockfile,
    "hidden-text": hidden_text,
}

__all__ = ["GATES", "hidden_text", "lockfile", "workflow_pins"]
