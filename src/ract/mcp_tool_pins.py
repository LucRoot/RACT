"""Approved MCP tool definitions: a changed tool is not offered until the operator looks.

LR:: Trusting a repository approves each MCP server entry byte for byte, but
not what the server says about its tools. A server could change a tool's
description or input schema after approval (a "rug pull") and the new words
reached the model on the next run with no question. Now the first listing
of a trusted server's tools after approval records each tool's definition
(name, description, input schema and annotations, in canonical JSON) with
that server's approval. On a later listing, a tool whose definition changed,
or a tool that is new, is neither offered to the model nor callable until
the operator approves it at a terminal; the question shows the approved and
the new definition as a diff, every character escaped. With nobody to ask,
the tool is refused and one line says how to review it. Each decision is
recorded in the run's trace as ``mcp.tool_definitions.decided``.

The approved definitions live in the user state folder next to the trust
store, keyed by the trust record, so a repository cannot approve its own.
A store RACT cannot read approves nothing: every tool is then shown as new.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ract.atomic_write import write_atomic
from ract.canonical import CanonicalJSONError, dumps_jcs
from ract.session_events import visible_text

STORE_NAME = "approved_mcp_tools.json"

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
    return name, defn, ""


def definition_text(defn: dict[str, Any]) -> str:
    """The canonical JSON text of a definition: what is stored and compared."""
    return dumps_jcs(defn).decode("utf-8")


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def store_path() -> Path:
    from ract.core.keys import _default_state_dir  # noqa: PLC0415

    return _default_state_dir() / STORE_NAME


def _read_store() -> tuple[dict[str, Any], bool]:
    """The store and whether it was read; an unreadable store approves nothing."""
    path = store_path()
    if not path.exists():
        return {}, True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        print(
            f"[mcp] approved tool definitions not read ({visible_text(str(exc))}); "
            "every tool is treated as new until approved again",
            file=sys.stderr,
            flush=True,
        )
        return {}, False
    if not isinstance(data, dict):
        return {}, False
    return data, True


def _write_store(store: dict[str, Any]) -> None:
    write_atomic(
        store_path(),
        json.dumps(store, indent=2, sort_keys=True).encode("utf-8"),
    )


def _server_record(store: dict[str, Any], key: str, server: str) -> Any:
    repo = store.get(key)
    return repo.get(server) if isinstance(repo, dict) else None


def forget(key: str) -> None:
    """Drop every approved definition of one trust record (``ract trust --remove``)."""
    for memo_key in [k for k in _SESSION if k[0] == key]:
        _SESSION.pop(memo_key, None)
    store, readable = _read_store()
    if readable and key in store:
        store.pop(key, None)
        _write_store(store)


# Approved definitions for a run-once approval: this process only.
_SESSION: dict[tuple[str, str, str], dict[str, str]] = {}
# Answers given in this process, by (record key, server, digest of what was shown).
_ANSWERS: dict[tuple[str, str, str], bool] = {}


def terminal_ask(question: str) -> str | None:
    """The operator's answer at a real terminal, or None when nobody can be asked."""
    from ract import turn_context  # noqa: PLC0415

    if turn_context.has_reporter() or not (sys.stdin.isatty() and sys.stderr.isatty()):
        return None
    from ract.console_interrupt import read_line  # noqa: PLC0415

    try:
        return str(read_line(question))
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


