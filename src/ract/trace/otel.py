"""OpenTelemetry export of a run's trace (SUBSTRATE section 6.5).

Two ways out, both opt-in and both built on one projection:

- ``ract trace export <run> --otel <file>`` writes a local JSON file in
  the OTLP JSON form. It opens no connection, and a path on a network
  share is refused.
- :class:`OtlpExporter` mirrors a live run's events to an OTLP/HTTP
  endpoint the caller names. Nothing in RACT installs it: no
  ``ract.yaml`` key and no flag names an endpoint. Its requests go
  through the egress ledger's client, so each one is recorded and the
  offline switch refuses one to a host that is not this machine.

The projection reads only what :mod:`ract.trace.otel_genai` names (the
model, the provider, the token usage, the finish reason and the tool
names) and writes one span per model request and one per tool call.
Nothing else from the trace is exported: no digest, no key id, no tool
argument, no body reference, no prompt text. There is no switch that
adds prompt bodies.

A failed send is noted on stderr, masked and then cut, and the run
carries on. Nothing is retried.
"""

from __future__ import annotations

import builtins
import hashlib
import json
import os
import secrets
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ract.trace import otel_genai as names

if TYPE_CHECKING:
    from ract.trace.events import Event


# ---------------------------------------------------------------------------
# The projection
# ---------------------------------------------------------------------------


@dataclass
class Span:
    """One exported span: the only fields that leave the trace."""

    name: str
    kind: int
    trace_id: bytes
    span_id: bytes
    start_ns: int
    end_ns: int
    attributes: dict[str, Any]


def _new_trace_id() -> bytes:
    """16 random bytes, never all zero: one per export, not the run id."""
    while True:
        raw = secrets.token_bytes(16)
        if any(raw):
            return raw


def scrub(span: Span, notes: names.Notes) -> Span:
    """Run the egress secret scan over the span's attributes, then name it.

    Each redaction is counted in *notes* by the name of its pattern, and
    the span name is made again from the scanned values, so it carries
    nothing the scan took out.
    """
    from ract import egress_scan  # noqa: PLC0415

    attrs, counts = egress_scan.scan_payload(dict(span.attributes))
    for pattern, count in counts.items():
        text = f"a secret-shaped value was redacted ({pattern})"
        notes[text] = notes.get(text, 0) + count
    span.attributes = attrs
    span.name = names.clean_text(names.span_name(attrs))
    return span


