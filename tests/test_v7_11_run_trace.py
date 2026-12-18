"""V7-11 slice: one trace writer per real run (ADR-0051 D1, D2, D6).

The writer lives in the user state folder, redacts every payload string,
stops at the size cap and on a failed write, and is cleared at run close.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ract import redaction
from ract.trace import run_trace, sink
from ract.trace.writer import EventReader, JsonlEventWriter

RUN = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    sink.clear_writer()
    yield
    sink.clear_writer()
    redaction.clear_known()


def test_the_trace_lives_in_the_state_folder_not_the_workspace(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    path = run_trace.trace_path(repo, RUN)
    assert path.name == "events.jsonl" and path.parent.name == RUN
    assert (tmp_path / "state") in path.parents
    assert repo not in path.parents


def test_a_run_id_that_is_not_32_hex_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="32 lowercase hex"):
        run_trace.trace_path(tmp_path, "../escape")


def test_the_writer_is_registered_for_the_run_and_cleared_after(tmp_path: Path) -> None:
    with run_trace.run_trace(tmp_path, RUN) as writer:
        assert sink.current_writer() is writer
        sink.emit("prompt.sent", {"provider": "fake", "chars": 3})
    assert not sink.has_writer()
    events = EventReader.read_all_events(writer.path)
    assert [event.kind for event in events] == ["prompt.sent"]


def test_every_payload_string_is_redacted_before_it_is_written(tmp_path: Path) -> None:
    key = "throwaway-" + "k" * 30
    redaction.register_known(key)
    shaped = "sk-" + "a" * 40
    with run_trace.run_trace(tmp_path, RUN) as writer:
        sink.emit("prompt.sent", {"note": f"key {key}", "nested": {"s": shaped}})
    text = writer.path.read_text(encoding="utf-8")
    assert key not in text and shaped not in text


def test_the_size_cap_stops_the_run_and_keeps_the_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_trace, "TRACE_MAX_BYTES", 600)
    # The failed trace also ends the run when it closes (D6).
    with (
        pytest.raises(run_trace.TraceUnavailable),
        run_trace.run_trace(tmp_path, RUN) as writer,
    ):
        sink.emit("prompt.sent", {"n": 1})
        with pytest.raises(run_trace.TraceWriteError, match="trace size cap reached"):
            for n in range(50):
                sink.emit("prompt.sent", {"n": n, "pad": "x" * 100})
        with pytest.raises(run_trace.TraceUnavailable, match="trace size cap reached"):
            run_trace.require_trace()
        assert writer.path.stat().st_size <= 600
    assert writer.path.is_file()
    assert EventReader.verify(writer.path)[0]


def test_a_write_that_fails_stops_the_run_and_names_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(self: JsonlEventWriter, event: object) -> None:
        raise OSError(28, "No space left on device")

    # The failed trace also ends the run when it closes (D6).
    with (
        pytest.raises(run_trace.TraceUnavailable),
        run_trace.run_trace(tmp_path, RUN) as writer,
    ):
        monkeypatch.setattr(JsonlEventWriter, "_write_line", full)
        with pytest.raises(run_trace.TraceWriteError, match="cannot be written to"):
            sink.emit("prompt.sent", {"n": 1})
        with pytest.raises(
            run_trace.TraceUnavailable,
            match=str(writer.path.parent).replace("\\", "\\\\"),
        ):
            run_trace.require_trace()


def test_a_trace_folder_that_cannot_be_created_refuses_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocker = tmp_path / "state_file"
    blocker.write_text("not a folder", encoding="utf-8")
    monkeypatch.setattr(run_trace, "runs_root", lambda: blocker / "runs")
    ran = []
    with pytest.raises(run_trace.TraceUnavailable, match="Nothing was run"):
        with run_trace.run_trace(tmp_path, RUN):
            ran.append(True)
    assert ran == [] and not sink.has_writer()


def test_a_nested_run_writes_to_the_outer_runs_trace(tmp_path: Path) -> None:
    with run_trace.run_trace(tmp_path, RUN) as outer:
        with run_trace.run_trace(tmp_path, "f" * 32) as inner:
            assert inner is outer
        assert sink.current_writer() is outer


def test_require_trace_is_quiet_without_a_failure(tmp_path: Path) -> None:
    run_trace.require_trace()
    with run_trace.run_trace(tmp_path, RUN):
        run_trace.require_trace()


def test_the_cap_constant_is_64_mib() -> None:
    assert run_trace.TRACE_MAX_BYTES == 64 * 1024 * 1024


def test_nothing_deletes_a_trace(tmp_path: Path) -> None:
    """The one delete in the runs folder (a finished run's checkpoint) leaves the trace."""
    from ract import run_checkpoint as rc
    from ract import undo_backup
    from tests.security.test_run_checkpoint import PLAN

    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    name = "run-20261107T100000Z-abc123"
    with run_trace.run_trace(ws, run_trace.trace_id_for(name)) as writer:
        sink.emit("prompt.sent", {"n": 1})
    checkpoint = rc.RunCheckpoint(ws, name, "make util")
    with undo_backup.turn(ws), rc.recording(checkpoint):
        checkpoint.plan_ready(PLAN)
        for n in range(1, len(PLAN.steps) + 1):
            rc.step_started(n)
            rc.step_finished(n)
    assert checkpoint.path.parent == writer.path.parent.parent
    checkpoint.complete()
    assert not checkpoint.path.exists()
    with run_trace.run_trace(ws, run_trace.trace_id_for(name)):
        sink.emit("prompt.sent", {"n": 2})
    assert len(EventReader.read_all_events(writer.path)) == 2
    assert os.path.getsize(writer.path) > 0


def test_a_real_run_opens_its_trace_in_the_state_folder(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    from ract.ract_runner import run_ract
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    assert not sink.has_writer()
    # The run's folder is made at entry; its events.jsonl appears with the first event
    # (the model request events of a later slice).
    runs = [p for p in run_trace.repository_folder(ws).iterdir() if p.is_dir()]
    assert len(runs) == 1 and len(runs[0].name) == 32, runs
    [trace] = list(runs[0].glob("events.jsonl"))
    assert EventReader.verify(trace)[0]
    kinds = {e.kind for e in EventReader.read_all_events(trace)}
    assert {"context.assembled", "model.request", "model.response"} <= kinds, kinds
    assert not list(ws.rglob("events.jsonl")), "a trace was written in the workspace"


def test_a_run_whose_trace_folder_cannot_be_made_is_refused(
    tmp_path: Path, fake_model_server, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: ANN001
    from ract.ract_runner import run_ract
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    blocker = tmp_path / "state_file"
    blocker.write_text("not a folder", encoding="utf-8")
    monkeypatch.setattr(run_trace, "runs_root", lambda: blocker / "runs")
    result = run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    assert not result.is_ok()
    assert "Nothing was run" in (result.error or "")
    assert server.chat_requests == []


def test_find_trace_reads_the_state_folder_as_untrusted_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with run_trace.run_trace(tmp_path, RUN) as writer:
        sink.emit("prompt.sent", {"n": 1})
    assert run_trace.find_trace(tmp_path, RUN) == writer.path
    assert run_trace.find_trace(tmp_path, "../" + RUN) is None
    assert run_trace.find_trace(tmp_path, "f" * 32) is None
    monkeypatch.setattr(run_trace, "TRACE_MAX_BYTES", 10)
    assert run_trace.find_trace(tmp_path, RUN) is None


def test_ract_trace_and_ract_verify_find_a_run_in_the_state_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.trace.cli_trace import _run_events_path
    from ract.verify_cli import VerifyReport, verify_run

    repo = tmp_path / "repo"
    repo.mkdir()
    with run_trace.run_trace(repo, RUN) as writer:
        sink.emit("prompt.sent", {"n": 1})
    monkeypatch.chdir(repo)
    assert _run_events_path(tmp_path / "evals" / "runs", RUN) == writer.path
    report = VerifyReport()
    assert verify_run(repo, RUN, tmp_path / "evals" / "runs", report) is True
    assert "valid" in report.trace_line


def test_doctor_reports_the_runs_and_prompts_folders(tmp_path: Path) -> None:
    from ract.doctor import RactDoctor

    with run_trace.run_trace(tmp_path, RUN):
        sink.emit("prompt.sent", {"n": 1})
    with run_trace.run_trace(tmp_path, "e" * 32):
        sink.emit("prompt.sent", {"n": 2})
    assert run_trace.storage_summary()["runs"][0] == 2
    assert run_trace.storage_summary()["prompts"] == (0, 0)
    check = RactDoctor(tmp_path / "ract.yaml")._check_trace_storage()
    assert check.passed and check.name == "trace_storage"
    assert "Run traces: 2 runs" in check.message
    assert "never deletes" in check.message


def _done():  # noqa: ANN202
    """The result a stubbed loop body returns: the loop reads its summary."""
    from ract.loop_controller import LoopResult

    return LoopResult(
        iterations=[], final_decision="done", summary="done", handshake_milestones=[]
    )


def _controller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body):  # noqa: ANN001, ANN202
    from ract.loop_controller import LoopController

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    controller = LoopController(repo / "ract.yaml", max_iterations=1)
    monkeypatch.setattr(controller, "_run_bound", body)
    return repo, controller


def test_a_loop_run_keeps_one_trace_for_the_whole_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def body(intent: str, done_callback: object = None) -> str:
        assert sink.has_writer()
        sink.emit("prompt.sent", {"step": "planning"})
        with run_trace.run_trace(
            Path(intent), "f" * 32
        ) as inner:  # an iteration's run_ract
            assert inner is sink.current_writer()
            sink.emit("prompt.sent", {"step": "iteration"})
        return _done()

    repo, controller = _controller(tmp_path, monkeypatch, body)
    assert controller.run(str(repo)).final_decision == "done"
    assert not sink.has_writer()
    [trace] = list(run_trace.repository_folder(repo).glob("*/events.jsonl"))
    steps = [e.payload["step"] for e in EventReader.read_all_events(trace)]
    assert steps == ["planning", "iteration"]


def test_a_loop_whose_trace_cannot_be_made_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[bool] = []

    def body(intent: str, done_callback: object = None) -> str:
        ran.append(True)
        return _done()

    blocker = tmp_path / "state_file"
    blocker.write_text("not a folder", encoding="utf-8")
    monkeypatch.setattr(run_trace, "runs_root", lambda: blocker / "runs")
    _repo, controller = _controller(tmp_path, monkeypatch, body)
    with pytest.raises(run_trace.TraceUnavailable, match="Nothing was run"):
        controller.run("intent")
    assert ran == []


def test_a_failed_write_does_not_break_best_effort_cleanup(tmp_path: Path) -> None:
    """a failed write is an OSError, so cleanup code goes on."""
    reaped: list[str] = []
    # The failed trace also ends the run when it closes (D6).
    with (
        pytest.raises(run_trace.TraceUnavailable),
        run_trace.run_trace(tmp_path, RUN) as writer,
    ):
        writer.failure = "trace size cap reached (64 MiB): somewhere"
        from ract.executor.tool_gate import ToolInvocationGate, ToolRegistry

        gate = ToolInvocationGate(
            registry=ToolRegistry(), declared_tool_ids=frozenset()
        )
        for handle in ("a", "b"):
            gate._emit(
                "tool.invocation.post", {"reaped": handle}
            )  # its own except Exception
            reaped.append(handle)
        with pytest.raises(run_trace.TraceUnavailable):
            run_trace.require_trace()
    assert reaped == ["a", "b"]


def test_a_nested_run_raises_its_trace_stop_to_the_outer_run(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    """a --loop iteration does not turn the stop into an error."""
    from ract.ract_runner import run_ract
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    # The failed trace also ends the run when it closes (D6).
    with (
        pytest.raises(run_trace.TraceUnavailable),
        run_trace.run_trace(ws, RUN) as outer,
    ):
        outer.failure = "trace size cap reached (64 MiB): somewhere"
        with pytest.raises(run_trace.TraceUnavailable, match="trace size cap reached"):
            run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    assert server.chat_requests == []


def test_a_run_that_closes_with_a_failed_trace_ends_as_an_error(tmp_path: Path) -> None:
    """a write that fails after the last request still makes an error."""
    with pytest.raises(run_trace.TraceUnavailable, match="trace size cap reached"):
        with run_trace.run_trace(tmp_path, RUN) as writer:
            writer.failure = "trace size cap reached (64 MiB): somewhere"
            try:
                sink.emit("prompt.sent", {"step": "committed"})
            except Exception:  # noqa: BLE001  (a best-effort audit emit swallows it)
                pass
    assert not sink.has_writer()


def test_a_named_run_files_its_trace_under_its_name(tmp_path: Path) -> None:
    """`ract verify --run run-...` finds the run ract run named."""
    from ract.ract_runner import _trace_run_id
    from ract.verify_cli import VerifyReport, verify_run

    name = "run-20261107T100000Z-abc123"
    trace_id = _trace_run_id(name)
    assert trace_id == run_trace.trace_id_for(name) and len(trace_id) == 32
    repo = tmp_path / "repo"
    repo.mkdir()
    with run_trace.run_trace(repo, trace_id):
        sink.emit("prompt.sent", {"n": 1})
    assert run_trace.find_trace(repo, name) is not None
    assert run_trace.find_trace(repo, "../" + name) is None
    report = VerifyReport()
    assert verify_run(repo, name, tmp_path / "evals" / "runs", report) is True


def test_a_loop_keeps_bodies_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def body(intent: str, done_callback: object = None) -> str:
        assert sink.current_writer().keep_prompts is True
        return _done()

    _repo, controller = _controller(tmp_path, monkeypatch, body)
    controller.keep_prompts = True
    assert controller.run("intent").final_decision == "done"


def _fail_on(kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The trace write of *kind* fails as a full disk would (the writer marks itself failed)."""
    real = JsonlEventWriter._write_line

    def write(self: JsonlEventWriter, event: object) -> None:
        if getattr(event, "kind", None) == kind:
            raise OSError("no space left on device")
        real(self, event)  # type: ignore[arg-type]

    monkeypatch.setattr(JsonlEventWriter, "_write_line", write)


def test_a_tool_does_not_run_when_its_pre_event_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """the gate suppresses the sink error, but the tool never runs."""
    from ract.executor.tool_gate import (
        ToolArgSchema,
        ToolBudget,
        ToolDefinition,
        ToolInvocationGate,
        ToolRegistry,
    )

    ran: list[str] = []
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            tool_id="t", schema=ToolArgSchema(), call=lambda: ran.append("t")
        )
    )
    gate = ToolInvocationGate(
        registry=registry, declared_tool_ids=frozenset({"t"}), budget=ToolBudget()
    )
    _fail_on("tool.invocation.pre", monkeypatch)
    with (
        pytest.raises(run_trace.TraceUnavailable),
        run_trace.run_trace(tmp_path, RUN),
        pytest.raises(run_trace.TraceUnavailable),
    ):
        gate.invoke("t", {})
    assert ran == []


def test_a_bypassing_mcp_call_does_not_run_when_its_event_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """the executor without a gate checks the trace before the MCP call."""
    from ract.executor import Executor
    from ract.manager import Step
    from ract.mcp_adapter import McpToolRegistry
    from tests.test_executor import FakeAdapter, FakeMcpAdapter, FakeRouter, _make_plan

    calls: list[str] = []

    class Counting(FakeMcpAdapter):
        def call_tool(self, name, arguments):  # noqa: ANN001, ANN201
            calls.append(name)
            return super().call_tool(name, arguments)

    registry = McpToolRegistry()
    registry.register("fs", Counting())
    executor = Executor(FakeRouter(FakeAdapter("mock")), mcp_registry=registry)
    step = Step(
        action="read config",
        provider_hint="mcp",
        expected_artifact="",
        tool_call={"name": "fs/read", "arguments": {"path": "config.yaml"}},
    )
    _fail_on("tool.invocation.bypassed", monkeypatch)
    with (
        pytest.raises(run_trace.TraceUnavailable),
        run_trace.run_trace(tmp_path, RUN),
        pytest.raises(run_trace.TraceUnavailable),
    ):
        # The operator approves the step, so only the trace stops the call.
        executor.execute(
            intent="inspect project",
            plan=_make_plan([step]),
            approval_callback=lambda _step: True,
        )
    assert calls == []


def _junction(link: Path, target: Path) -> None:
    """*link* becomes a directory junction to *target* (Windows), else a symlink."""
    target.mkdir(parents=True, exist_ok=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, AttributeError):
        os.symlink(target, link, target_is_directory=True)


def test_a_junction_in_the_trace_path_is_refused(tmp_path: Path) -> None:
    """a junction is a link too; is_symlink does not see one."""
    repo = tmp_path / "repo"
    repo.mkdir()
    folder = run_trace.trace_path(repo, RUN).parent
    elsewhere = tmp_path / "elsewhere"
    _junction(folder, elsewhere)
    with pytest.raises(run_trace.TraceUnavailable), run_trace.run_trace(repo, RUN):
        pass
    assert not any(elsewhere.iterdir())
    (elsewhere / "events.jsonl").write_text("", encoding="utf-8")
    assert run_trace.find_trace(repo, RUN) is None


def test_the_storage_summary_does_not_walk_into_a_junction(tmp_path: Path) -> None:
    run = run_trace.runs_root() / ("a" * 16) / RUN
    run.mkdir(parents=True)
    (run / "events.jsonl").write_bytes(b"x" * 10)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big.bin").write_bytes(b"y" * 5000)
    _junction(run / "away", outside)
    runs, size = run_trace.storage_summary()["runs"]
    assert (runs, size) == (1, 10)


@pytest.mark.parametrize(
    ("label", "data"),
    [
        ("not utf-8", b"\xff\xfe\x00garbage\n"),
        ("deep nesting", b"[" * 200000 + b"\n"),
        ("empty", b""),
        ("nul only", b"\x00" * 64),
    ],
    ids=["not-utf-8", "deep-nesting", "empty", "nul-only"],
)
def test_a_malformed_trace_is_refused_in_words(
    tmp_path: Path, label: str, data: bytes
) -> None:
    """no traceback, and nothing that is not a trace reads as valid."""
    from ract.verify_cli import VerifyReport, verify_run

    runs = tmp_path / "evals" / "runs"
    (runs / RUN).mkdir(parents=True)
    (runs / RUN / "events.jsonl").write_bytes(data)
    report = VerifyReport()
    assert verify_run(tmp_path, RUN, runs, report) is True, label
    assert report.trace_failed, (label, report.trace_line)
    assert not report.trace_line.startswith("valid"), (label, report.trace_line)


def test_the_state_folder_trace_comes_first(tmp_path: Path) -> None:
    from ract.verify_cli import VerifyReport, verify_run

    repo = tmp_path / "repo"
    repo.mkdir()
    with run_trace.run_trace(repo, RUN):
        sink.emit("prompt.sent", {"n": 1})
    runs = tmp_path / "evals" / "runs"
    (runs / RUN).mkdir(parents=True)
    (runs / RUN / "events.jsonl").write_bytes(b"\xff not a trace")
    report = VerifyReport()
    assert verify_run(repo, RUN, runs, report) is True
    assert report.trace_line.startswith("valid"), report.trace_line
    assert not report.trace_failed


def test_an_oversized_or_junctioned_trace_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.verify_cli import VerifyReport, verify_run

    runs = tmp_path / "evals" / "runs"
    (runs / RUN).mkdir(parents=True)
    (runs / RUN / "events.jsonl").write_bytes(b"x" * 100)
    monkeypatch.setattr(run_trace, "TRACE_MAX_BYTES", 10)
    report = VerifyReport()
    assert verify_run(tmp_path, RUN, runs, report) is True
    assert report.trace_failed and "size cap" in report.trace_line
    monkeypatch.undo()

    other = tmp_path / "other" / "runs"
    (other / "elsewhere").mkdir(parents=True)
    (other / "elsewhere" / "events.jsonl").write_bytes(b"x")
    _junction(other / RUN, other / "elsewhere")
    report = VerifyReport()
    assert verify_run(tmp_path, RUN, other, report) is True
    assert report.trace_failed and "junction" in report.trace_line


def test_ract_trace_refuses_an_unreadable_log_in_words(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.trace import cli_trace

    log = tmp_path / "events.jsonl"
    log.write_bytes(b"\xff\xfe\x00\n" + b"[" * 200000 + b"\n{}\n")
    path = cli_trace._run_events_path(tmp_path / "runs", str(log))
    with pytest.raises(SystemExit) as stop:
        cli_trace._load_events(path)
    assert stop.value.code == 2
    assert "unreadable" in capsys.readouterr().err


def test_a_model_event_with_a_foreign_key_is_reported(tmp_path: Path) -> None:
    from ract.trace import model_record

    with run_trace.run_trace(tmp_path, RUN) as writer:
        sink.emit(
            "model.response", {"finish_reason": "stop", "usage": {}, "smuggled": 1}
        )
    problems = model_record.verify_kept_bodies(writer.path)
    assert problems and "smuggled" in problems[0]


def test_a_log_without_model_events_still_verifies(tmp_path: Path) -> None:
    from ract.verify_cli import VerifyReport, verify_run

    repo = tmp_path / "repo"
    repo.mkdir()
    with run_trace.run_trace(repo, RUN):
        sink.emit("prompt.sent", {"n": 1})
    report = VerifyReport()
    assert verify_run(repo, RUN, tmp_path / "evals" / "runs", report) is True
    assert report.trace_line.startswith("valid") and not report.trace_failed


def test_a_write_that_fails_mid_run_stops_the_run_before_the_model_is_called(
    tmp_path: Path, fake_model_server, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: ANN001
    """Weak test 3: D6 through a real run, failing after the trace opened, not at its creation."""
    from ract.ract_runner import run_ract
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    _fail_on("context.assembled", monkeypatch)
    result = run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    assert not result.is_ok()
    assert "Run stopped" in (result.error or ""), result.error
    assert server.chat_requests == []
    assert not sink.has_writer()


def test_a_trace_that_cannot_be_opened_refuses_the_run_in_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """the writer is made inside the same refusal as its folder."""

    def unreadable(self: object, path: object, run_id: bytes) -> None:
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(run_trace.RunTraceWriter, "__init__", unreadable)
    ran: list[bool] = []
    with pytest.raises(run_trace.TraceUnavailable, match="Nothing was run"):
        with run_trace.run_trace(tmp_path, RUN):
            ran.append(True)
    assert ran == [] and not sink.has_writer()


def test_a_trace_copied_from_another_run_does_not_pass_as_this_one(
    tmp_path: Path,
) -> None:
    """the cold check took the run id from the trace itself."""
    import shutil

    from ract.verify_cli import VerifyReport, verify_run

    repo = tmp_path / "repo"
    repo.mkdir()
    with run_trace.run_trace(repo, "e" * 32) as other:
        sink.emit("prompt.sent", {"n": 1})
    mine = run_trace.trace_path(repo, RUN)
    mine.parent.mkdir(parents=True)
    shutil.copyfile(other.path, mine)
    report = VerifyReport()
    assert verify_run(repo, RUN, tmp_path / "evals" / "runs", report) is True
    assert report.trace_failed and "another run" in report.trace_line, report.trace_line


def test_a_loop_named_by_a_non_hex_id_is_found_by_that_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """the loop used a random id for a non-hex name."""

    def body(intent: str, done_callback: object = None) -> str:
        sink.emit("prompt.sent", {"step": "planning"})
        return _done()

    repo, controller = _controller(tmp_path, monkeypatch, body)
    monkeypatch.setattr(controller, "_resolve_or_mint_run_id", lambda: "loop-run-7")
    controller.run("intent")
    assert run_trace.find_trace(repo, "loop-run-7") is not None


@pytest.mark.parametrize("name", ["C:x", "..", ".", "a:b"])
def test_a_run_id_that_is_a_drive_or_dot_folder_finds_nothing(
    tmp_path: Path, name: str
) -> None:
    """on Windows "C:x" left runs_root; ".." read its parent."""
    runs = tmp_path / "runs"
    runs.mkdir()
    (tmp_path / "events.jsonl").write_bytes(b"{}\n")
    assert run_trace.locate_trace(tmp_path, name, runs) is None


def test_the_storage_summary_counts_past_an_unreadable_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """one unreadable folder made ract doctor report zero."""
    for key in ("a" * 16, "b" * 16):
        run = run_trace.runs_root() / key / RUN
        run.mkdir(parents=True)
        (run / "events.jsonl").write_bytes(b"x" * 10)
    real = Path.iterdir

    def iterdir(self: Path):  # noqa: ANN202
        if self.name == "b" * 16:
            raise PermissionError(13, "Access is denied")
        return real(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    assert run_trace.storage_summary()["runs"] == (1, 10)


def test_a_tool_does_not_run_when_its_event_fails_before_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """a failure in the redactor set no failure, so the tool ran."""
    from ract import redaction as redaction_module
    from ract.executor.tool_gate import (
        ToolArgSchema,
        ToolBudget,
        ToolDefinition,
        ToolInvocationGate,
        ToolRegistry,
    )

    ran: list[str] = []
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            tool_id="t", schema=ToolArgSchema(), call=lambda: ran.append("t")
        )
    )
    gate = ToolInvocationGate(
        registry=registry, declared_tool_ids=frozenset({"t"}), budget=ToolBudget()
    )

    def broken(payload: object) -> object:
        raise ValueError("redactor failed")

    monkeypatch.setattr(redaction_module, "redact_values", broken)
    with (
        pytest.raises(run_trace.TraceUnavailable),
        run_trace.run_trace(tmp_path, RUN),
        pytest.raises(run_trace.TraceUnavailable),
    ):
        gate.invoke("t", {})
    assert ran == []


def test_ract_trace_refuses_a_log_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.trace import cli_trace

    def denied(path: object) -> list:
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(EventReader, "read_all_events", staticmethod(denied))
    with pytest.raises(SystemExit) as stop:
        cli_trace._load_events(tmp_path / "events.jsonl")
    assert stop.value.code == 2
    assert "unreadable" in capsys.readouterr().err


@pytest.mark.parametrize(
    "data",
    [b"\xff\xfe\x00\n{}\n", b"[" * 200000 + b"\n{}\n"],
    ids=["not-utf-8", "deep-nesting"],
)
def test_ract_trace_verify_refuses_an_unreadable_log_in_words(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], data: bytes
) -> None:
    import argparse

    from ract.trace import cli_trace

    log = tmp_path / "events.jsonl"
    log.write_bytes(data)
    args = argparse.Namespace(
        runs_root=tmp_path / "runs", run_id=str(log), cold=True, json_output=False
    )
    assert cli_trace.cmd_verify(args) in (1, 2)
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err


def test_ract_trace_verify_given_a_path_writes_its_sidecar_in_the_run_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path argument names no file: the warm-verify sidecar stays beside the log."""
    import argparse

    from ract.trace import cli_trace

    repo = tmp_path / "repo"
    repo.mkdir()
    with run_trace.run_trace(repo, RUN) as writer:
        sink.emit("prompt.sent", {"n": 1})
    run_folder = tmp_path / "a" / "b" / "run1"
    run_folder.mkdir(parents=True)
    (run_folder / "events.jsonl").write_bytes(writer.path.read_bytes())
    monkeypatch.chdir(tmp_path / "a" / "b")
    before = {p for p in tmp_path.rglob("*") if p.is_file()}
    args = argparse.Namespace(
        runs_root=tmp_path / "runs", run_id="../b/run1", cold=False, json_output=True
    )
    assert cli_trace.cmd_verify(args) == 0
    written = {p for p in tmp_path.rglob("*") if p.is_file()} - before
    assert written and all(p.parent == run_folder for p in written), written


def test_the_storage_summary_survives_an_entry_it_cannot_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """is_dir() on an entry of a folder listed but not entered raised."""
    for key in ("a" * 16, "b" * 16):
        run = run_trace.runs_root() / key / RUN
        run.mkdir(parents=True)
        (run / "events.jsonl").write_bytes(b"x" * 10)
    hidden = run_trace.runs_root() / ("b" * 16) / RUN / "events.jsonl"
    real_is_dir, real_is_file = Path.is_dir, Path.is_file

    def is_dir(self: Path) -> bool:
        if self == hidden:
            raise PermissionError(13, "Permission denied")
        return real_is_dir(self)

    def is_file(self: Path) -> bool:
        if self == hidden:
            raise PermissionError(13, "Permission denied")
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setattr(Path, "is_file", is_file)
    assert run_trace.storage_summary()["runs"] == (2, 10)


def test_a_bare_file_name_never_names_the_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`ract trace verify events.jsonl` wrote events.jsonl.verify.json."""
    import argparse

    from ract.trace import cli_trace

    repo = tmp_path / "repo"
    repo.mkdir()
    with run_trace.run_trace(repo, RUN) as writer:
        sink.emit("prompt.sent", {"n": 1})
    run_folder = tmp_path / "run7"
    run_folder.mkdir()
    (run_folder / "events.jsonl").write_bytes(writer.path.read_bytes())
    monkeypatch.chdir(run_folder)
    args = argparse.Namespace(
        runs_root=tmp_path / "runs", run_id="events.jsonl", cold=False, json_output=True
    )
    assert cli_trace.cmd_verify(args) == 0
    assert not (run_folder / "events.jsonl.verify.json").exists()
    assert (run_folder / "run7.verify.json").exists()


def test_a_dot_id_never_reads_the_runs_folder_itself(tmp_path: Path) -> None:
    """a decoy where an unguarded "." would point."""
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "events.jsonl").write_bytes(b"{}\n")
    assert run_trace.locate_trace(tmp_path, ".", runs) is None


def _trace_with_line(tmp_path: Path, edit) -> Path:  # noqa: ANN001
    """A real two-event trace whose first (middle, not tail) line is changed by *edit*."""
    import json as _json

    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    with run_trace.run_trace(repo, RUN) as writer:
        sink.emit("prompt.sent", {"n": 1})
        sink.emit("prompt.sent", {"n": 2})
    lines = writer.path.read_text(encoding="utf-8").splitlines()
    first = _json.loads(lines[0])
    lines[0] = edit(first)
    writer.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return writer.path


@pytest.mark.parametrize(
    "number", ["Infinity", "-Infinity", "1e999", "NaN", "1.0", '"12"']
)
def test_a_non_integer_timestamp_is_refused_in_words(
    tmp_path: Path, number: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """A non-finite or non-integer timestamp_ns: a plain refusal, never a traceback."""
    import argparse
    import json as _json

    from ract.trace import cli_trace
    from ract.verify_cli import VerifyReport, verify_run

    def edit(event: dict) -> str:
        text = _json.dumps(event)
        return text.replace(
            f'"timestamp_ns": {event["timestamp_ns"]}', f'"timestamp_ns": {number}'
        )

    path = _trace_with_line(tmp_path, edit)
    assert number in path.read_text(encoding="utf-8")
    report = VerifyReport()
    assert verify_run(tmp_path / "repo", RUN, tmp_path / "runs", report) is True
    assert report.trace_failed and not report.trace_line.startswith("valid")
    args = argparse.Namespace(
        runs_root=tmp_path / "runs", run_id=str(path), cold=True, json_output=False
    )
    assert cli_trace.cmd_verify(args) != 0
    with pytest.raises(SystemExit):
        cli_trace._load_events(path)
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.parametrize("data", [b"", b"\n\n\n"], ids=["empty", "newlines"])
def test_ract_trace_verify_never_passes_an_empty_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bytes
) -> None:
    """An empty or newline-only events.jsonl does not verify, by path or by run id."""
    import argparse

    from ract.trace import cli_trace

    runs = tmp_path / "runs"
    (runs / RUN).mkdir(parents=True)
    log = runs / RUN / "events.jsonl"
    log.write_bytes(data)
    monkeypatch.chdir(tmp_path)
    for run_id in (str(log), RUN):
        args = argparse.Namespace(
            runs_root=runs, run_id=run_id, cold=True, json_output=False
        )
        assert cli_trace.cmd_verify(args) == 1, run_id


def test_trace_text_reaches_the_screen_cleaned_and_cut(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Escape bytes in a payload key and in body_ref never reach the terminal; lines are capped."""
    from ract.verify_cli import VerifyReport, verify_run

    repo = tmp_path / "repo"
    repo.mkdir()
    evil = "\x1b[2J\x1b]0;pwned\x07" + "A" * 3000
    with run_trace.run_trace(repo, RUN):
        sink.emit(
            "model.request",
            {"body_kept": True, "body_ref": evil, "request_digest": "0" * 64, evil: 1},
        )
    report = VerifyReport()
    verify_run(repo, RUN, tmp_path / "runs", report)
    shown = report.render()
    assert "\x1b" not in shown and "\x07" not in shown
    assert max(len(line) for line in shown.splitlines()) <= 400


def test_ract_trace_prints_no_control_characters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.trace import cli_trace

    cli_trace.print("run \x1b[2J\x07 named")
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and "named" in out


def test_the_readme_says_every_run_writes_a_trace() -> None:
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(
        encoding="utf-8"
    )
    assert "the writer is not wired in this build" not in readme
    assert "no shipped command writes one" not in readme.lower()
