"""The trace anchor: a small record of a trace's head, kept outside it.

``ract trace anchor <run> <file>`` reads a run's trace, checks its whole
hash chain and writes one JSON object to the file the operator names: the
run id, the hash of the last event (the head), the number of events, the
time in UTC and, when an operator key exists, the key id and an Ed25519
signature over those fields. Without an operator key the record says
``"signed": false`` and carries a note that says it is unsigned.

``ract trace verify <run> --anchor <file>`` reads the record as untrusted
input and checks that the trace still holds at least that many events and
that the event at that position is the anchored head. A trace that was
cut short, or rewritten into another chain, fails. A trace that grew
since still passes: the anchor covers the events it counted.

The record holds hashes, a count, a time and a key id: no payload, no
prompt and no secret. The head is the chain hash the trace already holds
for its last event. RACT writes the file and stops there: it never sends
the record anywhere. Copying it to another disk or another machine is the
operator's step, and is what makes it hard for anyone on this machine to
rewrite both the trace and its anchor.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ract.canonical import dumps_jcs

FORMAT = "ract-trace-anchor/1"
MAX_ANCHOR_BYTES = 4096
UNSIGNED_NOTE = "unsigned: no operator key existed when this anchor was written"
_DOMAIN = b"ract-trace-anchor/1\n"
_SIGNED_FIELDS = ("format", "run_id", "head", "events", "time", "key_id")
_ALL_FIELDS = frozenset(
    {"format", "run_id", "head", "events", "time", "signed", "key_id", "signature"}
)
_HEX32 = re.compile(r"[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
_KEY_ID = re.compile(r"ed25519:[0-9a-f]{16}")
_MAX_EVENTS = 10**9


class AnchorRefused(Exception):
    """The anchor cannot be written or read; the message says why, in words."""


class TraceNotAnchored(AnchorRefused):
    """The trace's chain does not hold, so its head is not anchored."""


@dataclass(frozen=True)
class TraceHead:
    """What a trace's verified chain ends in."""

    run_id: str
    head: str
    events: int
    torn: bool


@dataclass
class AnchorCheck:
    """The outcome of a trace checked against an anchor.

    ``matches`` is True when the trace holds the anchored head at the
    anchored position and any signature holds. ``tampered`` is True when
    the trace was cut short or rewritten since the anchor.
    """

    matches: bool
    tampered: bool
    signed: bool
    key_id: str | None
    events: int
    lines: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "matches": self.matches,
            "tampered": self.tampered,
            "signed": self.signed,
            "key_id": self.key_id,
            "events": self.events,
            "lines": list(self.lines),
        }


def read_head(events_path: Path | str) -> TraceHead:
    """The head of the trace at *events_path*, after checking every link.

    Raises :class:`TraceNotAnchored` when a line is refused or a hash does
    not match, and :class:`AnchorRefused` when the file holds no event or
    cannot be read.
    """
    run_id, hashes, torn = _chain(events_path)
    if not hashes:
        raise AnchorRefused("the trace holds no event")
    return TraceHead(run_id=run_id, head=hashes[-1], events=len(hashes), torn=torn)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def signed_bytes(record: dict[str, Any]) -> bytes:
    """The bytes a signature covers: a fixed label, then the fields in canonical JSON."""
    return _DOMAIN + dumps_jcs({name: record.get(name) for name in _SIGNED_FIELDS})


def make_record(
    head: TraceHead, signer: tuple[str, Any] | None, *, time: str | None = None
) -> dict[str, Any]:
    """The anchor record for *head*: signed with *signer* ``(key_id, private key)``, or not."""
    record: dict[str, Any] = {
        "format": FORMAT,
        "run_id": head.run_id,
        "head": head.head,
        "events": head.events,
        "time": time or _now(),
        "key_id": None,
    }
    if signer is None:
        record.update(signed=False, signature=None, note=UNSIGNED_NOTE)
        return record
    key_id, private = signer
    record["key_id"] = key_id
    signature = private.sign(signed_bytes(record))
    record.update(signed=True, signature=base64.b64encode(signature).decode("ascii"))
    return record


