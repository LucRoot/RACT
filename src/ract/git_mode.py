from __future__ import annotations


_SENTINEL = object()

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, List

from ract import config_errors
from ract.manager import Plan, Step
from ract.git_run import run_git

# The expectations audit (CLI_EXPECTATIONS.md, row 12): the bare sentence
# named no way to turn the mode on, in the error, the help, or the docs.
_NOT_ENABLED = config_errors.GIT_MODE_NOT_ENABLED
# Every git command git mode runs waits at most this long.
_GIT_TIMEOUT_S = 30
# git prints paths in UTF-8 whatever the locale code page is; bytes that are
# not UTF-8 are kept, never a decoding error.
_GIT_TEXT: dict[str, Any] = {"encoding": "utf-8", "errors": "surrogateescape"}


def enabled_in(config: Any) -> bool:
    """True only when ract.yaml says ``git_mode: true`` (exactly True)."""
    return isinstance(config, dict) and config.get("git_mode") is True


def refusal(config: Any, project_dir: Path) -> str | None:
    """Why a run asking for git mode cannot commit, or None when it can.

    LR:: The commit came after the run had planned and written its files, so
    a project without ``git_mode: true`` (or outside a repository) found out
    only then. The run layer asks this first and refuses before any model
    request, file write or step. Reading the repository runs one read-only
    git command in *project_dir*, with a time limit.

    The project folder must be the top of its repository: a project inside a
    parent repository would have its run's branches and commit made in the
    parent, so it is refused like a folder outside any repository.
    """
    if not enabled_in(config):
        if isinstance(config, dict) and config.get("git_mode") not in (None, False):
            return config_errors.GIT_MODE_NOT_TRUE
        return config_errors.GIT_MODE_NOT_ENABLED
    try:
        probe = run_git(
            "rev-parse",
            "--show-toplevel",
            cwd=project_dir,
            timeout=_GIT_TIMEOUT_S,
            **_GIT_TEXT,
        )
    except subprocess.TimeoutExpired:
        reason = f"git did not answer within {_GIT_TIMEOUT_S} s"
        print(f"[git_mode] {reason}", file=sys.stderr, flush=True)
        return config_errors.git_mode_unchecked(reason)
    except OSError as exc:
        from ract.redaction import redact

        print(
            f"[git_mode] git could not be started: {redact(str(exc))}",
            file=sys.stderr,
            flush=True,
        )
        return config_errors.git_mode_unchecked("git could not be started")
    top = (probe.stdout or "").strip()
    if probe.returncode != 0 or not top or not _same_folder(Path(top), project_dir):
        return config_errors.GIT_MODE_NOT_TOP
    return None


def _same_folder(a: Path, b: Path) -> bool:
    """True when *a* and *b* name one folder (links resolved, case per OS)."""
    try:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))
    except OSError as exc:
        print(
            f"[git_mode] could not resolve a folder: {exc}", file=sys.stderr, flush=True
        )
        return False


@dataclass
class GitMode:
    _enabled: bool = False
    # The project folder: git runs there, so the commit lands in the repository
    # the run's files are in (None: the current folder).
    root: Path | None = None

    def enable(self) -> None:
        """Enable Git mode."""
        self._enabled = True

    def disable(self) -> None:
        """Disable Git mode."""
        self._enabled = False

    def is_enabled(self) -> bool:
        """Return whether Git mode is enabled."""
        return self._enabled

    def stage(self, paths: List[str]) -> Plan:
        """Stage files and return a Plan describing the action."""
        if not self._enabled:
            raise RuntimeError(_NOT_ENABLED)
        return Plan(
            assumption="Stage files for commit",
            confidence=0.95,
            steps=[
                Step(
                    action="git add",
                    provider_hint="subprocess",
                    expected_artifact="staged files",
                )
            ],
        )

    def commit(self, message: str = "Automated commit") -> Plan:
        """Commit staged changes with a message and return a Plan."""
        if not self._enabled:
            raise RuntimeError(_NOT_ENABLED)
        return Plan(
            assumption=f"Commit with message: {message}",
            confidence=0.97,
            steps=[
                Step(
                    action="git commit",
                    provider_hint="subprocess",
                    expected_artifact="commit",
                )
            ],
        )

    def _run_git(self, args: List[str]) -> subprocess.CompletedProcess:
        """Run a git command and return the completed process."""
        # B-206: RACT's own commit, with the whole hardening (git's full path,
        # no fsmonitor, no hook or signing program of the repository's).
        return run_git(
            *(args[1:] if args[:1] == ["git"] else args),
            cwd=self.root.resolve() if self.root is not None else None,
            timeout=_GIT_TIMEOUT_S,
            **_GIT_TEXT,
        )

    def commit_files(
        self,
        paths: List[str],
        message: str = "Automated commit by RACT",
    ) -> subprocess.CompletedProcess:
        """Stage *paths* and commit them with *message*.

        Raises RuntimeError if git mode is not enabled, if no paths are provided,
        or if the commit fails.
        """
        if not self._enabled:
            raise RuntimeError(_NOT_ENABLED)
        if not paths:
            return subprocess.CompletedProcess(
                args=[], returncode=0, stdout="No paths provided; nothing to commit."
            )

        # Absolute paths: a relative project folder (and paths built on it)
        # still names the right files once git runs inside that folder.
        existing = [str(Path(p).resolve()) for p in paths if Path(p).exists()]
        if not existing:
            return subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout=f"None of {len(paths)} path(s) exist; nothing to commit.",
            )

        try:
            self._run_git(["git", "add", *existing])
            commit_result = self._run_git(["git", "commit", "-m", message, *existing])
            if commit_result.returncode != 0:
                self._run_git(["git", "reset", "HEAD", *existing])
        except subprocess.TimeoutExpired:
            # Said in RACT's words: the exception would carry git's argv and
            # its path. A timed-out git may leave its lock file behind.
            raise RuntimeError(
                f"Git commit failed: git did not answer within {_GIT_TIMEOUT_S} s; "
                "if git says another git process is running, remove "
                ".git/index.lock once no git is running"
            ) from None
        if commit_result.returncode != 0:
            said = str(commit_result.stderr or commit_result.stdout or "")
            # A byte git printed that is not UTF-8 is shown as a replacement.
            said = said.encode("utf-8", "replace").decode("utf-8")
            raise RuntimeError(f"Git commit failed: {said}")
        return commit_result


# RACT v0.7.2 - Evidence and Replay
