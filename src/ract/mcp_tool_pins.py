"""Approved MCP tool definitions: a changed tool is not offered until the operator looks.

LR:: Trusting a repository approves each MCP server entry byte for byte, but
not what the server says about its tools. A server could change a tool's
description or input schema after approval (a "rug pull") and the new words
reached the model on the next run with no question. Now a tool is offered
and callable only while its definition (name, description, input schema and
annotations, in canonical JSON) is one the operator approved at a terminal.
The first listing of a server's tools is shown in full; a later change, or a
new tool, is shown as a diff against the approved definition; every
character is escaped either way. With nobody to ask, the tools are refused
and one line says how to review them. Each decision is recorded in the
run's trace as ``mcp.tool_definitions.decided``.

The approved definitions live in the user state folder next to the trust
store, keyed by the trust record and the server entry, so a repository
cannot approve its own. A "run once" answer to the trust question keeps an
approval for this process only, and still starts from the stored ones. A
store RACT cannot read approves nothing, and it is set aside, never written
over.
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from ract.atomic_write import write_atomic
from ract.canonical import CanonicalJSONError, dumps_jcs
from ract import hidden_text

# What a person reads: every hidden character escaped, legitimate sequences kept.
visible_text = hidden_text.escape
screen_text = hidden_text.escape

STORE_NAME = "approved_mcp_tools.json"
MAX_STORE_BYTES = 16 * 1024 * 1024
# The most lines one review may show; past it the tools are refused, not cut.
MAX_REVIEW_LINES = 4000

# What a definition is made of; any other field a server sends is not pinned
# and is not offered to the model either (the registry passes these on).
DEFINITION_FIELDS = ("name", "description", "inputSchema", "annotations")
MAX_DEFINITION_BYTES = 32 * 1024
MAX_TOOLS_PER_SERVER = 256
MAX_NAME_CHARS = 128
# How many tools one trace event names; the count is always whole.
MAX_EVENT_TOOLS = 64

Ask = Callable[[str], "str | None"]


def definition(tool: Any) -> tuple[str, dict[str, Any] | None, str]:
    """``(name, definition, refusal)`` for one tool a server listed.

    The definition keeps only the pinned fields. A tool without a plain
    name, with a field of the wrong type, that cannot be written as
    canonical JSON, or that is over the size cap is refused with a reason.
    """
    if not isinstance(tool, dict):
        return "", None, "the tool is not a mapping"
    name = tool.get("name")
    if not isinstance(name, str) or not name or len(name) > MAX_NAME_CHARS:
        return "", None, "the tool has no name of at most 128 characters"
    if "/" in name:
        return name, None, "the tool name has a slash"
    if "description" in tool and not isinstance(tool["description"], str):
        return name, None, "its description is not text"
    for key in ("inputSchema", "annotations"):
        if key in tool and not isinstance(tool[key], dict):
            return name, None, f"its {key} is not a mapping"
    defn = {key: tool[key] for key in DEFINITION_FIELDS if key in tool}
    try:
        size = len(dumps_jcs(defn))
    except (CanonicalJSONError, RecursionError, ValueError, TypeError):
        return name, None, "its definition cannot be written in canonical form"
    if size > MAX_DEFINITION_BYTES:
        return name, None, f"its definition is over {MAX_DEFINITION_BYTES} bytes"
    why = _hidden_refusal(defn)
    if why is not None:
        return name, None, f"its definition is untrusted text: {why}"
    return name, defn, ""


def _hidden_refusal(value: Any, depth: int = 0) -> str | None:
    """Why a definition is refused for a direction or tag character, or None.

    Every string and every key is checked (``hidden_text.refusal``): such a
    character can make what the operator approves read differently from what
    the model reads, so the tool is refused, never put up for approval.
    """
    if depth > 64:
        return "it nests too deeply"
    if isinstance(value, str):
        return hidden_text.refusal(value)
    if isinstance(value, list):
        for item in value:
            why = _hidden_refusal(item, depth + 1)
            if why is not None:
                return why
    if isinstance(value, dict):
        for key, item in value.items():
            why = hidden_text.refusal(str(key)) or _hidden_refusal(item, depth + 1)
            if why is not None:
                return why
    return None


def definition_text(defn: dict[str, Any]) -> str:
    """The canonical JSON text of a definition: what is stored and compared."""
    return dumps_jcs(defn).decode("utf-8")


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def store_path() -> Path:
    from ract.core.keys import _default_state_dir  # noqa: PLC0415

    return _default_state_dir() / STORE_NAME


def _read_store() -> tuple[dict[str, Any], bool]:
    """The store and whether it was read; an unreadable store approves nothing.

    A link, a file over the cap, bytes that are not JSON or a top level that
    is not a mapping are not read, and one line says so.
    """
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted  # noqa: PLC0415

    path = store_path()
    try:
        raw = read_untrusted(path, max_bytes=MAX_STORE_BYTES)
        if raw is None:
            return {}, True
        data = json.loads(raw.decode("utf-8"))
    except (
        UntrustedFileRefused,
        UnicodeDecodeError,
        ValueError,
        RecursionError,
    ) as exc:
        print(
            f"[mcp] approved tool definitions not read ({screen_text(str(exc))}); "
            "every tool is treated as unapproved until approved again",
            file=sys.stderr,
            flush=True,
        )
        return {}, False
    if not isinstance(data, dict):
        return {}, False
    return data, True


def _write_store(store: dict[str, Any]) -> None:
    # Indented for a person to read and only ever read back with json.loads;
    # the digests it holds are taken over dumps_jcs bytes (definition_text).
    write_atomic(store_path(), json.dumps(store, indent=2).encode("utf-8"))


class StoreBusy(Exception):
    """Another process holds the approval store's lock."""