class Projector:
    """Turns events into spans, one event at a time.

    A ``model.response`` answers the latest request still waiting, as
    ``ract trace inspect`` pairs them; a ``tool.invocation.post`` ends
    the latest ``tool.invocation.pre`` of the same tool. Every value
    that is not exported is counted in :attr:`notes`.

    The trace id is random, one per projector (one per export), and does
    not carry the run id. Each span id is a hash of that trace id and the
    event id, so two exports of one run share no id.
    """

    def __init__(self) -> None:
        self.trace_id = _new_trace_id()
        self.notes: names.Notes = {}
        self.requests = 0
        self.tools = 0
        self._waiting: list[Span] = []
        self._tool_starts: dict[str, list[int]] = {}

    def _note(self, text: str) -> None:
        self.notes[text] = self.notes.get(text, 0) + 1

    def _span_id(self, event_id: Any) -> bytes:
        raw = bytes(event_id) if isinstance(event_id, (bytes, bytearray)) else b""
        digest = hashlib.sha256(b"span\0" + self.trace_id + raw).digest()
        return digest[:8] if any(digest[:8]) else b"\0" * 7 + b"\1"

    def _time(self, event: Any) -> int:
        value = getattr(event, "timestamp_ns", None)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            self._note("an event time that is not a count")
            return 0
        return value

    def feed(self, event: Any) -> list[Span]:
        """The spans this event completes (often none)."""
        payload = event.payload if isinstance(event.payload, dict) else {}
        kind = str(event.kind)
        if kind == "model.request":
            attrs = names.request_attributes(payload, self.notes)
            now = self._time(event)
            self._waiting.append(
                Span(
                    name=names.span_name(attrs),
                    kind=names.KIND_CLIENT,
                    trace_id=self.trace_id,
                    span_id=self._span_id(event.id),
                    start_ns=now,
                    end_ns=now,
                    attributes=attrs,
                )
            )
            self.requests += 1
            return []
        if kind == "model.response":
            if not self._waiting:
                self._note("a reply with no request")
                return []
            span = self._waiting.pop()
            span.attributes.update(names.response_attributes(payload, self.notes))
            span.end_ns = max(self._time(event), span.start_ns)
            return [span]
        if kind == "tool.invocation.pre":
            tool = payload.get("tool_id")
            key = tool if isinstance(tool, str) else ""
            self._tool_starts.setdefault(key, []).append(self._time(event))
            return []
        if kind == "tool.invocation.post":
            attrs = names.tool_attributes(payload, self.notes)
            tool = payload.get("tool_id")
            starts = self._tool_starts.get(tool if isinstance(tool, str) else "")
            end = self._time(event)
            start = min(starts.pop(), end) if starts else end
            self.tools += 1
            return [
                Span(
                    name=names.span_name(attrs),
                    kind=names.KIND_INTERNAL,
                    trace_id=self.trace_id,
                    span_id=self._span_id(event.id),
                    start_ns=start,
                    end_ns=end,
                    attributes=attrs,
                )
            ]
        return []

    def finish(self) -> list[Span]:
        """The requests no reply answered, exported without reply attributes."""
        left, self._waiting = self._waiting, []
        for _ in left:
            self._note("a request with no reply")
        return left


def event_to_span_attributes(event: "Event") -> dict[str, Any]:
    """The attributes one event gives on its own: only the names in ``otel_genai``."""
    payload = event.payload if isinstance(event.payload, dict) else {}
    notes: names.Notes = {}
    kind = str(event.kind)
    if kind == "model.request":
        return names.request_attributes(payload, notes)
    if kind == "model.response":
        return names.response_attributes(payload, notes)
    if kind == "tool.invocation.post":
        return names.tool_attributes(payload, notes)
    return {}


# ---------------------------------------------------------------------------
# The local file
# ---------------------------------------------------------------------------


def _otlp_value(value: Any) -> dict[str, Any]:
    if isinstance(value, int) and not isinstance(value, bool):
        return {"intValue": str(value)}
    if isinstance(value, list):
        return {"arrayValue": {"values": [_otlp_value(v) for v in value]}}
    return {"stringValue": str(value)}


def _otlp_attributes(attrs: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": k, "value": _otlp_value(v)} for k, v in attrs.items()]


def otlp_document(spans: list[Span]) -> dict[str, Any]:
    """The OTLP JSON form of *spans*: a resource, a scope and the spans."""
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": _otlp_attributes(
                        {names.SERVICE_NAME_ATTRIBUTE: names.SERVICE_NAME}
                    )
                },
                "scopeSpans": [
                    {
                        "scope": {"name": names.SCOPE_NAME},
                        "spans": [
                            {
                                "traceId": s.trace_id.hex(),
                                "spanId": s.span_id.hex(),
                                "name": s.name,
                                "kind": s.kind,
                                "startTimeUnixNano": str(s.start_ns),
                                "endTimeUnixNano": str(s.end_ns),
                                "attributes": _otlp_attributes(s.attributes),
                            }
                            for s in spans
                        ],
                    }
                ],
            }
        ]
    }


class ExportRefused(ValueError):
    """The export file is not written: the reason is in the message."""


def _drive_is_remote(drive: str) -> bool:
    if os.name != "nt" or len(drive) != 2 or drive[1] != ":":
        return False
    import ctypes  # noqa: PLC0415

    drive_remote = 4
    kernel = getattr(ctypes, "windll", None)
    if kernel is None:
        return False
    return bool(kernel.kernel32.GetDriveTypeW(drive + "\\") == drive_remote)


