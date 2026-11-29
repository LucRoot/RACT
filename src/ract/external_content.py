"""A session that holds external content asks before every outward action (V7-R09).

LR:: Three things together make a session dangerous: it holds text from
outside (a fetched page, a search result, an MCP server's answer), it can
reach private data, and it can send something out (the network, or a
write outside the workspace). Each tool says which of the three it does
with labels on its ``ToolSpec``:

- ``read_private``: it can read files outside the workspace, secret-shaped
  files, ``.git`` or ``.ract`` internals or the state folder, or a process
  it starts can (an unconfined command runs with the user's rights).
- ``read_external``: what it returns can carry text from another host.
- ``write_external``: it can use the network or write outside the
  workspace, whether or not a sandbox confines it on this machine.

A tool with no labels, an MCP tool and a name no tool registers carry all
three (fail closed).

The flag is coarse and one-way. It is set the first time a
``read_external`` tool returns content, an MCP server answers a call or
the listing a call needs, a configured web retrieval gets a reply, a
command whose rule turns the network on returns, or a session is resumed
whose record says it held external content (or, for an older record, has
an answered outcome). From then on, every ``write_external`` action asks
the person, every time: no allow rule, "for this session" answer, step
approval or ``--yolo`` covers it, and the loop's own test run and lint
and type check do not run. Where nobody can answer, the question is a
recorded denial. The flag lives in this process's memory and is saved
with the session record: there is no call that clears it, no tool reaches
it, and ``/session new`` and ``/resume`` keep it; only a new RACT process
that resumes no such session starts clear. It only ever adds a question:
it never approves anything and never lowers a tier.

Not covered: a command whose rule says the network is off, on a machine
that does not enforce it, can still fetch and print outside text; that
output does not set the flag.

The private leg is read from the labels too: it holds when any registered
tool is labelled ``read_private``. The command tools and ``git_diff`` are,
so in this release it always holds.
"""

from __future__ import annotations

import threading

READ_PRIVATE = "read_private"
READ_EXTERNAL = "read_external"
WRITE_EXTERNAL = "write_external"
LABELS: frozenset[str] = frozenset({READ_PRIVATE, READ_EXTERNAL, WRITE_EXTERNAL})

# The label sets the built-in tools use.
NONE: frozenset[str] = frozenset()
PRIVATE: frozenset[str] = frozenset({READ_PRIVATE})
# A command: an unconfined process can read any file and send anything.
COMMAND: frozenset[str] = frozenset({READ_PRIVATE, WRITE_EXTERNAL})
# A request to another host: the request goes out, the answer comes in.
NETWORK: frozenset[str] = frozenset({READ_EXTERNAL, WRITE_EXTERNAL})
# Not known (an MCP tool, a tool with no labels): all three.
UNKNOWN: frozenset[str] = LABELS

# The rule value in ``policy.decided`` and the question kind.
RULE = "external_content"

# Why a command the loop runs without a question (its test run, its lint and
# type check) did not run once the session holds external content.
LOOP_NOT_RUN = (
    "not run: the session holds external content and the loop asks no "
    "question before a command"
)

# How many origins the question names before it counts the rest.
_SHOWN_ORIGINS = 3
_ORIGIN_CHARS = 80


class _Latch:
    """The session's flag: set once, never cleared."""

    __slots__ = ("_lock", "_origins")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._origins: list[str] = []

    def note(self, entry: str) -> None:
        with self._lock:
            if entry not in self._origins:
                self._origins.append(entry)

    def held(self) -> bool:
        with self._lock:
            return bool(self._origins)

    def origins(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._origins)


_latch = _Latch()


def note(origin: str, where: str = "") -> None:
    """External content (*origin*, from *where*) entered this session."""
    from ract.session_events import safe_text

    entry = " ".join(safe_text(str(origin)).split())[:_ORIGIN_CHARS] or "external"
    place = " ".join(safe_text(str(where)).split())[:_ORIGIN_CHARS]
    _latch.note(f"{entry} from {place}" if place else entry)


def held() -> bool:
    """True once external content entered this session."""
    return _latch.held()


def origins() -> tuple[str, ...]:
    """Where the external content came from, escaped, in the order it came."""
    return _latch.origins()


# Tools an agent loop answers itself, not through the registry. read_masked
# (V7-R17) reads back an output RACT kept in its own offload store; the
# output's own tool set the flag when it first returned, and masking or
# compaction never clears it.
LOOP_TOOLS: dict[str, frozenset[str]] = {"read_masked": NONE}


def labels_of(name: str) -> frozenset[str]:
    """The labels of tool *name*: an MCP tool or an unknown name carries all three."""
    if name in LOOP_TOOLS:
        return LOOP_TOOLS[name]
    if name.startswith("mcp:") or "/" in name:
        return UNKNOWN
    from ract.tools import REGISTRY

    spec = REGISTRY.get(name)
    return spec_labels(spec) if spec is not None else UNKNOWN


def spec_labels(spec: object) -> frozenset[str]:
    """A spec's declared labels, or all three when it declares none."""
    labels = getattr(spec, "labels", None)
    return labels if isinstance(labels, frozenset) else UNKNOWN


def private_reachable() -> bool:
    """True when any registered tool is labelled ``read_private``."""
    from ract.tools import REGISTRY

    return any(READ_PRIVATE in spec_labels(s) for s in REGISTRY.values())


def asks(labels: frozenset[str]) -> bool:
    """True when an action with *labels* must ask the person now, every time."""
    return WRITE_EXTERNAL in labels and held() and private_reachable()


def session_answer_usable(labels: frozenset[str]) -> bool:
    """False when a session answer for this action could never be used again.

    An action that is both ``read_external`` and ``write_external`` sets the
    flag when it returns, and the flag then makes it ask every time, so a
    "for this session" answer is not offered for it.
    """
    return not (
        READ_EXTERNAL in labels and WRITE_EXTERNAL in labels and private_reachable()
    )


def question_line() -> str:
    """The line a question shows when it asks because of the flag."""
    seen = origins()
    named = "; ".join(seen[:_SHOWN_ORIGINS])
    if len(seen) > _SHOWN_ORIGINS:
        named += f"; and {len(seen) - _SHOWN_ORIGINS} more"
    return (
        f"asked every time: this session holds external content ({named}); "
        "no allow rule or session answer covers it"
    )


__all__ = [
    "COMMAND",
    "LABELS",
    "NETWORK",
    "NONE",
    "PRIVATE",
    "READ_EXTERNAL",
    "READ_PRIVATE",
    "RULE",
    "UNKNOWN",
    "WRITE_EXTERNAL",
    "asks",
    "held",
    "labels_of",
    "note",
    "origins",
    "private_reachable",
    "question_line",
    "session_answer_usable",
    "spec_labels",
]