def _signer() -> tuple[str, Any] | None:
    """``(key_id, private key)`` from the operator key, or None when there is none.

    A key that exists and cannot be unlocked here (no terminal, a wrong
    passphrase, a damaged file) raises :class:`AnchorRefused`: the anchor
    is then not written, rather than written unsigned.
    """
    from ract.policy.operator_key import (  # noqa: PLC0415
        NoOperatorKey,
        OperatorKeyError,
        load_public,
        read_passphrase,
    )
    from ract.policy.unlock import SESSION_WINDOW, window_minutes  # noqa: PLC0415

    try:
        public = load_public()
    except NoOperatorKey:
        return None
    except OperatorKeyError as exc:
        raise AnchorRefused(
            f"the operator key cannot be read: {exc} ({exc.hint})"
        ) from exc
    try:
        private = SESSION_WINDOW.signing_key(
            read_passphrase, minutes=window_minutes("best_effort")
        )
    except OperatorKeyError as exc:
        raise AnchorRefused(
            f"the operator key is not unlocked: {exc} ({exc.hint})"
        ) from exc
    return public.key_id, private


def write_record(path: Path | str, record: dict[str, Any]) -> None:
    """Write *record* to a new file at *path*; an existing file is never replaced."""
    target = Path(path)
    data = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if len(data) > MAX_ANCHOR_BYTES:
        raise AnchorRefused(f"the anchor would be larger than {MAX_ANCHOR_BYTES} bytes")
    if os.path.lexists(target):
        raise AnchorRefused(f"{target} is already there; name a new file")
    try:
        with open(target, "xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
    except FileExistsError as exc:
        raise AnchorRefused(f"{target} is already there; name a new file") from exc
    except OSError as exc:
        try:
            if target.is_file() and target.stat().st_size != len(data):
                target.unlink()
        except OSError as cleanup:
            print(f"[trace anchor] a partial {target} stays: {cleanup}", flush=True)
        raise AnchorRefused(
            f"{target} cannot be written: {exc.strerror or exc}"
        ) from exc


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError("a field appears twice")
        seen[key] = value
    return seen


def _no_constant(_name: str) -> Any:
    raise ValueError("a number that is not finite")


def read_record(path: Path | str) -> dict[str, Any]:
    """The anchor record at *path*, read as untrusted input and checked field by field."""
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted  # noqa: PLC0415

    try:
        data = read_untrusted(path, max_bytes=MAX_ANCHOR_BYTES)
    except UntrustedFileRefused as exc:
        raise AnchorRefused(f"the anchor file is not read: it {exc.reason}") from exc
    if data is None:
        raise AnchorRefused("there is no anchor file at that path")
    try:
        record = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_no_duplicates,
            parse_constant=_no_constant,
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise AnchorRefused(
            f"the anchor file is not one JSON object ({type(exc).__name__})"
        ) from exc
    if not isinstance(record, dict):
        raise AnchorRefused("the anchor file is not one JSON object")
    problem = _shape_problem(record)
    if problem:
        raise AnchorRefused(f"the anchor file is not a {FORMAT} record: {problem}")
    return record


def _is_text(value: Any, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _shape_problem(record: dict[str, Any]) -> str | None:
    """What is wrong with the record's fields, naming fields only, never values."""
    names = set(record)
    signed = record.get("signed")
    expected = _ALL_FIELDS | ({"note"} if signed is False else set())
    if names != expected:
        missing = sorted(expected - names)
        extra = len(names - expected)
        return f"missing {missing}, {extra} unexpected field(s)"
    if record["format"] != FORMAT:
        return "the format is not this one"
    if not _is_text(record["run_id"], _HEX32):
        return "run_id is not 32 lowercase hex digits"
    if not _is_text(record["head"], _HEX64):
        return "head is not 64 lowercase hex digits"
    events = record["events"]
    if isinstance(events, bool) or not isinstance(events, int):
        return "events is not a whole number"
    if not 1 <= events <= _MAX_EVENTS:
        return "events is out of range"
    if not _is_text(record["time"], _TIME):
        return "time is not a UTC time like 2026-01-31T12:00:00Z"
    if signed is True:
        if not _is_text(record["key_id"], _KEY_ID):
            return "key_id is not an ed25519 key id"
        signature = record["signature"]
        if not isinstance(signature, str) or len(signature) > 200:
            return "signature is not text"
        try:
            raw = base64.b64decode(signature, validate=True)
        except (binascii.Error, ValueError):
            return "signature is not base64"
        if len(raw) != 64:
            return "signature is not 64 bytes"
        return None
    if signed is False:
        if record["key_id"] is not None or record["signature"] is not None:
            return "an unsigned record names a key or a signature"
        if record["note"] != UNSIGNED_NOTE:
            return "the unsigned note is not the expected one"
        return None
    return "signed is not true or false"


def _strict_pin() -> Any:
    """The pinned operator key, None when none is pinned, read strictly.

    ``operator_key.pinned`` returns None for a user config that cannot be
    read or a damaged ``operator_key`` entry; its other callers treat None
    as "not verified", which fails closed. Here None would let an unsigned
    anchor pass, so those cases raise :class:`AnchorRefused` instead.
    """
    from ract.bounded_parse import Unparsed, parse  # noqa: PLC0415
    from ract.policy.operator_key import (  # noqa: PLC0415
        OperatorKeyError,
        PublicKey,
        _config_file,
        _unb64,
        key_id,
    )

    path = _config_file(None)
    unreadable = "the pinned operator key cannot be read"
    if not os.path.lexists(path):
        return None
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted  # noqa: PLC0415

    try:
        data = read_untrusted(path)
        loaded = parse("yaml-config", (data or b"").decode("utf-8"))
    except UntrustedFileRefused as exc:
        raise AnchorRefused(f"{unreadable}: the user config {exc.reason}") from exc
    except UnicodeDecodeError as exc:
        raise AnchorRefused(f"{unreadable}: the user config is not UTF-8") from exc
    except Unparsed as exc:
        raise AnchorRefused(
            f"{unreadable}: the user config does not parse ({exc.reason})"
        ) from exc
    if loaded is None:
        return None
    if not isinstance(loaded, dict):
        raise AnchorRefused(f"{unreadable}: the user config is not a mapping")
    entry = loaded.get("operator_key")
    if entry is None:
        return None
    damaged = f"{unreadable}: the operator_key entry in the user config is damaged"
    if not isinstance(entry, dict):
        raise AnchorRefused(damaged)
    try:
        public = _unb64(entry.get("public_key"), "pinned public key")
    except OperatorKeyError as exc:
        raise AnchorRefused(damaged) from exc
    if len(public) != 32 or key_id(public) != entry.get("key_id"):
        raise AnchorRefused(damaged)
    return PublicKey(entry["key_id"], public)


def check(events_path: Path | str, record: dict[str, Any]) -> AnchorCheck:
    """Check the trace at *events_path* against an anchor *record* already read."""
    signed = record["signed"] is True
    result = AnchorCheck(
        matches=False,
        tampered=False,
        signed=signed,
        key_id=record["key_id"],
        events=record["events"],
    )
    try:
        key = _strict_pin()
    except AnchorRefused as exc:
        # A pin that cannot be read is not "no pin": that would let an
        # unsigned record pass where a signed one is required.
        result.lines.append(str(exc))
        return result
    unchecked = False
    if not signed and key is not None:
        # The downgrade: whoever rewrote the trace can write an unsigned
        # record. Refused; the count and the head are still checked below,
        # so a cut or rewritten trace is still said and exits 2.
        unchecked = True
        result.lines.append(
            "the anchor is unsigned, and a signed anchor is required because "
            f"an operator key is pinned ({key.key_id})"
        )
    elif signed and key is None:
        # Not a pass; the count and the head are still checked below.
        unchecked = True
        result.lines.append(
            f"the anchor is signed by {record['key_id']}, and no operator key "
            "is pinned here, so the signature was not checked"
        )
    elif signed and key is not None:
        if key.key_id != record["key_id"]:
            result.lines.append(
                f"the anchor is signed by {record['key_id']}, not by the pinned "
                f"operator key {key.key_id}"
            )
            return result
        signature = base64.b64decode(record["signature"])
        if not key.verify(signature, signed_bytes(record)):
            result.lines.append(
                "the anchor's signature does not verify: the record was changed "
                "after it was signed"
            )
            return result
        result.lines.append(
            f"anchor: signed by {record['key_id']}; the signature holds"
        )
    else:
        result.lines.append(
            "anchor: unsigned; it shows the trace matches this file, not who "
            "wrote the file"
        )
    try:
        run_id, hashes, _torn = _chain(events_path)
    except AnchorRefused as exc:
        result.lines.append(f"the trace is not checked against the anchor: {exc}")
        result.tampered = isinstance(exc, TraceNotAnchored)
        return result
    if hashes and run_id != record["run_id"]:
        result.lines.append("the anchor is for another run than this trace")
        return result
    count = record["events"]
    if len(hashes) < count:
        result.tampered = True
        result.lines.append(
            f"the trace holds {len(hashes)} event(s), and the anchor counted "
            f"{count}: the trace was cut short since the anchor was written"
        )
        return result
    if hashes[count - 1] != record["head"]:
        result.tampered = True
        result.lines.append(
            f"event {count} of the trace is not the anchored head: the trace "
            "was rewritten since the anchor was written"
        )
        return result
    # Without a checked signature (none, or an unsigned record while a key
    # is pinned) the head matches, but the run is not verified.
    result.matches = not unchecked
    grew = len(hashes) - count
    result.lines.append(
        f"the trace holds the anchored head at event {count}"
        + (f"; {grew} event(s) were added after it and are not covered" if grew else "")
    )
    return result


def _chain(events_path: Path | str) -> tuple[str, list[str], bool]:
    """The run id, the hash of every event, and whether a torn last line was left out.

    Every event is linked and hashed again, from the first; a refused
    line, a broken link or an event of another run is
    :class:`TraceNotAnchored`.
    """
    from ract.trace.events import ChainBrokenError, EventChain  # noqa: PLC0415
    from ract.trace.writer import (  # noqa: PLC0415
        TraceDocumentRefused,
        read_trace_document,
    )

    try:
        doc = read_trace_document(events_path)
    except (TraceDocumentRefused, OSError) as exc:
        raise AnchorRefused(f"the trace cannot be read: {exc}") from exc
    if doc.refusal_count:
        raise TraceNotAnchored(
            f"the trace has {doc.refusal_count} line(s) that are not events"
        )
    if not doc.events:
        return "", [], doc.torn_tail
    chain = EventChain(run_id=doc.events[0].run_id)
    try:
        for event in doc.events:
            if event.run_id != chain.run_id:
                raise ChainBrokenError("an event names another run")
            chain.append(event)
    except ChainBrokenError as exc:
        raise TraceNotAnchored(f"the trace's hash chain does not hold: {exc}") from exc
    hashes = [event.hash.hex() for event in chain.events]
    return chain.run_id.hex(), hashes, doc.torn_tail


def same_disk(first: Path | str, second: Path | str) -> bool | None:
    """True when both paths are on one device; None when that cannot be told."""
    try:
        return os.stat(first).st_dev == os.stat(second).st_dev
    except OSError as exc:
        print(f"[trace anchor] could not compare disks: {exc}", flush=True)
        return None


__all__ = [
    "AnchorCheck",
    "AnchorRefused",
    "FORMAT",
    "MAX_ANCHOR_BYTES",
    "TraceHead",
    "TraceNotAnchored",
    "UNSIGNED_NOTE",
    "check",
    "make_record",
    "read_head",
    "read_record",
    "signed_bytes",
    "write_record",
]
