"""One trace writer per real run (ADR-0051 D1, D2, D6; V7-11).

Every real run registers a :class:`RunTraceWriter` at its entry and clears it
at its close. The file is ``<state>/runs/<repository key>/<run id>/events.jsonl``
in the user state folder, never in the workspace. The writer redacts every
string of every payload before the event is hashed (D2), so no writer for a
run can be built without redaction. A write that fails, or one that would
pass :data:`TRACE_MAX_BYTES`, marks the trace failed and raises
:class:`TraceWriteError`; :func:`require_trace` then stops the run before its
next model request or tool call, and a run that closes with a failed trace
ends with :class:`TraceUnavailable` all the same (D6). Nothing here deletes a
trace.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ract.canonical import dumps_jcs
from ract.trace import sink
from ract.workspace_path import _is_link_or_junction as _is_link
from ract.trace.events import ChainBrokenError, Event, EventKind
from ract.trace.writer import (
    JsonlEventWriter,
    TraceDocumentRefused,
    TraceOpenRefused,
)

# The per-run cap on events.jsonl (ADR-0051 D1 as amended). A real run is
# expected to stay far below it; reaching it stops the run (D6).
TRACE_MAX_BYTES = 64 * 1024 * 1024
TRACE_FILE = "events.jsonl"


class TraceUnavailable(BaseException):
    """The run's trace cannot be written; the message names the folder or the cap.

    Raised by :func:`require_trace` before a model request or a tool call, by a
    body store that cannot be written, by a trace folder that cannot be made,
    and when a run closes with a failed trace. It derives from
    ``BaseException``, as ``KeyboardInterrupt`` does, so that no ``except
    Exception`` between the check and the run (a retry policy, an adapter
    fallback) can swallow it: the run stops with outcome error (D6), caught by
    name in ``run_ract`` and in ``ract run --loop``.
    """


class TraceWriteError(OSError):
    """A write to the run's trace failed (or would pass the cap); the failure is recorded.

    An ``OSError``, so the best-effort ``except Exception`` around an emit in cleanup
    code (reaping processes, rolling back a worktree) still runs to the end; the
    run then stops at its next model request or tool call, where
    :func:`require_trace` raises :class:`TraceUnavailable` (D6).
    """


def runs_root() -> Path:
    """The folder that holds every repository's run traces, in the user state folder."""
    from ract.core.keys import _default_state_dir  # noqa: PLC0415

    return _default_state_dir() / "runs"


def repository_folder(repo_root: Path | str) -> Path:
    """This repository's run traces: one folder per repository, whatever path reached it."""
    key = os.path.normcase(os.path.realpath(os.fspath(repo_root)))
    return runs_root() / hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def trace_path(repo_root: Path | str, run_id_hex: str) -> Path:
    """Where run *run_id_hex* of this repository keeps its trace."""
    if len(run_id_hex) != 32 or any(c not in "0123456789abcdef" for c in run_id_hex):
        raise ValueError(f"a run id is 32 lowercase hex characters, not {run_id_hex!r}")
    return repository_folder(repo_root) / run_id_hex / TRACE_FILE


def prompts_root() -> Path:
    """The body store's folder (ADR-0051 D4), in the user state folder."""
    from ract.core.keys import _default_state_dir  # noqa: PLC0415

    return _default_state_dir() / "prompts"


def _folder_summary(root: Path, depth: int) -> tuple[int, int]:
    """(runs, bytes) under *root*: a run is a folder *depth* levels down; links are not followed.

    A folder or file that cannot be read is skipped with a note, and the rest is
    counted (``ract doctor`` reports, it does not fail on this).
    """
    if not root.is_dir() or _is_link(root):
        return 0, 0
    level = [root]
    for _ in range(depth):
        level = [
            child
            for folder in level
            for child in _entries(folder)
            if _kind(child) == "dir"
        ]
    runs = 0
    size = 0
    for run in level:
        runs += 1
        # Not rglob: it would walk into a junction, which is_symlink does not see.
        stack = [run]
        while stack:
            for path in _entries(stack.pop()):
                kind = _kind(path)
                if kind == "dir":
                    stack.append(path)
                elif kind == "file":
                    try:
                        size += path.stat().st_size
                    except OSError as exc:
                        print(f"[trace] could not read {path}: {exc}", flush=True)
    return runs, size