_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{n}" for n in range(1, 10)}
    | {f"LPT{n}" for n in range(1, 10)}
)


def _is_reserved(part: str) -> bool:
    """A Windows device name, with any extension (``nul.json``, ``COM1.txt``)."""
    stem = part.split(".", 1)[0].rstrip(" ").upper()
    return stem in _RESERVED_NAMES


def _same_or_inside(path: str, root: str) -> bool:
    a, b = os.path.normcase(path), os.path.normcase(root).rstrip("\\/")
    return a == b or a.startswith(b + os.sep) or a.startswith(b + "/")


def _inside_on_disk(path: Path, root: Path) -> bool:
    """Whether *path* or a folder above it is *root* itself, by identity on disk.

    The text test above misses a spelling the disk treats as the same
    folder: macOS disks ignore case and accept either Unicode form of a
    name (``STATE`` for ``state``), and neither ``resolve`` nor
    ``normcase`` changes that there. Each existing folder on the way up is
    compared with *root* as a file, so any spelling of it is caught.
    """
    try:
        if not root.exists():
            return False
    except OSError as exc:
        # The text test above still decides for this folder.
        print(f"[otel] protected folder not compared on disk: {exc}", file=sys.stderr)
        return False
    for above in (path, *path.parents):
        try:
            if os.path.lexists(above) and os.path.samefile(above, root):
                return True
        except OSError as exc:
            print(f"[otel] folder not compared on disk: {exc}", file=sys.stderr)
            continue
    return False


def check_local_target(
    target: str,
    *,
    source: Path | None = None,
    protected: list[tuple[str, Path]] | None = None,
) -> Path:
    """*target* as a new local file to write, or :class:`ExportRefused`.

    Refused, each with its own reason: a NUL character; a device or long
    path (``\\\\?\\``, ``\\\\.\\``); a network share, because writing there
    sends the export to another machine; a path relative to a drive or to
    the root of the current drive; a colon after the drive, which names a
    data stream; a reserved device name (CON, PRN, AUX, NUL, CONIN$,
    CONOUT$, COM1 to COM9, LPT1 to LPT9, with any extension); the trace being
    read (*source*); a path inside one of the *protected* folders; a link
    or junction; a folder; a file that already exists; and a parent
    folder that does not exist (it is never made).
    """
    from pathlib import PureWindowsPath  # noqa: PLC0415

    from ract.workspace_path import _is_link_or_junction  # noqa: PLC0415

    shown = names.clean_text(target)
    if "\0" in target:
        raise ExportRefused("the file name holds a NUL character; not written")
    lowered = target.replace("/", "\\")
    if lowered.startswith(("\\\\?\\", "\\\\.\\")):
        raise ExportRefused(
            f"{shown} is a device or long path (\\\\?\\ or \\\\.\\); not written"
        )
    network = (
        f"{shown} is a network path; the export writes a local file only, "
        "so it is not written"
    )
    if lowered.startswith("\\\\"):
        raise ExportRefused(network)
    windows = PureWindowsPath(target)
    if bool(windows.root) != bool(windows.drive) and (
        os.name == "nt" or target.startswith("\\") or windows.drive
    ):
        raise ExportRefused(
            f"{shown} is relative to a drive or to the root of the current "
            "drive; give a full path, or one relative to this folder; not written"
        )
    parts = [p for p in windows.parts if p != windows.anchor]
    # A colon after the drive names an NTFS data stream: the bytes would
    # be attached to the file or folder before it (the trace itself, a
    # file that exists, the state folder). Refused on every platform.
    if any(":" in part for part in parts):
        raise ExportRefused(f"{shown} names a data stream (a colon); not written")
    # On Windows any part of the path may name a device; elsewhere only
    # the file name is checked, so the file stays portable.
    checked = parts if os.name == "nt" else parts[-1:]
    if any(_is_reserved(part) for part in checked):
        raise ExportRefused(f"{shown} uses a reserved device name; not written")
    path = Path(target)
    try:
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ExportRefused(
            f"{shown} cannot be resolved ({type(exc).__name__}); not written"
        ) from exc
    text = str(resolved)
    if text.startswith("\\\\?\\"):
        text = text[4:]
        if text.upper().startswith("UNC\\"):
            raise ExportRefused(network)
    if text.startswith(("\\\\", "//")) or _drive_is_remote(resolved.drive):
        raise ExportRefused(network)
    if source is not None:
        try:
            same = os.path.lexists(path) and os.path.samefile(path, source)
        except OSError:
            same = False
        if same or _same_or_inside(text, str(Path(source).resolve(strict=False))):
            raise ExportRefused(f"{shown} is the trace being read; not written")
    for label, root in protected or []:
        try:
            root_text = str(Path(root).resolve(strict=False))
        except (OSError, RuntimeError, ValueError):
            root_text = os.path.abspath(root)
        if _same_or_inside(text, root_text) or _inside_on_disk(resolved, Path(root)):
            raise ExportRefused(
                f"{shown} is inside the {label} ({root_text}); not written"
            )
    if _is_link_or_junction(path):
        raise ExportRefused(f"{shown} is a link or junction; not written")
    if path.is_dir():
        raise ExportRefused(f"{shown} is a folder; not written")
    if os.path.lexists(path):
        raise ExportRefused(
            f"{shown} already exists; the export does not replace a file, "
            "so remove it first"
        )
    if not resolved.parent.is_dir():
        raise ExportRefused(
            f"the folder {resolved.parent} does not exist; it is not made, "
            "so the export is not written"
        )
    return path


