"""Sample run traces for the replay checklist tests (V7-14).

Each sample run is written through the real trace writer (``run_trace``),
the real model record (``record_request`` / ``record_response``, which keeps
the request body in the body store when the run asks for it) and the real
retrieval, gate and rootknot emitters' payload shapes. The state folder is the
caller's: tests point LOCALAPPDATA and XDG_STATE_HOME at a temporary folder
before calling these, so no run is written to a real user state folder.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ract.trace import sink
from ract.trace.model_record import record_request, record_response
from ract.trace.run_trace import run_trace, trace_path

RUN_ID = "0123456789abcdef0123456789abcdef"
STEP_ID = bytes.fromhex("00112233445566778899aabbccddeeff")

# The profiles the tests use.
#   "full": every check has something to check (retrieval, model requests with a
#           kept body, one tool execution behind its gate decision, a rootknot).
#   "no_retrieval": as "full", but the run never asked for retrieval.
#   "old": a log written before the model record existed (no model, tool or
#          retrieval events), with only the run and step events.
#   "unfinished": as "full", but the run has no end event.
#   "no_cause": as "full", but the end event gives no cause.
PROFILES = ("full", "no_retrieval", "old", "unfinished", "no_cause")


def build_sample_run(
    repo_root: Path,
    profile: str = "full",
    *,
    extra: Sequence[tuple[str, dict[str, Any]]] = (),
    end: dict[str, Any] | None = None,
) -> Path:
    """Write one sample run under *repo_root* and return its events file.

    *extra* events (kind, payload) are written after the profile's own and
    before the step is committed. *end*, when given, is the payload of the
    ``run.completed`` event in place of the profile's.
    """
    if profile not in PROFILES:
        raise ValueError(f"unknown sample profile {profile!r}")
    body = b'{"messages": [{"role": "user", "content": "rename the file"}]}'
    with run_trace(repo_root, RUN_ID, keep_prompts=True) as writer:
        sink.emit("run.started", {"reason": "sample"})
        sink.emit("step.started", {"parent_snapshot": "a" * 40}, step_id=STEP_ID)
        if profile == "full":
            # retrieve() records the request, then its outcome.
            sink.emit(
                "retrieval.requested",
                {"call_id": "c1", "budget": 100},
                step_id=STEP_ID,
            )
            sink.emit(
                "retrieval.satisfied",
                {"call_id": "c1", "step_id": STEP_ID.hex()},
                step_id=STEP_ID,
            )
        if profile != "old":
            record_request(
                provider="sample",
                model="sample-model",
                adapter="sample",
                body=body,
                messages=[{"role": "user", "content": "rename the file"}],
            )
            record_response(b'{"choices": []}', {"choices": []})
        if profile == "full":
            sink.emit(
                "tool.invocation.pre",
                {"tool_id": "fs.rename", "step_id": STEP_ID.hex()},
                step_id=STEP_ID,
            )
            sink.emit(
                "tool.invocation.post",
                {"tool_id": "fs.rename", "ok": True, "latency_ms": 3},
                step_id=STEP_ID,
            )
            sink.emit(
                "rootknot.verified",
                {"workspace_path": "a.txt", "artifact_digest": "b" * 64},
            )
        for kind, payload in extra:
            sink.emit(kind, payload, step_id=STEP_ID)  # type: ignore[arg-type]
        sink.emit(
            "step.committed", {"parent_snapshot_after": "c" * 40}, step_id=STEP_ID
        )
        if profile == "unfinished":
            pass
        elif end is not None:
            sink.emit("run.completed", end)
        elif profile == "no_cause":
            sink.emit("run.completed", {})
        else:
            sink.emit("run.completed", {"reason": "done"})
    assert writer.failure is None
    return trace_path(repo_root, RUN_ID)


def kept_body_files(run_id_hex: str = RUN_ID) -> list[Path]:
    """The kept body files of a run in the user state folder (for tamper tests)."""
    from ract.trace.run_trace import prompts_root  # noqa: PLC0415

    folder = prompts_root() / run_id_hex
    return sorted(folder.glob("*.json")) if folder.is_dir() else []