def _kind(path: Path) -> str | None:
    """``dir`` or ``file`` for a plain entry; None for a link, a junction, or one that cannot be read."""
    try:
        if _is_link(path):
            return None
        if path.is_dir():
            return "dir"
        if path.is_file():
            return "file"
    except OSError as exc:
        print(f"[trace] could not read {path}: {exc}", flush=True)
    return None


def _entries(folder: Path) -> list[Path]:
    """The entries of *folder*, or none (with a note) when it cannot be read."""
    try:
        return list(folder.iterdir())
    except OSError as exc:
        print(f"[trace] could not read {folder}: {exc}", flush=True)
        return []


def storage_summary() -> dict[str, tuple[int, int]]:
    """How many runs the runs folder and the prompts folder hold, and their size in bytes."""
    return {
        "runs": _folder_summary(runs_root(), 2),
        "prompts": _folder_summary(prompts_root(), 1),
    }


def trace_id_for(run_id: str) -> str:
    """The 32-hex id a run's trace is filed under: the id itself when it is one, else its digest.

    ``ract run`` names a run ``run-<time>-<suffix>`` (its checkpoint id); its trace
    is filed under the first 32 hex characters of that name's SHA-256, so the id
    the operator sees finds the trace and a resume of the run appends to it.
    """
    if len(run_id) == 32 and all(c in "0123456789abcdef" for c in run_id):
        return run_id
    return hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:32]


class TraceRefused(ValueError):
    """A trace that was found but is not read: a link or junction, or over the size cap."""


def _readable(path: Path, *, folders: int) -> Path:
    """*path* when it is a plain file under the cap, with *folders* plain parent folders."""
    chain = [path, *list(path.parents)[:folders]]
    if any(_is_link(p) for p in chain):
        raise TraceRefused(
            f"{path} is reached through a link or junction; it is not read"
        )
    if not path.is_file():
        raise TraceRefused(f"{path} is not a file")
    if path.stat().st_size > TRACE_MAX_BYTES:
        raise TraceRefused(
            f"{path} is over the trace size cap ({TRACE_MAX_BYTES // (1024 * 1024)} MiB)"
        )
    return path


def _plain_name(run_id: str) -> bool:
    """A run id that names a folder and nothing else (no path, drive, or dot folder)."""
    return (
        bool(run_id)
        and len(run_id) <= 200
        and run_id not in (".", "..")
        and not any(c in run_id for c in "/\\:\0")
    )


def locate_trace(
    repo_root: Path | str,
    run_id: str,
    runs_root: Path | None = None,
    *,
    allow_path: bool = False,
) -> Path | None:
    """The one way ``ract verify --run`` and ``ract trace`` reach a run's trace (V7-11).

    With *allow_path*, *run_id* may be an events file or a run's folder. Else it is
    a run id: the trace in the user state folder comes first (where a real run
    keeps it, D1), then ``<runs_root>/<id>/events.jsonl``. ``None`` when there is
    none; :class:`TraceRefused` when one is there but is reached through a link or
    junction, or is over the size cap. Every path is checked the same way.
    """
    if allow_path:
        given = Path(run_id)
        if os.path.lexists(given) and not given.is_dir():
            return _readable(given, folders=1)
        if os.path.lexists(given / "events.jsonl"):
            return _readable(given / "events.jsonl", folders=1)
    if not _plain_name(run_id):
        return None
    try:
        in_state = trace_path(repo_root, trace_id_for(run_id))
    except ValueError:
        in_state = None
    if in_state is not None and os.path.lexists(in_state):
        return _readable(in_state, folders=2)
    if runs_root is not None:
        under = runs_root / run_id / "events.jsonl"
        if os.path.lexists(under):
            return _readable(under, folders=2)
    return None


def find_trace(repo_root: Path | str, run_id: str) -> Path | None:
    """The trace of run *run_id* of this repository in the state folder, or None.

    Read as untrusted input (ADR-0051 D1): the id must be 32 lowercase hex, the
    run folder and the file must not be links, and a file over the cap is not
    offered for reading.
    """
    try:
        return locate_trace(repo_root, run_id)
    except (TraceRefused, OSError):
        return None


