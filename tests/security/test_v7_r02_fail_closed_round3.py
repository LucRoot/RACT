"""V7-R02 and V7-R22, third read: a run's hooks never leak to another run.

A context that carries a run's binding always uses it, even after the run
ended; a request with no binding while any run is open is denied and
recorded, never routed to another run's hooks; with no run open there are
no hooks. Also: an over-cap denial names the stream that overflowed, and a
policy hook's own words are escaped, cut and marked as its words.
"""

from __future__ import annotations

import contextvars
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from ract import model_hooks
from ract.hook_system import HookManager
from ract.mcp_adapter import MAX_REPLY_BYTES, McpToolRegistry, StdioMcpClient
from ract.trace.model_record import RequestDenied


def _hooks(root: Path, name: str, code: str, *, body: bool = False) -> HookManager:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / f"before-request_{name}.json").write_text(
        json.dumps(
            {
                "phase": "before-request",
                "name": name,
                "command": [sys.executable, "-c", code],
                "can_block": True,
                "permissions": {"env": [], "executes": True, "model_body": body},
            }
        ),
        encoding="utf-8",
    )
    return HookManager(folder)


def _deny(reason: str = "A") -> str:
    return f"print({json.dumps(json.dumps({'decision': 'deny', 'reason': reason}))})"


def _spy(spy: Path) -> str:
    return (
        "import sys; "
        f"open({str(spy)!r}, 'a').write(sys.stdin.read()); "
        'print(\'{"decision": "allow"}\')'
    )


def _request(body: bytes = b"{}") -> str:
    try:
        model_hooks.before_request(
            provider="p", model="m", attempt=1, request_digest="ab" * 32, body=body
        )
    except RequestDenied as exc:
        return f"denied: {exc}"
    return "sent"


def _plain(fn: Callable[[], str]) -> str:
    """Run *fn* on a new thread that does not copy the caller's context."""
    out: list[str] = []
    thread = threading.Thread(target=lambda: out.append(fn()))
    thread.start()
    thread.join(30)
    return out[0]


class _OpenRun:
    """Another run, bound on its own thread until closed."""

    def __init__(self, hooks: HookManager | None) -> None:
        self._opened, self._close = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, args=(hooks,))

    def _run(self, hooks: HookManager | None) -> None:
        with model_hooks.bound(hooks):
            self._opened.set()
            self._close.wait(30)

    def __enter__(self) -> "_OpenRun":
        self._thread.start()
        self._opened.wait(10)
        return self

    def __exit__(self, *exc: object) -> None:
        self._close.set()
        self._thread.join(30)


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "ract.trace.sink.emit",
        lambda kind, payload, **kw: seen.append((kind, payload)),
    )
    return seen


def test_s1_a_runs_body_never_reaches_another_runs_hook(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    spy = tmp_path / "spy.txt"
    with model_hooks.bound(None):  # run A: no hooks
        with _OpenRun(_hooks(tmp_path, "b_spy", _spy(spy), body=True)):  # run B
            outcome = _plain(lambda: _request(b"A-SECRET-BODY"))
    assert "outside its run's context" in outcome
    assert not spy.exists()


def test_s2_a_runs_deny_is_not_replaced_by_another_runs_allow(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    spy = tmp_path / "spy.txt"
    with model_hooks.bound(_hooks(tmp_path, "a_deny", _deny())):
        assert "policy hook a_deny" in _request()
        with _OpenRun(_hooks(tmp_path, "b_spy", _spy(spy), body=True)):
            outcome = _plain(_request)
    assert outcome.startswith("denied") and "outside its run's context" in outcome
    assert not spy.exists()


def test_s3_a_copied_context_keeps_its_runs_hooks_after_the_run_ended(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    spy = tmp_path / "spy.txt"
    with model_hooks.bound(_hooks(tmp_path, "a_deny", _deny())):
        context = contextvars.copy_context()
    with _OpenRun(_hooks(tmp_path, "b_spy", _spy(spy), body=True)):
        outcome = context.run(_request)
    assert "policy hook a_deny" in outcome
    assert not spy.exists()


def test_with_no_run_open_there_are_no_hooks(tmp_path: Path) -> None:
    with model_hooks.bound(_hooks(tmp_path, "a_deny", _deny())):
        pass
    assert _plain(_request) == "sent"  # the doctor probe runs outside every run


def test_the_hooks_words_are_escaped_cut_and_marked(tmp_path: Path) -> None:
    words = "line one\nline two \x1b[31m red ‮" + "x" * 2000
    with model_hooks.bound(_hooks(tmp_path, "guard", _deny(words))):
        outcome = _request()
    assert "in its words" in outcome
    assert "\x1b" not in outcome and "\n" not in outcome and "‮" not in outcome
    assert "\\x1b" in outcome and "\\n" in outcome
    assert len(outcome) < 500


def test_an_output_flood_is_named_as_output(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    flood = (
        "import sys, time; "
        "sys.stdout.write('x' * (9 * 1024 * 1024)); sys.stdout.flush(); time.sleep(60)"
    )
    registry = McpToolRegistry()
    registry.register("srv", StdioMcpClient(sys.executable, ["-c", flood]))
    started = time.monotonic()
    error = registry.call_tool("srv/echo", {}).error or ""
    assert time.monotonic() - started < 20
    assert "output" in error and str(MAX_REPLY_BYTES) in error and "errors" not in error


@pytest.mark.parametrize("answered", ["1.0", "true"])
def test_an_id_equal_only_in_value_is_another_id(
    events: list[tuple[str, dict[str, Any]]], answered: str
) -> None:
    reply = '{"jsonrpc": "2.0", "id": ' + answered + ', "result": {"content": []}}'
    registry = McpToolRegistry()
    registry.register(
        "srv", StdioMcpClient(sys.executable, ["-c", f"print({reply!r})"])
    )
    result = registry.call_tool("srv/echo", {})
    assert not result.is_ok() and "another request id" in (result.error or "")
    assert [p["extension"] for k, p in events if k == "extension.denied"] == ["srv"]
