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


# The two runs the compare screen's goldens describe (V7-15), filed under
# ``evals/runs/<label>/events.jsonl``. "pass": every check passes except
# retrieval (the run asked for none). "digest_fail": as "pass" in shape, with
# two steps, a retry, a refused tool call and a T5 budget halt, and the kept
# body of request 3 changed after the run, so the request digests check fails.
COMPARE_PROFILES = ("pass", "digest_fail")
_T0 = 1_700_000_000 * 10**9
_SECOND = 10**9


def _keep(run_hex: str, text: str) -> str:
    """Keep *text* as a request body in the body store; return its digest.

    A plain SHA-256 digest, the form a log written before keyed digests
    records, so the check needs no project key.
    """
    import hashlib
    import json

    from ract.trace.model_record import BODY_SCHEMA
    from ract.trace.run_trace import prompts_root

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    folder = prompts_root() / run_hex
    folder.mkdir(parents=True, exist_ok=True)
    record = {
        "schema": BODY_SCHEMA,
        "request_digest": digest,
        "redacted": False,
        "body": text,
    }
    (folder / f"{digest}.json").write_text(json.dumps(record), encoding="utf-8")
    return digest


def build_compare_run(
    root: Path, label: str, profile: str = "pass", *, run_hex: str | None = None
) -> Path:
    """Write one compare sample run under *root*; return its events file.

    The trace is written by the real writer; the kept bodies go to the body
    store in the state folder the caller has pointed at a temporary folder.
    """
    from ract.trace.writer import JsonlEventWriter

    if profile not in COMPARE_PROFILES:
        raise ValueError(f"unknown compare profile {profile!r}")
    run_hex = run_hex or (label.encode("utf-8").hex() * 4)[:32].ljust(32, "0")
    path = root / "evals" / "runs" / label / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(run_hex))
    clock = iter(range(_T0, _T0 + 10_000 * _SECOND, _SECOND // 10))

    def emit(kind: str, payload: dict[str, Any], **kw: Any) -> None:
        writer.emit(kind, payload, timestamp_ns=next(clock), **kw)  # type: ignore[arg-type]

    def request(purpose: str, attempt: int, text: str, usage: tuple[int, int]) -> str:
        digest = _keep(run_hex, text)
        emit(
            "model.request",
            {
                "purpose": purpose,
                "request_digest": digest,
                "attempt": attempt,
                "body_kept": True,
                "body_ref": f"{digest}.json",
            },
        )
        emit(
            "model.response",
            {"usage": {"input_tokens": usage[0], "output_tokens": usage[1]}},
        )
        return digest

    def tools(count: int) -> None:
        for index in range(count):
            tool = "fs.write" if index % 2 == 0 else "run.tests"
            emit("tool.invocation.pre", {"tool_id": tool, "args_repr": "{}"})
            emit("tool.invocation.post", {"tool_id": tool, "ok": True})

    step_1, step_2 = bytes.fromhex("11" * 16), bytes.fromhex("22" * 16)
    emit("run.started", {"intent": "add a test"})
    emit("step.started", {}, step_id=step_1)
    if profile == "pass":
        request("plan", 1, '{"messages": ["plan the test"]}', (1000, 40))
        request("edit", 1, '{"messages": ["write the test"]}', (120, 50))
        tools(3)
        emit(
            "rootknot.verified", {"workspace_path": "a.py", "artifact_digest": "b" * 64}
        )
        emit("step.committed", {}, step_id=step_1)
        writer.emit(
            "run.completed", {"reason": "done"}, timestamp_ns=_T0 + 41 * _SECOND
        )
        writer.close()
        return path
    request("plan", 1, '{"messages": ["plan the test"]}', (1204, 88))
    emit("step.committed", {}, step_id=step_1)
    emit("step.started", {}, step_id=step_2)
    request("edit", 1, '{"messages": ["write the test"]}', (735, 105))
    third = request("edit", 2, '{"messages": ["write the test again"]}', (735, 105))
    tools(4)
    emit(
        "tool.invocation.refused",
        {
            "tool_id": "run.shell",
            "gate": "policy",
            "reason": "not allowed",
            "details": {},
        },
    )
    emit("rootknot.verified", {"workspace_path": "a.py", "artifact_digest": "b" * 64})
    emit("step.rolled_back", {"reason": "failed"}, step_id=step_2)
    writer.emit(
        "run.aborted",
        {
            "termination_cause": "T5 budget",
            "detail": "the time limit ran out",
            "exit": 4,
        },
        timestamp_ns=_T0 + 118 * _SECOND,
    )
    writer.close()
    _change_kept_body(run_hex, third)
    return path


def _change_kept_body(run_hex: str, digest: str) -> None:
    """Change a kept body after the run, so it no longer matches its digest."""
    import json

    from ract.trace.run_trace import prompts_root

    body = prompts_root() / run_hex / f"{digest}.json"
    record = json.loads(body.read_text(encoding="utf-8"))
    record["body"] = record["body"] + " "
    body.write_text(json.dumps(record), encoding="utf-8")


def kept_body_files(run_id_hex: str = RUN_ID) -> list[Path]:
    """The kept request body files of a run in the user state folder (for tamper tests).

    Kept replies (``<event id>.reply.json``) sit beside them and are not listed.
    """
    from ract.trace.run_trace import prompts_root  # noqa: PLC0415

    folder = prompts_root() / run_id_hex
    if not folder.is_dir():
        return []
    return sorted(
        p for p in folder.glob("*.json") if not p.name.endswith(".reply.json")
    )