def _write_new(target: Path, data: bytes) -> None:
    """Write *data* as a new file at *target*; an existing file is never replaced.

    The bytes go to a temporary file in the same folder, which is then
    linked into place (a link fails when the name is taken). Where a
    hard link cannot be made, the file is created with exclusive create.
    """
    exists = ExportRefused(
        f"{target} already exists; the export does not replace a file, "
        "so remove it first"
    )
    handle, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".ract-tmp", dir=target.parent
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.link(temp, target)
        except FileExistsError as exc:
            raise exists from exc
        except OSError:
            try:
                with open(target, "xb") as out:
                    out.write(data)
                    out.flush()
                    os.fsync(out.fileno())
            except FileExistsError as exc:
                raise exists from exc
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError as exc:
            builtins.print(
                f"[ract] the temporary file {temp} stays: {exc}", file=sys.stderr
            )


@dataclass
class ExportSummary:
    spans: int
    requests: int
    tools: int
    notes: dict[str, int]


def export_otel_file(
    events: list[Any], target: Path, notes: names.Notes | None = None
) -> ExportSummary:
    """Write the OTLP JSON export of *events* to *target* as a new file.

    *notes* are the caller's own notes (a dropped torn tail, say); they
    come first in the summary's notes.
    """
    projector = Projector()
    if notes:
        projector.notes.update(notes)
    spans: list[Span] = []
    for event in events:
        spans.extend(projector.feed(event))
    spans.extend(projector.finish())
    spans = [scrub(span, projector.notes) for span in spans]
    data = json.dumps(otlp_document(spans), indent=2, ensure_ascii=True) + "\n"
    _write_new(target, data.encode("ascii"))
    return ExportSummary(
        spans=len(spans),
        requests=projector.requests,
        tools=projector.tools,
        notes=dict(projector.notes),
    )


# ---------------------------------------------------------------------------
# The OTLP mirror
# ---------------------------------------------------------------------------


class OtlpEndpointRefused(ValueError):
    """The endpoint is not an http or https URL with a host."""


def _note(text: str) -> None:
    """One line on stderr: the text masked whole, then cut."""
    from ract import redaction  # noqa: PLC0415
    from ract.trace.shown import shown_line  # noqa: PLC0415

    builtins.print(
        shown_line(f"[ract] OpenTelemetry export: {redaction.body(text, 200)}"),
        file=sys.stderr,
        flush=True,
    )


