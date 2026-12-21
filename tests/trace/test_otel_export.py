"""OpenTelemetry export: `ract trace export <run> --otel <file>`.

The export writes a local JSON file in the OTLP JSON form, with the
generative-AI attributes the trace holds: the model, the provider, the
token usage, the finish reason and the tool names. Nothing else from the
trace is written, prompt bodies have no switch at all, and no connection
is made. The attribute names live in one module (ract.trace.otel_genai),
because the convention is still in development.

The OTLP mirror (OtlpExporter) sends the same attributes, through the
egress ledger's client, so a request is recorded and the offline switch
governs it. A failed send is noted on stderr and the run carries on.
Every test points the user folders at a temporary folder; the mirror
tests use httpx.MockTransport as a local fake collector, so nothing
touches the network.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest

from ract.trace.writer import JsonlEventWriter

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src" / "ract"

RUN = bytes.fromhex("ab" * 16)
KEY_ID = "8d2e4f6a8b0c1d3e"
REQUEST_DIGEST = "c0ffee" + "1" * 58
RESPONSE_DIGEST = "a11ce5" + "2" * 58
BODY_DIGEST = "b0d1e5" + "3" * 58
CONTEXT_DIGEST = "c0n7e7" + "4" * 58
BODY_REF = "body-ref-0001"
ARG_TEXT = "ARG-TEXT-never-exported.py"
PROMPT_TEXT = "PROMPT-WORDS-never-exported"

CHAT_ONE = {
    "gen_ai.operation.name": "chat",
    "gen_ai.provider.name": "local",
    "gen_ai.request.model": "fake-coder",
    "gen_ai.response.finish_reasons": ["tool_calls"],
    "gen_ai.usage.input_tokens": 812,
    "gen_ai.usage.output_tokens": 64,
}
TOOL_ONE = {
    "gen_ai.operation.name": "execute_tool",
    "gen_ai.tool.name": "read_file",
}
CHAT_TWO = {
    "gen_ai.operation.name": "chat",
    "gen_ai.provider.name": "local",
    "gen_ai.request.model": "fake-coder",
    "gen_ai.response.finish_reasons": ["stop"],
}


@pytest.fixture(autouse=True)
def _private_user_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    for name in (
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        folder = tmp_path / name.lower()
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    monkeypatch.setenv("RACT_EGRESS_LEDGER", str(tmp_path / "egress.jsonl"))
    monkeypatch.delenv("RACT_NO_NETWORK", raising=False)
    monkeypatch.chdir(tmp_path)


def _request(**changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "provider": "local",
        "model": "fake-coder",
        "adapter": {"name": "openai_compatible", "version": "1"},
        "request_digest": REQUEST_DIGEST,
        "request_digest_alg": "hmac-sha256/v1",
        "key_id": KEY_ID,
        "context_digest": CONTEXT_DIGEST,
        "tool_schema_digest": "5" * 64,
        "purpose": "plan",
        "attempt": 1,
        "body_kept": True,
        "body_ref": BODY_REF,
        "body_reason": None,
        "body_digest": BODY_DIGEST,
        "body_digest_alg": "hmac-sha256/v1",
    }
    payload.update(changes)
    return payload


def _response(finish: Any, usage: Any) -> dict[str, Any]:
    return {
        "finish_reason": finish,
        "usage": usage,
        "response_digest": RESPONSE_DIGEST,
        "response_digest_alg": "hmac-sha256/v1",
    }


def _sample_events(writer: JsonlEventWriter) -> None:
    writer.emit("run.started", {"intent": PROMPT_TEXT})
    writer.emit(
        "context.assembled",
        {
            "step_id": None,
            "items": [
                {
                    "source": "system",
                    "pointer": "messages/0",
                    "sha256": "6" * 64,
                    "alg": "hmac-sha256/v1",
                    "key_id": KEY_ID,
                    "bytes": 10,
                    "trust": "owned",
                    "attestation": "unattested",
                }
            ],
            "template_digest": "7" * 64,
            "template_digest_alg": "hmac-sha256/v1",
            "prefix_digest": "8" * 64,
            "prefix_digest_alg": "hmac-sha256/v1",
            "total_bytes": 10,
        },
    )
    writer.emit("model.request", _request())
    writer.emit(
        "model.response",
        _response(
            "tool_calls",
            {"input_tokens": 812, "output_tokens": 64, "reported": True},
        ),
    )
    writer.emit(
        "tool.invocation.pre",
        {
            "tool_id": "read_file",
            "args_repr": f"{{'path': '{ARG_TEXT}'}}",
            "budget_used": 0,
            "budget_max": 8,
        },
    )
    writer.emit(
        "tool.invocation.post",
        {
            "tool_id": "read_file",
            "ok": True,
            "latency_ms": 1.5,
            "result_size_bytes": 99,
        },
    )
    writer.emit("model.request", _request(purpose="edit", body_kept=False))
    writer.emit(
        "model.response",
        _response(
            "stop", {"input_tokens": None, "output_tokens": None, "reported": False}
        ),
    )
    writer.emit(
        "run.completed",
        {"final_decision": "done", "duration_ns": 5, "event_count": 9},
    )


def _write_trace(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = JsonlEventWriter(path, run_id=RUN)
    _sample_events(writer)
    writer.close()
    return path


def _export(*argv: str) -> int:
    from ract.trace.cli_trace import _trace_command

    return _trace_command(["export", *argv])


def _said(capsys: pytest.CaptureFixture[str]) -> str:
    """What the export said on stderr, unfolded.

    A refusal names the path and folds to the screen width; a long
    temporary path (macOS's /private/var/folders/...) can fold it inside
    the reason, so the words are read with the line breaks taken out.
    """
    return " ".join(capsys.readouterr().err.split())


def _link_folder(real: Path, link: Path) -> None:
    """*link* names the folder *real*: a symbolic link, or a junction on Windows."""
    import os

    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        import _winapi

        _winapi.CreateJunction(str(real), str(link))


def _value(raw: dict[str, Any]) -> Any:
    if "stringValue" in raw:
        return raw["stringValue"]
    if "intValue" in raw:
        return int(raw["intValue"])
    if "arrayValue" in raw:
        return [_value(v) for v in raw["arrayValue"]["values"]]
    raise AssertionError(f"unexpected OTLP value {raw!r}")


def _attrs(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {item["key"]: _value(item["value"]) for item in items}


def _spans(document: dict[str, Any]) -> list[dict[str, Any]]:
    (resource,) = document["resourceSpans"]
    (scope,) = resource["scopeSpans"]
    spans: list[dict[str, Any]] = scope["spans"]
    return spans


# ---------------------------------------------------------------------------
# The file export
# ---------------------------------------------------------------------------


def test_the_export_writes_the_named_genai_attributes(tmp_path: Path) -> None:
    trace = _write_trace(tmp_path / "run" / "events.jsonl")
    (tmp_path / "out").mkdir()
    out = tmp_path / "out" / "run.otel.json"

    assert _export(str(trace), "--otel", str(out)) == 0

    spans = _spans(json.loads(out.read_text(encoding="utf-8")))
    assert [_attrs(s["attributes"]) for s in spans] == [CHAT_ONE, TOOL_ONE, CHAT_TWO]
    assert [s["name"] for s in spans] == [
        "chat fake-coder",
        "execute_tool read_file",
        "chat fake-coder",
    ]
    # Every span of one export shares one trace id.
    assert len({s["traceId"] for s in spans}) == 1


def test_each_part_of_the_file_carries_exactly_the_stated_fields(
    tmp_path: Path,
) -> None:
    trace = _write_trace(tmp_path / "run" / "events.jsonl")
    out = tmp_path / "run.otel.json"
    assert _export(str(trace), "--otel", str(out)) == 0
    document = json.loads(out.read_text(encoding="utf-8"))

    assert set(document) == {"resourceSpans"}
    (resource,) = document["resourceSpans"]
    assert set(resource) == {"resource", "scopeSpans"}
    assert _attrs(resource["resource"]["attributes"]) == {"service.name": "ract"}
    (scope,) = resource["scopeSpans"]
    assert set(scope) == {"scope", "spans"}
    assert scope["scope"] == {"name": "ract.trace"}
    for span in scope["spans"]:
        assert set(span) == {
            "traceId",
            "spanId",
            "name",
            "kind",
            "startTimeUnixNano",
            "endTimeUnixNano",
            "attributes",
        }
        assert len(span["spanId"]) == 16 and int(span["spanId"], 16) != 0
        assert int(span["endTimeUnixNano"]) >= int(span["startTimeUnixNano"]) > 0
    assert [s["kind"] for s in scope["spans"]] == [3, 1, 3]


def test_nothing_else_from_the_trace_is_exported(tmp_path: Path) -> None:
    trace = _write_trace(tmp_path / "run" / "events.jsonl")
    out = tmp_path / "run.otel.json"
    assert _export(str(trace), "--otel", str(out)) == 0
    text = out.read_text(encoding="utf-8")

    for recorded in (
        REQUEST_DIGEST,
        RESPONSE_DIGEST,
        BODY_DIGEST,
        CONTEXT_DIGEST,
        KEY_ID,
        BODY_REF,
        ARG_TEXT,
        PROMPT_TEXT,
        "hmac-sha256",
        "6" * 64,
        "8" * 64,
        "openai_compatible",
        "result_size_bytes",
        "latency",
    ):
        assert recorded not in text, recorded


def test_prompt_bodies_have_no_switch(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _export("--help")
    help_text = capsys.readouterr().out
    options = {
        word.rstrip(",")
        for word in help_text.split()
        if word.startswith("-") and len(word) > 1
    }
    assert options == {"-h", "--help", "--otel"}, options


def test_the_attribute_names_live_in_one_module() -> None:
    holders = sorted(
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if "gen_ai." in path.read_text(encoding="utf-8", errors="replace")
    )
    assert holders == ["trace/otel_genai.py"]


def test_the_export_opens_no_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace = _write_trace(tmp_path / "run" / "events.jsonl")

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the export opened a connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(httpx.Client, "send", refuse)

    out = tmp_path / "run.otel.json"
    assert _export(str(trace), "--otel", str(out)) == 0
    assert out.is_file()
    assert not (tmp_path / "egress.jsonl").exists()


def test_a_network_path_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = _write_trace(tmp_path / "run" / "events.jsonl")
    for target in (
        r"\\collector.example.invalid\share\run.json",
        "//collector.example.invalid/share/run.json",
    ):
        assert _export(str(trace), "--otel", target) == 2
        err = capsys.readouterr().err
        assert "network path" in err and "not written" in err


def test_a_folder_or_a_link_as_the_file_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = _write_trace(tmp_path / "run" / "events.jsonl")
    folder = tmp_path / "a-folder"
    folder.mkdir()
    assert _export(str(trace), "--otel", str(folder)) == 2
    assert "not written" in capsys.readouterr().err
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "link.json"
    try:
        link.symlink_to(real)
    except OSError:
        return  # no right to make a link here; the folder case above stands
    assert _export(str(trace), "--otel", str(link)) == 2
    assert "link" in capsys.readouterr().err
    assert real.read_text(encoding="utf-8") == "{}"


def test_a_hostile_value_is_noted_and_not_exported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = tmp_path / "run" / "events.jsonl"
    trace.parent.mkdir(parents=True)
    writer = JsonlEventWriter(trace, run_id=RUN)
    writer.emit("model.request", _request(model=123, provider="x" * 5000))
    writer.emit(
        "model.response",
        _response(
            ["stop"], {"input_tokens": "lots", "output_tokens": -4, "reported": True}
        ),
    )
    writer.emit("tool.invocation.pre", {"tool_id": {"x": 1}})
    writer.emit("tool.invocation.post", {"tool_id": {"x": 1}, "ok": True})
    writer.emit("model.response", _response("stop", {"reported": False}))
    writer.close()
    out = tmp_path / "run.otel.json"

    assert _export(str(trace), "--otel", str(out)) == 0

    spans = _spans(json.loads(out.read_text(encoding="utf-8")))
    assert [_attrs(s["attributes"]) for s in spans] == [
        {"gen_ai.operation.name": "chat"},
        {"gen_ai.operation.name": "execute_tool"},
    ]
    err = capsys.readouterr().err
    assert "not exported" in err
    for said in (
        "model",
        "provider",
        "finish_reason",
        "input_tokens",
        "output_tokens",
        "tool_id",
        "a reply with no request",
    ):
        assert said in err, said
    assert "Traceback" not in err


def test_a_broken_chain_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = _write_trace(tmp_path / "run" / "events.jsonl")
    lines = trace.read_bytes().splitlines(keepends=True)
    lines[2] = lines[2].replace(b"fake-coder", b"fake-codex")
    trace.write_bytes(b"".join(lines))
    out = tmp_path / "run.otel.json"

    assert _export(str(trace), "--otel", str(out)) == 2
    assert "trace unreadable" in capsys.readouterr().err
    assert not out.exists()


def test_an_empty_trace_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = tmp_path / "run" / "events.jsonl"
    trace.parent.mkdir(parents=True)
    trace.write_bytes(b"")
    out = tmp_path / "run.otel.json"

    assert _export(str(trace), "--otel", str(out)) == 1
    assert "holds no event" in capsys.readouterr().err
    assert not out.exists()


# ---------------------------------------------------------------------------
# The OTLP mirror
# ---------------------------------------------------------------------------


def _events(tmp_path: Path) -> list[Any]:
    from ract.trace.writer import EventReader

    return EventReader.read_all_events(_write_trace(tmp_path / "m" / "events.jsonl"))


def _decode(body: bytes) -> list[dict[str, Any]]:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    request = ExportTraceServiceRequest()
    request.ParseFromString(body)
    found: list[dict[str, Any]] = []
    for resource in request.resource_spans:
        for scope in resource.scope_spans:
            for span in scope.spans:
                attrs: dict[str, Any] = {}
                for kv in span.attributes:
                    which = kv.value.WhichOneof("value")
                    if which == "array_value":
                        attrs[kv.key] = [
                            v.string_value for v in kv.value.array_value.values
                        ]
                    else:
                        attrs[kv.key] = getattr(kv.value, which)
                found.append(attrs)
    return found


def _ledger(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "egress.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_event_to_span_attributes_holds_only_named_fields(tmp_path: Path) -> None:
    from ract.trace import otel_genai
    from ract.trace.otel import event_to_span_attributes

    for event in _events(tmp_path):
        attrs = event_to_span_attributes(event)
        assert set(attrs) <= otel_genai.ATTRIBUTE_NAMES, (event.kind, attrs)


def test_the_mirror_sends_through_the_egress_ledger(tmp_path: Path) -> None:
    from ract.trace.otel import OtlpExporter

    bodies: list[bytes] = []

    def collector(request: httpx.Request) -> httpx.Response:
        assert request.headers["content-type"] == "application/x-protobuf"
        bodies.append(request.content)
        return httpx.Response(200)

    exporter = OtlpExporter(
        "http://127.0.0.1:4318/v1/traces", transport=httpx.MockTransport(collector)
    )
    exporter.install()
    for event in _events(tmp_path):
        exporter.mirror(event)
    assert exporter.shutdown() is True

    sent = [attrs for body in bodies for attrs in _decode(body)]
    assert sent == [CHAT_ONE, TOOL_ONE, CHAT_TWO]
    records = _ledger(tmp_path)
    assert records and {r["kind"] for r in records} == {"otel"}
    assert {r["host"] for r in records} == {"127.0.0.1"}


def test_a_remote_endpoint_under_the_offline_switch_is_refused_and_noted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ract.trace.otel import OtlpExporter

    monkeypatch.setenv("RACT_NO_NETWORK", "1")

    def collector(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a refused request reached the collector")

    exporter = OtlpExporter(
        "https://collector.example.invalid/v1/traces",
        transport=httpx.MockTransport(collector),
    )
    exporter.install()
    for event in _events(tmp_path):
        exporter.mirror(event)
    exporter.shutdown()

    err = capsys.readouterr().err
    assert "OpenTelemetry export" in err and "not delivered" in err
    assert "--no-network" in err or "RACT_NO_NETWORK" in err
    statuses = {r["status"] for r in _ledger(tmp_path)}
    assert statuses == {"refused_no_network"}


def test_a_failing_collector_is_noted_once_per_send_and_never_retried(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.trace.otel import OtlpExporter

    calls: list[int] = []

    def collector(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503)

    exporter = OtlpExporter(
        "http://127.0.0.1:4318/v1/traces", transport=httpx.MockTransport(collector)
    )
    exporter.install()
    events = _events(tmp_path)
    for event in events:
        exporter.mirror(event)  # never raises: the run carries on
    exporter.shutdown()

    err = capsys.readouterr().err
    assert "answered 503" in err and "not delivered" in err
    assert err.count("not delivered") == len(calls)
    assert {r["status"] for r in _ledger(tmp_path)} == {503}


def test_failure_text_is_masked_before_it_is_cut(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.trace.otel import OtlpExporter

    secret = "AKIA" + "QWERTYUIOPASDFGH"
    # The key at every offset from 100 to 400, so whatever the length of
    # the words before it, one copy straddles the cut.
    text = "x" * 100 + "".join(f" {secret} " + "y" * k for k in range(1, 20))

    def collector(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(text)

    exporter = OtlpExporter(
        "http://127.0.0.1:4318/v1/traces", transport=httpx.MockTransport(collector)
    )
    exporter.install()
    for event in _events(tmp_path):
        exporter.mirror(event)
    exporter.shutdown()

    err = capsys.readouterr().err
    assert "not delivered" in err
    assert "AKIA" not in err


def test_a_mirror_that_cannot_make_a_span_notes_it_and_carries_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.trace.otel import OtlpExporter

    exporter = OtlpExporter(
        "http://127.0.0.1:4318/v1/traces",
        transport=httpx.MockTransport(lambda r: httpx.Response(200)),
    )
    exporter.install()

    class Broken:
        def start_span(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("span store full")

    exporter._tracer = Broken()
    for event in _events(tmp_path):
        exporter.mirror(event)
    exporter.shutdown()
    err = capsys.readouterr().err
    assert "OpenTelemetry export" in err and "span store full" in err


@pytest.mark.parametrize(
    "endpoint", ["", "ftp://127.0.0.1/v1/traces", "not a url", "http:///v1/traces"]
)
def test_an_endpoint_that_is_not_an_http_url_is_refused(endpoint: str) -> None:
    from ract.trace.otel import OtlpEndpointRefused, OtlpExporter

    with pytest.raises(OtlpEndpointRefused):
        OtlpExporter(endpoint)


def test_a_mapped_network_drive_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ract.trace import otel

    trace = _write_trace(tmp_path / "run" / "events.jsonl")
    monkeypatch.setattr(otel, "_drive_is_remote", lambda drive: True)
    out = tmp_path / "run.otel.json"
    assert _export(str(trace), "--otel", str(out)) == 2
    assert "network path" in capsys.readouterr().err
    assert not out.exists()


def test_the_mirror_scans_attribute_values_before_sending(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.trace.otel import OtlpExporter
    from ract.trace.writer import EventReader

    secret = "AKIA" + "QWERTYUIOPASDFGH"
    trace = tmp_path / "s" / "events.jsonl"
    trace.parent.mkdir(parents=True)
    writer = JsonlEventWriter(trace, run_id=RUN)
    writer.emit("model.request", _request(model=f"model {secret}"))
    writer.emit("model.response", _response("stop", {"reported": False}))
    writer.close()
    bodies: list[bytes] = []

    def collector(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        return httpx.Response(200)

    exporter = OtlpExporter(
        "http://127.0.0.1:4318/v1/traces", transport=httpx.MockTransport(collector)
    )
    exporter.install()
    for event in EventReader.read_all_events(trace):
        exporter.mirror(event)
    assert exporter.shutdown() is True
    assert bodies and all(secret.encode() not in body for body in bodies)
    assert "a secret-shaped value was redacted" in capsys.readouterr().err


def test_the_mirror_sends_no_sdk_default_resource_and_leaves_the_global_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opentelemetry import trace as otel_trace
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    from ract.trace.otel import OtlpExporter

    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "leak=from-the-environment")
    before = otel_trace.get_tracer_provider()
    bodies: list[bytes] = []

    def collector(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        return httpx.Response(200)

    exporter = OtlpExporter(
        "http://127.0.0.1:4318/v1/traces", transport=httpx.MockTransport(collector)
    )
    exporter.install()
    for event in _events(tmp_path):
        exporter.mirror(event)
    exporter.shutdown()

    assert otel_trace.get_tracer_provider() is before
    for body in bodies:
        request = ExportTraceServiceRequest()
        request.ParseFromString(body)
        for resource in request.resource_spans:
            keys = {kv.key for kv in resource.resource.attributes}
            assert keys == {"service.name"}
            assert [s.scope.name for s in resource.scope_spans] == ["ract.trace"]


def test_nothing_in_ract_installs_the_mirror() -> None:
    import ast

    wanted = {"OtlpExporter", "install_otlp_exporter", "add_mirror"}
    calls: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            if name in wanted:
                calls.append(f"{path.relative_to(SRC).as_posix()}:{name}")
    # Only the factory in otel.py makes one; nothing installs a mirror sink.
    assert calls == ["trace/otel.py:OtlpExporter"], calls


def test_install_otlp_exporter_without_an_endpoint_installs_nothing() -> None:
    from ract.trace.otel import install_otlp_exporter

    assert install_otlp_exporter(None) is None
    assert install_otlp_exporter("") is None


# ---------------------------------------------------------------------------
# Round 2: the target file, scans, cleaning, cut traces, ids, shutdown
# ---------------------------------------------------------------------------


def test_the_trace_itself_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = _write_trace(tmp_path / "t1" / "events.jsonl")
    before = trace.read_bytes()

    assert _export(str(trace), "--otel", str(trace)) == 2

    assert trace.read_bytes() == before
    assert "the trace being read" in capsys.readouterr().err


@pytest.mark.parametrize("where", ["runs root", "state", "config", "workspace"])
def test_a_target_inside_a_protected_folder_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    where: str,
) -> None:
    import os

    trace = _write_trace(tmp_path / "t1" / "events.jsonl")
    if where == "runs root":
        folder = tmp_path / "evals" / "runs" / "some-run"
    elif where == "state":
        state = "LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME"
        folder = Path(os.environ[state]) / "ract" / "exports"
    elif where == "config":
        config = "APPDATA" if os.name == "nt" else "XDG_CONFIG_HOME"
        folder = Path(os.environ[config]) / "ract"
    else:
        workspace = tmp_path / "ws"
        (workspace / "src").mkdir(parents=True)
        (workspace / "ract.yaml").write_text("{}\n", encoding="utf-8")
        monkeypatch.chdir(workspace)
        folder = workspace / "src"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "run.otel.json"

    assert _export(str(trace), "--otel", str(out)) == 2

    assert not out.exists()
    assert "is inside the" in _said(capsys)


def test_a_protected_folder_in_another_case_is_refused_on_a_disk_that_ignores_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # macOS: the disk ignores case, but resolve() keeps the case it is given
    # and normcase() changes nothing, so STATE and state read as two folders
    # while they are one. Here the disk ignores case (Windows, or macOS) and
    # the two macOS behaviours are put in place.
    import os
    import pathlib

    probe = tmp_path / "casecheck"
    probe.mkdir()
    if not (tmp_path / "CASECHECK").exists():
        pytest.skip("this disk tells case apart, so STATE is another folder")
    from ract.trace import otel

    state = tmp_path / "state"
    (state / "ract" / "exports").mkdir(parents=True)
    out = tmp_path / "STATE" / "ract" / "exports" / "run.otel.json"
    monkeypatch.setattr(
        pathlib.Path,
        "resolve",
        lambda self, strict=False: pathlib.Path(os.path.abspath(self)),
    )
    monkeypatch.setattr(os.path, "normcase", lambda text: text)
    try:
        otel.check_local_target(
            str(out), protected=[("user state folder", state / "ract")]
        )
    except otel.ExportRefused as exc:
        refusal = str(exc)
    else:
        refusal = ""
    monkeypatch.undo()

    assert "is inside the user state folder" in refusal
    assert not (state / "ract" / "exports" / "run.otel.json").exists()


@pytest.mark.parametrize(
    "spelling", ["target through the link", "folder through the link"]
)
def test_a_protected_folder_reached_through_a_link_is_refused_in_both_spellings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    spelling: str,
) -> None:
    # macOS: /var is a link to /private/var, so a temporary folder has two
    # spellings. The state folder named one way and the target the other way
    # are still the same folder, and the target is refused.
    import os

    trace = _write_trace(tmp_path / "t1" / "events.jsonl")
    (tmp_path / "private" / "state").mkdir(parents=True)
    _link_folder(tmp_path / "private", tmp_path / "var")
    real = tmp_path / "private" / "state"
    linked = tmp_path / "var" / "state"
    variable = "LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME"
    if spelling == "target through the link":
        monkeypatch.setenv(variable, str(real))
        folder = linked / "ract" / "exports"
    else:
        monkeypatch.setenv(variable, str(linked))
        folder = real / "ract" / "exports"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "run.otel.json"

    assert _export(str(trace), "--otel", str(out)) == 2

    assert not out.exists()
    assert not (real / "ract" / "exports" / "run.otel.json").exists()
    assert "is inside the" in _said(capsys)


def test_an_existing_file_is_refused_and_kept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = _write_trace(tmp_path / "t1" / "events.jsonl")
    out = tmp_path / "old.otel.json"
    out.write_text("keep me", encoding="utf-8")

    assert _export(str(trace), "--otel", str(out)) == 2

    assert out.read_text(encoding="utf-8") == "keep me"
    err = capsys.readouterr().err
    assert "already exists" in err and "remove it first" in err


def test_a_missing_parent_folder_is_refused_not_made(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = _write_trace(tmp_path / "t1" / "events.jsonl")
    out = tmp_path / "no-such-folder" / "run.otel.json"

    assert _export(str(trace), "--otel", str(out)) == 2

    assert not out.parent.exists()
    assert "does not exist" in capsys.readouterr().err


def test_the_file_export_scans_for_secrets_and_names_each(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "AKIA" + "QWERTYUIOPASDFGH"
    trace = tmp_path / "t1" / "events.jsonl"
    trace.parent.mkdir(parents=True)
    writer = JsonlEventWriter(trace, run_id=RUN)
    writer.emit("model.request", _request(model=f"model {secret}"))
    writer.emit("model.response", _response("stop", {"reported": False}))
    writer.emit("run.completed", {})
    writer.close()
    out = tmp_path / "run.otel.json"

    assert _export(str(trace), "--otel", str(out)) == 0

    assert secret not in out.read_text(encoding="utf-8")
    err = capsys.readouterr().err
    assert "a secret-shaped value was redacted (AWS access key id)" in err


def _no_control(text: str) -> bool:
    return not any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in text)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    return []


def _control_trace(path: Path) -> Path:
    path.parent.mkdir(parents=True)
    writer = JsonlEventWriter(path, run_id=RUN)
    writer.emit(
        "model.request",
        _request(model="fake\x1b[31mcoder\x85", provider="lo\x00cal\x9b"),
    )
    writer.emit("model.response", _response("st\x1bop", {"reported": False}))
    writer.emit("tool.invocation.pre", {"tool_id": "rea\x07d\x1b"})
    writer.emit("tool.invocation.post", {"tool_id": "rea\x07d\x1b", "ok": True})
    writer.emit("run.completed", {})
    writer.close()
    return path


def test_no_control_character_survives_in_the_file(tmp_path: Path) -> None:
    trace = _control_trace(tmp_path / "t1" / "events.jsonl")
    out = tmp_path / "run.otel.json"

    assert _export(str(trace), "--otel", str(out)) == 0

    document = json.loads(out.read_text(encoding="utf-8"))
    texts = _strings(document)
    assert any("fake" in t for t in texts)
    assert all(_no_control(t) for t in texts), [t for t in texts if not _no_control(t)]


def test_no_control_character_survives_in_the_mirror(tmp_path: Path) -> None:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    from ract.trace.otel import OtlpExporter
    from ract.trace.writer import EventReader

    trace = _control_trace(tmp_path / "t1" / "events.jsonl")
    bodies: list[bytes] = []

    def collector(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        return httpx.Response(200)

    exporter = OtlpExporter(
        "http://127.0.0.1:4318/v1/traces", transport=httpx.MockTransport(collector)
    )
    exporter.install()
    for event in EventReader.read_all_events(trace):
        exporter.mirror(event)
    assert exporter.shutdown() is True
    names: list[str] = []
    for body in bodies:
        request = ExportTraceServiceRequest()
        request.ParseFromString(body)
        for resource in request.resource_spans:
            for scope in resource.scope_spans:
                for span in scope.spans:
                    names.append(span.name)
    sent = [s for body in bodies for attrs in _decode(body) for s in _strings(attrs)]
    assert names and sent
    assert all(_no_control(t) for t in names + sent)


def test_a_trace_without_a_run_end_is_said_to_be_maybe_cut(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    whole = _write_trace(tmp_path / "t1" / "events.jsonl")
    assert _export(str(whole), "--otel", str(tmp_path / "a.json")) == 0
    phrase = "the trace ends without a run end event; it may be cut"
    assert phrase not in capsys.readouterr().err

    cut = tmp_path / "t2" / "events.jsonl"
    cut.parent.mkdir()
    lines = whole.read_bytes().splitlines(keepends=True)
    cut.write_bytes(b"".join(lines[:-1]))
    assert _export(str(cut), "--otel", str(tmp_path / "b.json")) == 0
    assert phrase in capsys.readouterr().err


def test_a_dropped_torn_tail_is_one_of_the_notes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = _write_trace(tmp_path / "t1" / "events.jsonl")
    with trace.open("ab") as handle:
        handle.write(b'{"kind": "model.req')
    out = tmp_path / "run.otel.json"

    assert _export(str(trace), "--otel", str(out)) == 0

    err = capsys.readouterr().err
    assert "[ract] not exported (1): a torn last line was dropped" in err


@pytest.mark.parametrize(
    ("target", "reason"),
    [
        ("\\\\?\\C:\\temp\\run.json", "device or long path"),
        ("\\\\.\\pipe\\run", "device or long path"),
        ("//?/C:/temp/run.json", "device or long path"),
        ("run\x00.json", "NUL character"),
        ("CON", "reserved device name"),
        ("nul.json", "reserved device name"),
        ("COM1.otel.json", "reserved device name"),
        ("lpt9.txt", "reserved device name"),
        ("aux", "reserved device name"),
        ("CONIN$", "reserved device name"),
        ("conout$.json", "reserved device name"),
        ("ROOT-RELATIVE", "relative to"),
        ("DRIVE-RELATIVE", "relative to"),
    ],
)
def test_special_paths_have_their_own_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], target: str, reason: str
) -> None:
    trace = _write_trace(tmp_path / "t1" / "events.jsonl")
    # Both forms point into this test's own folder, so nothing outside it
    # could be written even by a build that did not refuse them.
    drive = tmp_path.drive or "C:"
    if target == "ROOT-RELATIVE":
        target = "\\" + str(tmp_path)[len(drive) :].lstrip("\\/") + "\\run.json"
    elif target == "DRIVE-RELATIVE":
        target = f"{drive}run.json"

    assert _export(str(trace), "--otel", target) == 2

    err = capsys.readouterr().err
    assert reason in err, err
    assert "network path" not in err


@pytest.mark.parametrize("case", ["trace", "existing file", "folder", "state folder"])
def test_a_colon_after_the_drive_names_a_data_stream_and_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    import os

    trace = _write_trace(tmp_path / "t1" / "events.jsonl")
    trace_bytes = trace.read_bytes()
    if case == "trace":
        base = trace
    elif case == "existing file":
        base = tmp_path / "keep.txt"
        base.write_text("keep", encoding="utf-8")
    elif case == "folder":
        base = tmp_path / "a-folder"
        base.mkdir()
    else:
        state = "LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME"
        base = Path(os.environ[state]) / "ract"
        base.mkdir(parents=True, exist_ok=True)
    target = f"{base}:otel"

    assert _export(str(trace), "--otel", target) == 2

    assert "names a data stream" in _said(capsys)
    assert not os.path.exists(target)
    assert trace.read_bytes() == trace_bytes
    if case == "existing file":
        assert base.read_text(encoding="utf-8") == "keep"


def test_the_trace_id_is_random_per_export(tmp_path: Path) -> None:
    trace = _write_trace(tmp_path / "t1" / "events.jsonl")
    ids = []
    for name in ("a.json", "b.json"):
        out = tmp_path / name
        assert _export(str(trace), "--otel", str(out)) == 0
        (trace_id,) = {
            s["traceId"] for s in _spans(json.loads(out.read_text(encoding="utf-8")))
        }
        ids.append(trace_id)
    assert ids[0] != ids[1]
    assert RUN.hex() not in ids
    assert all(len(i) == 32 and int(i, 16) != 0 for i in ids)


def test_shutdown_counts_delivered_spans_and_fails_on_a_failed_send(
    tmp_path: Path,
) -> None:
    from ract.trace.otel import OtlpExporter

    for status, delivered, ok in ((200, 3, True), (503, 0, False)):
        exporter = OtlpExporter(
            "http://127.0.0.1:4318/v1/traces",
            transport=httpx.MockTransport(lambda r, s=status: httpx.Response(s)),
        )
        exporter.install()
        for event in _events(tmp_path / str(status)):
            exporter.mirror(event)
        assert exporter.shutdown() is ok
        assert exporter.delivered == delivered


def test_shutdown_fails_when_a_send_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.trace.otel import OtlpExporter

    monkeypatch.setenv("RACT_NO_NETWORK", "1")
    exporter = OtlpExporter(
        "https://collector.example.invalid/v1/traces",
        transport=httpx.MockTransport(lambda r: httpx.Response(200)),
    )
    exporter.install()
    for event in _events(tmp_path):
        exporter.mirror(event)
    assert exporter.shutdown() is False
    assert exporter.delivered == 0
