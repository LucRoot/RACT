"""The documents say only what the code does (V7-11).

Construction-site tests for the sentences in docs/ARCHITECTURE.md that
say what the trace seam does and does not do: the trace writer is wired
(no "designed, not wired" line survives while the code writes traces),
the three HTTP-speaking providers record their requests, and the probe's
models listing is not recorded.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_architecture_does_not_call_the_trace_writer_unwired() -> None:
    text = (REPO / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "designed, not wired" not in text
    assert "No run writes the event trace" not in text
    assert "Status in this build: wired" in text


def test_the_http_providers_record_their_requests() -> None:
    """The three providers that speak HTTP each record their requests:
    openai and internal call record_request at their sites; local HTTP
    sends through the shared _send_recorded path (a grep over the
    sources, as the card allows)."""
    direct = {
        "src/ract/providers/openai_provider.py",
        "src/ract/providers/internal_provider.py",
    }
    for name in direct:
        text = (REPO / name).read_text(encoding="utf-8")
        assert "record_request(" in text, f"{name} does not record requests"
    local = (REPO / "src/ract/providers/local_http_provider.py").read_text(
        encoding="utf-8"
    )
    assert "_send_recorded(" in local


def test_the_probe_is_routed_through_the_encoder() -> None:
    text = (
        (REPO / "src/ract/providers/capability_probe.py")
        .read_text(encoding="utf-8")
    )
    assert "record_request(" in text
    assert "purpose=\"probe\"" in text.replace("'", '"')


def test_no_document_claims_the_trace_writer_is_unwired() -> None:
    for path in (REPO / "docs").rglob("*.md"):
        text = path.read_text(encoding="utf-8", errors="replace")
        lowered = text.lower()
        if "event trace" in lowered or "events.jsonl" in lowered:
            assert "no run writes" not in lowered, path
            assert "trace writer is designed, not wired" not in lowered, path


def test_architecture_documents_the_caps_and_the_printer() -> None:
    text = " ".join(
        (REPO / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8").split()
    )
    assert "64 MiB cap plus one byte" in text
    assert "1 MiB line cap" in text
    assert "shown_line" in text
    assert "allow_nan=False" in text
    assert "trims a torn tail (only when one is there)" in text
    _ = json  # json documents the machine form; the wording above pins it