@contextlib.contextmanager
def _store_lock() -> Iterator[None]:
    """The approval store's lock, held for one read-modify-write."""
    from ract import file_lock  # noqa: PLC0415

    lock_path = store_path().with_name(STORE_NAME + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        file_lock.lock_exclusive(
            fd, contended=lambda _n: StoreBusy(), retries=100, backoff_s=0.05
        )
        try:
            yield
        finally:
            file_lock.unlock(fd, what=STORE_NAME)
    finally:
        os.close(fd)


def _set_aside() -> str:
    """Move an unreadable store out of the way, never over it; the new name, or empty."""
    import time  # noqa: PLC0415

    path = store_path()
    target = path.with_name(f"{STORE_NAME}.unreadable-{time.time_ns()}")
    try:
        os.replace(path, target)
    except OSError as exc:
        print(
            f"[mcp] the unreadable approval store could not be set aside "
            f"({screen_text(str(exc))}); nothing is written to it",
            file=sys.stderr,
            flush=True,
        )
        return ""
    print(
        f"[mcp] the approval store could not be read; it was set aside as "
        f"{screen_text(target.name)} and a new one started",
        file=sys.stderr,
        flush=True,
    )
    try:
        # Kept, so every later review names where the earlier approvals are.
        _marker_path().write_text(target.name + "\n", encoding="utf-8")
    except OSError as exc:
        print(
            f"[mcp] the set-aside note was not written ({screen_text(str(exc))})",
            file=sys.stderr,
            flush=True,
        )
    return target.name


def _marker_path() -> Path:
    return store_path().with_name(STORE_NAME + ".set-aside")


def set_aside_note() -> str:
    """One line naming the set-aside store that holds earlier approvals, or empty."""
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted  # noqa: PLC0415

    try:
        raw = read_untrusted(_marker_path(), max_bytes=4096)
    except UntrustedFileRefused:
        return ""
    lines = (raw or b"").decode("utf-8", "replace").strip().splitlines()
    if not lines:
        return ""
    name = lines[0].strip()
    if not name or Path(name).name != name or not (store_path().parent / name).exists():
        # The set-aside file is gone (or the note is not one file name):
        # nothing to point at, so the note is dropped with its marker.
        try:
            _marker_path().unlink()
        except OSError as exc:
            print(
                f"[mcp] the set-aside note was not removed ({screen_text(str(exc))})",
                file=sys.stderr,
                flush=True,
            )
        return ""
    return (
        f"note: earlier tool approvals are in {screen_text(name)} next to "
        f"{STORE_NAME}; it was set aside because it could not be read"
    )


def _update_store(change: Callable[[dict[str, Any]], None]) -> bool:
    """Apply *change* to the stored approvals under the lock; False when nothing was written.

    An unreadable store is set aside first, never overwritten in place, so
    other repositories' approvals are kept for the operator to recover.
    """
    try:
        with _store_lock():
            store, readable = _read_store()
            if not readable and store_path().exists():
                if not _set_aside():
                    return False
                store = {}
            change(store)
            _write_store(store)
            return True
    except (StoreBusy, OSError) as exc:
        print(
            f"[mcp] approved tool definitions not stored "
            f"({screen_text(str(exc)) or 'the store is busy'}); the approval "
            "holds for this process only",
            file=sys.stderr,
            flush=True,
        )
        return False


def _server_record(store: dict[str, Any], key: str, server: str) -> Any:
    repo = store.get(key)
    return repo.get(server) if isinstance(repo, dict) else None


def forget(key: str) -> None:
    """Drop every approved definition of one trust record (``ract trust --remove``)."""
    for memo_key in [k for k in _SESSION if k[0] == key]:
        _SESSION.pop(memo_key, None)
    store, readable = _read_store()
    if readable and key in store:
        _update_store(lambda s: s.pop(key, None))


# Approved definitions for a run-once approval: this process only.
_SESSION: dict[tuple[str, str, str], dict[str, str]] = {}
# Answers given in this process, by (record key, server, digest of what was shown).
_ANSWERS: dict[tuple[str, str, str], bool] = {}


def terminal_ask(question: str) -> str | None:
    """The person's answer, or None when nobody can be asked.

    Asked at a real terminal or at a session's terminal
    (``hook_system.person_can_answer``), through the reader every approval
    question uses. A closed console or Ctrl-C answers "", which approves
    nothing.
    """
    from ract import hook_system  # noqa: PLC0415

    if not hook_system.person_can_answer(sys.stderr):
        return None
    try:
        return str(hook_system.read_person_answer(question))
    except (EOFError, KeyboardInterrupt):
        return ""


def _pretty(text: str) -> list[str]:
    if not text:
        return []
    return json.dumps(
        json.loads(text), indent=2, sort_keys=True, ensure_ascii=False
    ).split("\n")


def diff_lines(old: str, new: str) -> list[str]:
    """The approved and the new definition as unified diff lines, escaped, never cut."""
    lines = difflib.unified_diff(
        _pretty(old),
        _pretty(new),
        fromfile="approved",
        tofile="now",
        lineterm="",
        n=2,
    )
    return [visible_text(line) for line in lines]


def _width() -> int:
    return max(shutil.get_terminal_size((80, 24)).columns - 1, 39)


def hard_wrap(line: str, width: int) -> list[str]:
    """*line* cut into pieces of at most *width* columns; spaces and every character kept."""
    from ract.cell_wrap import cell_len  # noqa: PLC0415

    out: list[str] = []
    piece = ""
    for ch in line:
        if piece and cell_len(piece + ch) > width:
            out.append(piece)
            piece = "  "
        piece += ch
    out.append(piece)
    return out


def _paragraph(text: str, width: int) -> list[str]:
    from ract.cell_wrap import wrap_cells  # noqa: PLC0415

    return wrap_cells(text, width) or [""]


def _emit(server: str, decision: str, by: str, tools: list[dict[str, str]]) -> None:
    """Record one decision in the run's trace (no trace: nothing is written)."""
    from ract.trace.sink import emit  # noqa: PLC0415

    emit(
        "mcp.tool_definitions.decided",
        {
            "server": server[:MAX_NAME_CHARS],
            "decision": decision,
            "by": by,
            "count": len(tools),
            "tools": tools[:MAX_EVENT_TOOLS],
        },
    )


class ToolPins:
    """The approved tool definitions of one trust record, checked on every listing."""

    def __init__(
        self,
        key: str,
        entries: dict[str, str],
        *,
        persist: bool | Callable[[], bool],
        ask: Ask | None = terminal_ask,
        review_hint: str = "ract mcp list",
    ) -> None:
        self.key = key
        self.entries = dict(entries)
        # True: the repository is trusted, approvals are stored. False: a run
        # once answer, approvals last this process. A callable is asked at
        # first use, so building a registry with no server costs nothing.
        self._persist = persist
        self.ask = ask
        self.review_hint = review_hint

    @property
    def persist(self) -> bool:
        if callable(self._persist):
            self._persist = bool(self._persist())
        return self._persist

    @classmethod
    def for_config(
        cls,
        root: Path | str,
        config_path: Path | str | None,
        config: dict[str, Any],
        *,
        ask: Ask | None = terminal_ask,
    ) -> "ToolPins":
        """The pins of the trust record a run with this config is under."""
        from ract import trust  # noqa: PLC0415

        hint = trust.trust_hint(root, config_path).replace(
            "ract trust", "ract mcp list", 1
        )
        return cls(
            trust.record_key(root, config_path),
            trust.mcp_entry_digests(config),
            persist=lambda: trust.has_trust_record(root, config_path=config_path),
            ask=ask,
            review_hint=hint,
        )

    # -- the record ---------------------------------------------------------

    def _stored(self, server: str) -> dict[str, str] | None:
        """The stored approvals of *server* for its current entry, or None."""
        entry = self.entries.get(server, "")
        store, readable = _read_store()
        record = _server_record(store, self.key, server) if readable else None
        if not isinstance(record, dict) or record.get("entry") != entry:
            return None
        tools = record.get("tools")
        if not isinstance(tools, dict):
            return {}
        return {str(k): v for k, v in tools.items() if isinstance(v, str)}

    def approved(self, server: str) -> tuple[dict[str, str], bool]:
        """The approved definitions of *server*, and whether any approval exists for it.

        The stored approval counts for a trusted repository and for a "run
        once" answer alike; an approval given in this process is added on
        top. A record made for another server entry (the entry changed and
        was trusted again) is no approval: its tools are shown in full again.
        """
        entry = self.entries.get(server, "")
        stored = self._stored(server)
        session = _SESSION.get((self.key, server, entry))
        merged = dict(stored or {})
        merged.update(session or {})
        return merged, stored is not None or session is not None

    def _record(self, server: str, new: dict[str, str]) -> None:
        """Keep newly approved definitions.

        For this process always. In the store only for a trusted repository,
        and only the stored approvals plus these: an approval given under a
        "run once" answer is never written to the store by a later one.
        """
        entry = self.entries.get(server, "")
        session = dict(_SESSION.get((self.key, server, entry)) or {})
        session.update(new)
        _SESSION[(self.key, server, entry)] = session
        if not self.persist:
            return

        def change(store: dict[str, Any]) -> None:
            repo = store.get(self.key)
            if not isinstance(repo, dict):
                repo = {}
            record = repo.get(server)
            tools: dict[str, str] = {}
            if isinstance(record, dict) and record.get("entry") == entry:
                old = record.get("tools")
                if isinstance(old, dict):
                    tools = {str(k): v for k, v in old.items() if isinstance(v, str)}
            tools.update(new)
            repo[server] = {"entry": entry, "tools": dict(sorted(tools.items()))}
            store[self.key] = repo

        _update_store(change)

    # -- the check ------------------------------------------------------------

    def check(self, server: str, tools: list[Any]) -> list[dict[str, Any]]:
        """The tools of *server* that may be offered and called, each as its definition."""
        shown = visible_text(server)
        listed: dict[str, tuple[dict[str, Any], str]] = {}
        for tool in tools[:MAX_TOOLS_PER_SERVER]:
            name, defn, refusal = definition(tool)
            if defn is None:
                print(
                    f"[mcp] server {shown}: a tool {visible_text(name)} is not "
                    f"offered: {refusal}",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            if name in listed:
                print(
                    f"[mcp] server {shown}: tool {visible_text(name)} is listed "
                    "twice; neither is offered",
                    file=sys.stderr,
                    flush=True,
                )
                listed[name] = ({}, "")
                continue
            listed[name] = (defn, definition_text(defn))
        if len(tools) > MAX_TOOLS_PER_SERVER:
            print(
                f"[mcp] server {shown} listed more than {MAX_TOOLS_PER_SERVER} "
                "tools; the rest are not offered",
                file=sys.stderr,
                flush=True,
            )
        listed = {n: v for n, v in listed.items() if v[1]}
        approved, known = self.approved(server)
        pending = {
            n: text for n, (_d, text) in listed.items() if approved.get(n) != text
        }
        if pending:
            new = self._review(server, approved, pending, first=not known)
            if new:
                self._record(server, new)
                approved = {**approved, **new}
        return [defn for n, (defn, text) in listed.items() if approved.get(n) == text]

    def _review(
        self,
        server: str,
        approved: dict[str, str],
        pending: dict[str, str],
        *,
        first: bool,
    ) -> dict[str, str]:
        """Ask about unapproved tools, a page at a time; the definitions approved.

        Each page holds as many tools as fit in ``MAX_REVIEW_LINES`` lines; a
        single definition longer than that is refused alone. Every page is
        approved or skipped on its own, and an approval covers exactly the
        definitions that page showed.
        """
        note = set_aside_note()
        if note:
            print(note, file=sys.stderr, flush=True)
        shown = visible_text(server)
        width = _width()
        pages: list[list[str]] = [[]]
        lines_in_page = 0
        too_long: list[str] = []
        blocks: dict[str, list[str]] = {}
        for name, text in sorted(pending.items()):
            block = self._tool_lines(name, approved, text, first=first, width=width)
            if len(block) > MAX_REVIEW_LINES:
                too_long.append(name)
                continue
            blocks[name] = block
            if pages[-1] and lines_in_page + len(block) > MAX_REVIEW_LINES:
                pages.append([])
                lines_in_page = 0
            pages[-1].append(name)
            lines_in_page += len(block)
        if too_long:
            names = ", ".join(visible_text(n) for n in too_long)
            print(
                f"note: MCP server {shown}: these definitions are too long to "
                f"review here (over {MAX_REVIEW_LINES} lines each), so they are "
                f"not offered or callable: {names}",
                file=sys.stderr,
                flush=True,
            )
            _emit(
                server,
                "refused",
                "too_long",
                self._event_tools(too_long, approved, pending, first),
            )
        new: dict[str, str] = {}
        pages = [page for page in pages if page]
        for number, page in enumerate(pages, start=1):
            if self._ask_page(
                server, page, blocks, approved, pending, first, number, len(pages)
            ):
                new.update({n: pending[n] for n in page})
        return new

    def _event_tools(
        self,
        names: list[str],
        approved: dict[str, str],
        pending: dict[str, str],
        first: bool,
    ) -> list[dict[str, str]]:
        def change(name: str) -> str:
            if first:
                return "first"
            return "changed" if name in approved else "new"

        return [
            {
                "name": n[:MAX_NAME_CHARS],
                "change": change(n),
                "digest": text_digest(pending[n]),
                "previous_digest": text_digest(approved[n]) if n in approved else "",
            }
            for n in names
        ]

    def _ask_page(
        self,
        server: str,
        page: list[str],
        blocks: dict[str, list[str]],
        approved: dict[str, str],
        pending: dict[str, str],
        first: bool,
        number: int,
        total: int,
    ) -> bool:
        """One page of the review: shown, then approved or skipped as a whole."""
        tools = self._event_tools(page, approved, pending, first)
        shown_digest = text_digest(json.dumps([(n, pending[n]) for n in page]))
        memo = (self.key, server, shown_digest)
        if memo in _ANSWERS:
            return _ANSWERS[memo]
        shown = visible_text(server)
        names = ", ".join(visible_text(n) for n in page)
        what = (
            "lists tools you have not approved yet"
            if first
            else "changed or added tools since they were approved"
        )
        answer = None
        from ract import turn_context  # noqa: PLC0415

        if self.ask is not None and _can_ask(self.ask) and turn_context.cancelled():
            # The turn was stopped: nobody is asked for it, and nothing is
            # kept, so the next turn asks.
            _emit(server, "refused", "cancelled", tools)
            return False
        if self.ask is not None and _can_ask(self.ask):
            from ract import approval_notice  # noqa: PLC0415

            approval_notice.requested("mcp_tools")
            width = _width()
            out = _paragraph(self._intro(server, first), width)
            if total > 1:
                out.append(f"page {number} of {total}")
            for name in page:
                out.extend(blocks[name])
            print("\n".join(out), file=sys.stderr, flush=True)
            answer = self.ask("[a]pprove these definitions, [s]kip (default s): ")
        if answer is None:
            from ract import approval_notice  # noqa: PLC0415

            # Nobody could review them: a denial the result lists.
            approval_notice.unanswered("mcp_tools", f"{server}: {', '.join(page)}")
            print(
                f"note: MCP server {shown} {what}, so they are not offered or "
                f"callable this run: {names}. To review them, run "
                f"`{self.review_hint}` at a terminal.",
                file=sys.stderr,
                flush=True,
            )
            _emit(server, "refused", "no_terminal", tools)
            _ANSWERS[memo] = False
            return False
        choice = answer.strip().lower()
        allowed = choice in {"a", "approve"}
        chosen = allowed or choice in {"s", "skip"}
        _emit(server, "approved" if allowed else "refused", "operator", tools)
        print(
            "approved; these definitions are offered from now on"
            if allowed
            else f"not approved; these tools stay unavailable: {names}"
            + ("" if chosen else " (a approves, s skips; this was neither)"),
            file=sys.stderr,
            flush=True,
        )
        # Only an explicit choice is kept for the rest of this process: an
        # empty answer, any other text, a closed console or Ctrl-C is a skip
        # for now, and the next listing asks again.
        if chosen:
            _ANSWERS[memo] = allowed
        return allowed

    @staticmethod
    def _intro(server: str, first: bool) -> str:
        intro = (
            f"MCP server {visible_text(server)} lists these tools. You have not "
            "approved them yet"
            if first
            else f"MCP server {visible_text(server)} changed what it says about "
            "its tools since you approved them"
        )
        return (
            f"{intro}. Until you approve, these tools are not offered to the "
            "model and cannot be called. The text below comes from the "
            "server, not from you."
        )

    @staticmethod
    def _tool_lines(
        name: str, approved: dict[str, str], text: str, *, first: bool, width: int
    ) -> list[str]:
        """One tool's part of the review: its full definition or a diff, escaped."""
        label = "first listing" if first else ("changed" if name in approved else "new")
        out = [f"tool {visible_text(name)} ({label}):"]
        for line in diff_lines(approved.get(name, ""), text):
            out.extend(hard_wrap(f"  {line}", width))
        return out


def _can_ask(ask: Ask) -> bool:
    """False for the terminal question when nobody can be asked."""
    if ask is not terminal_ask:
        return True
    from ract import hook_system  # noqa: PLC0415

    return hook_system.person_can_answer(sys.stderr)