def _wrapped(line: str, width: int) -> list[str]:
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

    def approved(self, server: str) -> dict[str, str] | None:
        """The approved definitions of *server*, or None before its first listing.

        A record made for another server entry (the entry changed and was
        trusted again) is no record: the next listing is the first.
        """
        entry = self.entries.get(server, "")
        if not self.persist:
            return _SESSION.get((self.key, server, entry))
        store, readable = _read_store()
        if not readable:
            return {}
        record = _server_record(store, self.key, server)
        if not isinstance(record, dict) or record.get("entry") != entry:
            return None
        tools = record.get("tools")
        if not isinstance(tools, dict):
            return {}
        return {str(k): str(v) for k, v in tools.items() if isinstance(v, str)}

    def _record(self, server: str, tools: dict[str, str]) -> None:
        entry = self.entries.get(server, "")
        if not self.persist:
            _SESSION[(self.key, server, entry)] = dict(tools)
            return
        store, _readable = _read_store()
        repo = store.get(self.key)
        if not isinstance(repo, dict):
            repo = {}
        repo[server] = {"entry": entry, "tools": dict(sorted(tools.items()))}
        store[self.key] = repo
        _write_store(store)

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
        approved = self.approved(server)
        if approved is None:
            self._record(server, {n: text for n, (_d, text) in listed.items()})
            _emit(
                server,
                "recorded",
                "first_listing",
                [
                    {
                        "name": n[:MAX_NAME_CHARS],
                        "change": "first",
                        "digest": text_digest(text),
                        "previous_digest": "",
                    }
                    for n, (_d, text) in sorted(listed.items())
                ],
            )
            return [defn for defn, _text in listed.values()]
        pending = {
            n: text for n, (_d, text) in listed.items() if approved.get(n) != text
        }
        if pending and self._review(server, approved, pending):
            merged = dict(approved)
            merged.update(pending)
            self._record(server, merged)
            approved = merged
        return [defn for n, (defn, text) in listed.items() if approved.get(n) == text]

    def _review(
        self, server: str, approved: dict[str, str], pending: dict[str, str]
    ) -> bool:
        """Ask the operator about changed and new tools; True approves exactly what was shown."""
        tools = [
            {
                "name": n[:MAX_NAME_CHARS],
                "change": "changed" if n in approved else "new",
                "digest": text_digest(text),
                "previous_digest": text_digest(approved[n]) if n in approved else "",
            }
            for n, text in sorted(pending.items())
        ]
        shown_digest = text_digest(json.dumps(sorted(pending.items())))
        memo = (self.key, server, shown_digest)
        if memo in _ANSWERS:
            return _ANSWERS[memo]
        shown = visible_text(server)
        names = ", ".join(visible_text(n) for n in sorted(pending))
        answer = None if self.ask is None else self._question(server, approved, pending)
        if answer is None:
            print(
                f"note: MCP server {shown} changed or added tools since they were "
                f"approved, so they are not offered or callable this run: {names}. "
                f"To review them, run `{self.review_hint}` at a terminal.",
                file=sys.stderr,
                flush=True,
            )
            _emit(server, "refused", "no_terminal", tools)
            _ANSWERS[memo] = False
            return False
        allowed = answer.strip().lower() in {"a", "approve"}
        _emit(server, "approved" if allowed else "refused", "operator", tools)
        print(
            "approved; these definitions are offered from now on"
            if allowed
            else f"not approved; these tools stay unavailable: {names}",
            file=sys.stderr,
            flush=True,
        )
        _ANSWERS[memo] = allowed
        return allowed

    def _question(
        self, server: str, approved: dict[str, str], pending: dict[str, str]
    ) -> str | None:
        assert self.ask is not None
        width = _width()
        out: list[str] = []
        out.extend(
            _paragraph(
                f"MCP server {visible_text(server)} changed what it says about "
                "its tools since you approved them. Until you approve, these "
                "tools are not offered to the model and cannot be called. The "
                "text below comes from the server, not from you.",
                width,
            )
        )
        for name, text in sorted(pending.items()):
            change = "changed" if name in approved else "new"
            out.append(f"tool {visible_text(name)} ({change}):")
            for line in diff_lines(approved.get(name, ""), text):
                out.extend(_wrapped(f"  {line}", width))
        print("\n".join(out), file=sys.stderr, flush=True)
        return self.ask("[a]pprove the new definitions, [s]kip (default s): ")