class RunTraceWriter(JsonlEventWriter):
    """A run's writer: every payload redacted, the size capped, a failure remembered."""

    def __init__(self, path: Path | str, run_id: bytes) -> None:
        super().__init__(path, run_id)
        self.failure: str | None = None
        # ADR-0051 D4: the body store is off unless the run asks for it.
        self.keep_prompts = False
        # Set by run_trace: the project whose item key digests the messages.
        self.repo_root: Path | None = None
        try:
            self._size = self.path.stat().st_size
        except FileNotFoundError:
            self._size = 0

    def emit(
        self,
        kind: EventKind,
        payload: dict[str, Any],
        *,
        step_id: bytes | None = None,
        parent_id: bytes | None = None,
        timestamp_ns: int | None = None,
    ) -> Event:
        from ract.redaction import redact_values  # noqa: PLC0415

        if self.failure is not None:
            raise TraceWriteError(self.failure)
        try:
            return super().emit(
                kind,
                redact_values(payload),
                step_id=step_id,
                parent_id=parent_id,
                timestamp_ns=timestamp_ns,
            )
        except TraceWriteError:
            raise
        except Exception as exc:
            # A caller may swallow this; the next require_trace() still stops (D6).
            self.failure = (
                f"a {kind} event could not be recorded: {type(exc).__name__}: {exc}"
            )
            raise TraceWriteError(self.failure) from exc

    def _write_line(self, event: Event) -> None:
        line = len(dumps_jcs(event.to_canonical_dict())) + 1
        if self._size + line > TRACE_MAX_BYTES:
            self.failure = f"trace size cap reached ({TRACE_MAX_BYTES // (1024 * 1024)} MiB): {self.path}"
            raise TraceWriteError(self.failure)
        try:
            super()._write_line(event)
        except OSError as exc:
            self.failure = f"the trace cannot be written to {self.path.parent}: {exc}"
            raise TraceWriteError(self.failure) from exc
        self._size += line


def require_trace() -> None:
    """Stop here if the run's trace has failed (D6): before a model request or a tool call."""
    writer = sink.current_writer()
    failure = getattr(writer, "failure", None)
    if failure:
        raise TraceUnavailable(failure)


@contextmanager
def run_trace(
    repo_root: Path | str, run_id_hex: str, *, keep_prompts: bool = False
) -> Iterator[RunTraceWriter]:
    """Register this run's writer for the duration of the block, then clear it.

    The folder is created first; a folder that cannot be created refuses the
    run before anything runs (D6). A writer already registered (a nested run
    inside an outer one) is kept: the inner run writes to the outer run's trace.
    """
    path = trace_path(repo_root, run_id_hex)
    if sink.has_writer():
        # One writer per process: a run inside a run (each iteration of a --loop
        # run) writes into the outer run's trace and asks it to keep bodies.
        outer = sink.current_writer()
        if keep_prompts and hasattr(outer, "keep_prompts"):
            outer.keep_prompts = True
        yield outer
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if any(_is_link(p) for p in (path.parent.parent, path.parent, path)):
            raise OSError("the trace folder or file is a link or junction")
        writer = RunTraceWriter(path, bytes.fromhex(run_id_hex))
    except OSError as exc:
        raise TraceUnavailable(
            f"the trace folder {path.parent} cannot be created: {exc}. Nothing was run."
        ) from exc
    except (
        TraceOpenRefused,
        TraceDocumentRefused,
        ChainBrokenError,
        ValueError,
    ) as exc:
        # V7-11: a trace a writer cannot reopen (a torn tail, a refused
        # line, a file over the cap) is the same plain failure as any
        # other trace failure (D6): the run stops before anything runs,
        # with the refusal's own words. `ract trace repair --apply`
        # trims a torn tail so the run can resume.
        raise TraceUnavailable(
            f"the trace at {path} cannot be reopened: {exc}. Nothing was run."
        ) from exc
    writer.keep_prompts = keep_prompts
    # The project the run is for: the message items of its requests are
    # digested under this project's item key (ract.trace.item_key).
    writer.repo_root = Path(repo_root)
    sink.set_writer(writer)
    try:
        yield writer
        if writer.failure is not None:
            # A write failed after the last request or tool call (a swallowed
            # audit emit): the run still ends as an error, not a success (D6).
            raise TraceUnavailable(writer.failure)
    finally:
        if sink.current_writer() is writer:
            sink.clear_writer()
        writer.close()