@dataclass
class OtlpExporter:
    """Mirror a run's spans to an OTLP/HTTP endpoint the caller names.

    Construction checks the endpoint and makes no connection. After
    :meth:`install`, each span goes to a batch that the OpenTelemetry SDK
    sends on its own thread, as one protobuf request through
    ``egress_ledger.client("otel")``: the ledger records it, and the
    offline switch refuses it when the host is not this machine. A send
    that fails is noted on stderr and not retried; the run carries on.

    What is sent: the resource attribute ``service.name``, the scope name
    ``ract.trace``, and for each span its name, kind, start and end time,
    the attributes of :mod:`ract.trace.otel_genai`, and the trace and
    span ids the SDK makes. The SDK's default resource and the
    ``OTEL_RESOURCE_ATTRIBUTES`` variable are not used.
    """

    endpoint: str
    headers: dict[str, str] = field(default_factory=dict)
    service_name: str = names.SERVICE_NAME
    timeout_s: float = 5.0
    transport: Any = None
    _installed: bool = field(default=False, init=False, repr=False)
    _tracer: Any = field(default=None, init=False, repr=False)
    _provider: Any = field(default=None, init=False, repr=False)
    _client: Any = field(default=None, init=False, repr=False)
    _projector: Projector = field(default_factory=Projector, init=False, repr=False)
    _noted: set[str] = field(default_factory=set, init=False, repr=False)
    _started: int = field(default=0, init=False, repr=False)
    _handled: int = field(default=0, init=False, repr=False)
    # Spans the endpoint took (a 2xx answer), and sends that failed or were
    # refused; shutdown() reports both.
    delivered: int = field(default=0, init=False)
    failed_sends: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        from ract.trace.shown import shown_line  # noqa: PLC0415

        parts = urlsplit(self.endpoint) if isinstance(self.endpoint, str) else None
        try:
            host = parts.hostname if parts is not None else None
        except ValueError:
            host = None
        if parts is None or parts.scheme not in ("http", "https") or not host:
            raise OtlpEndpointRefused(
                "the OTLP endpoint is not an http or https URL with a host: "
                + shown_line(self.endpoint, limit=120)
            )
        self._host = host

    def install(self) -> None:
        """Make the SDK's tracer and batch; the global provider is left alone."""
        if self._installed:
            return
        from opentelemetry.exporter.otlp.proto.common.trace_encoder import (
            encode_spans,
        )
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import (
            BatchSpanProcessor,
            SpanExporter,
            SpanExportResult,
        )

        owner = self

        class _LedgerSpanExporter(SpanExporter):  # type: ignore[misc]
            def export(self, spans: Any) -> Any:
                body = encode_spans(spans).SerializeToString()
                ok = owner._send(body, len(spans))
                return SpanExportResult.SUCCESS if ok else SpanExportResult.FAILURE

            def shutdown(self) -> None:
                owner._close_client()

            def force_flush(self, timeout_millis: int = 30000) -> bool:
                return True

        resource = Resource({names.SERVICE_NAME_ATTRIBUTE: self.service_name})
        provider = TracerProvider(resource=resource)
        provider.add_span_processor(BatchSpanProcessor(_LedgerSpanExporter()))
        self._provider = provider
        self._tracer = provider.get_tracer(names.SCOPE_NAME)
        self._installed = True

    def _send(self, body: bytes, count: int) -> bool:
        """One request, never retried; a failure is noted and returns False."""
        from ract import egress_ledger  # noqa: PLC0415

        self._handled += count
        try:
            if self._client is None:
                self._client = egress_ledger.client(
                    "otel", timeout=self.timeout_s, transport=self.transport
                )
            response = self._client.post(
                self.endpoint,
                content=body,
                headers={**self.headers, "content-type": "application/x-protobuf"},
            )
        except Exception as exc:  # noqa: BLE001 -- noted; the run carries on
            self.failed_sends += 1
            _note(
                f"{count} spans were not delivered to {self._host}: "
                f"{type(exc).__name__}: {exc}"
            )
            return False
        if not 200 <= response.status_code < 300:
            self.failed_sends += 1
            _note(
                f"the endpoint {self._host} answered {response.status_code}; "
                f"{count} spans were not delivered"
            )
            return False
        self.delivered += count
        return True

    def _close_client(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                client.close()
            except Exception as exc:  # noqa: BLE001
                _note(f"the connection did not close: {type(exc).__name__}: {exc}")

    def _say_new_notes(self) -> None:
        for text in self._projector.notes:
            if text not in self._noted:
                self._noted.add(text)
                _note(f"not exported: {text}")

    def _start(self, span: Span) -> None:
        from opentelemetry.context import Context
        from opentelemetry.trace import SpanKind

        span = scrub(span, self._projector.notes)
        kind = SpanKind.CLIENT if span.kind == names.KIND_CLIENT else SpanKind.INTERNAL
        made = self._tracer.start_span(
            span.name,
            context=Context(),
            kind=kind,
            attributes=span.attributes,
            start_time=span.start_ns,
        )
        made.end(end_time=span.end_ns)
        self._started += 1

    def as_sink(self) -> Any:
        """Return a sink callable suitable for ``JsonlEventWriter.add_mirror``."""

        def _sink(event: "Event") -> None:
            self.mirror(event)

        return _sink

    def mirror(self, event: "Event") -> None:
        """Hand one event to the projection; a finished span goes to the batch.

        Never raises: a span that cannot be made is noted and the run
        carries on.
        """
        if not self._installed or self._tracer is None:
            return
        try:
            for span in self._projector.feed(event):
                self._start(span)
        except Exception as exc:  # noqa: BLE001 -- noted; the run carries on
            _note(f"a span was not made: {type(exc).__name__}: {exc}")
        self._say_new_notes()

    def flush(self, timeout_ms: int = 10000) -> bool:
        """Send what the batch holds now; False when it did not finish in time."""
        if self._provider is None:
            return True
        return bool(self._provider.force_flush(timeout_ms))

    def shutdown(self, timeout_ms: int = 10000) -> bool:
        """Send the requests no reply answered and the batch, then stop.

        Returns True only when every span made was delivered: False when
        a send failed or was refused, or a span was made but never handed
        to a send (the batch was full or the time ran out). Either way a
        note says how many of the spans made were delivered, and
        :attr:`delivered` holds the count.
        """
        if not self._installed:
            return True
        try:
            for span in self._projector.finish():
                self._start(span)
        except Exception as exc:  # noqa: BLE001
            _note(f"a span was not made: {type(exc).__name__}: {exc}")
        self._say_new_notes()
        flushed = self.flush(timeout_ms)
        try:
            self._provider.shutdown()
        except Exception as exc:  # noqa: BLE001
            _note(f"the batch did not stop: {type(exc).__name__}: {exc}")
        self._installed = False
        lost = self._started - self._handled
        if lost > 0:
            _note(f"{lost} spans were dropped before they were sent")
        ok = flushed and lost <= 0 and self.failed_sends == 0
        if not ok:
            _note(f"{self.delivered} of {self._started} spans were delivered")
        return ok


def install_otlp_exporter(
    endpoint: str | None, headers: dict[str, str] | None = None
) -> OtlpExporter | None:
    """An installed :class:`OtlpExporter`, or ``None`` when no endpoint is given."""
    if not endpoint:
        return None
    exporter = OtlpExporter(endpoint=endpoint, headers=headers or {})
    exporter.install()
    return exporter


__all__ = [
    "ExportRefused",
    "ExportSummary",
    "OtlpEndpointRefused",
    "OtlpExporter",
    "Projector",
    "Span",
    "check_local_target",
    "event_to_span_attributes",
    "export_otel_file",
    "install_otlp_exporter",
    "otlp_document",
]


# RACT v0.7.2 - Evidence and Replay
