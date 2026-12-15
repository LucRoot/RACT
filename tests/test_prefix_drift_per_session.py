"""The prompt prefix does not drift between the turns of a session.

The prefix digest (``context.assembled``, the prompt cache check) covers the
system text and the tool schemas of each request. A provider can only reuse its cache of a prompt
while that prefix stays the same, so each kind of session must send the same
prefix on its second turn as on its first, and a change to the tool list order
or to the system text between two turns must show as a different digest.

Each kind of session builds its prefix in one of these places, and each is driven
here with the fake model server:

- the interactive session's turn (``run_turn``, the call the session makes),
- a plain ``ract run`` (``run_ract`` called directly),
- the headless ``ract -p`` run (``run_headless``),
- the planning request (``Manager``), the read-only answer loop and the step
  agent loop (``tools.loop``), which put the tool list into the system text.

The digest is read from the events the run writes, as ``trace inspect`` does.
Every test points the home and state folders at a temporary folder.
"""

from __future__ import annotations

import contextvars
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ract import (
    ract_runner,
    trust,
    turn_context,
)
from ract.rooted import Rooted
from ract.session_events import EventStream
from ract.session_turn import TurnRequest, run_turn
from ract.trace import sink
from tests.fixtures.fake_model_server import FakeModelServer, Scenario
from tests.test_session_turn import _repo

INTENT = "where is add defined?"


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every user folder points into the test's own temporary folder."""
    home = tmp_path / "home"
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        (home / name.lower()).mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(home / name.lower()))
    for name in (
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.setenv(name, str(home / name.lower()))
    trust._DECIDED.clear()


def _scenario() -> Scenario:
    """A plan of one answer step, then a final answer, for every turn asked.

    The reply is chosen by the request, not its place in line, so a second
    turn is served the same replies as the first.
    """
    plan = {
        "assumption": "add is in the calculator",
        "confidence": 0.9,
        "steps": [
            {
                "action": "Find where add is defined",
                "provider_hint": "local",
                "expected_artifact": "",
            }
        ],
    }
    return Scenario.from_dict(
        {
            "turns": [
                {
                    "match": {"last_message": r"\AIntent:"},
                    "reply": {"kind": "text", "content": json.dumps(plan)},
                    "repeat": True,
                },
                {
                    "match": {"last_message": "Task:"},
                    "reply": {
                        "kind": "text",
                        "content": json.dumps({"final": "It is in src/calc.py."}),
                    },
                    "repeat": True,
                },
            ]
        }
    )


@pytest.fixture
def digests(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every ``prefix_digest`` written so far, in order; the trace is still written."""
    seen: list[str] = []
    original = sink.emit

    def emit(kind: str, payload: dict[str, Any], **kw: Any) -> Any:
        if kind == "context.assembled":
            seen.append(str(payload.get("prefix_digest")))
        return original(kind, payload, **kw)

    monkeypatch.setattr(sink, "emit", emit)
    return seen


def _take(seen: list[str]) -> list[str]:
    """The digests since the last call; the list is emptied."""
    taken = list(seen)
    seen.clear()
    return taken


def _systems(server: FakeModelServer) -> list[str]:
    """The system text of each request the server got, in order."""
    out = []
    for request in server.chat_requests:
        messages = request.body.get("messages") or []
        out.append(
            "\n".join(
                str(m.get("content")) for m in messages if m.get("role") == "system"
            )
        )
    return out


# The three kinds of session: each is one call that runs one turn of the
# session against the workspace and returns its exit code.


def _interactive_turn(ws: Path, turn: int) -> int:
    stream = EventStream(session="s-prefix")
    request = TurnRequest(
        config=ws / "ract.yaml",
        intent=INTENT,
        session_id="s-prefix",
        # As the session does: the second turn continues the session's run.
        resume=turn > 1,
        auto=False,
        terminal=True,
    )

    def body() -> int:
        try:
            return run_turn(
                stream, request, turn=turn, cancel=turn_context.CancelSignal()
            )
        finally:
            turn_context.bind(None)

    return contextvars.copy_context().run(body)


def _plain_run(ws: Path, turn: int) -> int:
    result = ract_runner.run_ract(
        ws / "ract.yaml", INTENT, refuse_changes=True, run_id=f"plain-{turn}"
    )
    assert result.is_ok(), result.error
    return 0


def _headless_run(ws: Path, turn: int) -> int:
    from ract.headless import run_headless

    out, err = io.StringIO(), io.StringIO()
    code = run_headless(
        ["-p", "--config", str(ws / "ract.yaml"), INTENT, "--output-format", "json"],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    assert code == 0, err.getvalue()[-400:]
    return code


KINDS = {
    "interactive session": _interactive_turn,
    "plain run": _plain_run,
    "headless run": _headless_run,
}


@pytest.fixture
def served(tmp_path: Path) -> Any:
    """A workspace on the fake server, and the server."""
    with FakeModelServer(_scenario()) as server:
        yield _repo(tmp_path, server.base_url), server


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_the_second_turn_sends_the_prefix_of_the_first(
    kind: str, served: Any, digests: list[str]
) -> None:
    ws, server = served
    turn: Callable[[Path, int], int] = KINDS[kind]
    turn(ws, 1)
    first = _take(digests)
    first_systems = _systems(server)
    turn(ws, 2)
    second = _take(digests)
    # Not vacuous: the turn asked the model at least twice (the plan, then the
    # answer loop), and each request recorded a digest.
    assert len(first) >= 2
    assert len(server.chat_requests) == 2 * len(first)
    assert all(len(d) == 64 for d in first)
    # The same requests, in the same order, with the same prefix.
    assert second == first
    # The digest says what the wire says: the same system text on both turns.
    assert _systems(server) == first_systems * 2


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_an_edited_system_text_between_turns_changes_the_prefix(
    kind: str, served: Any, digests: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.tools import loop

    ws, _server = served
    turn: Callable[[Path, int], int] = KINDS[kind]
    turn(ws, 1)
    first = _take(digests)
    original = loop._system_prompt
    monkeypatch.setattr(loop, "_system_prompt", lambda: original() + " Be brief.")
    turn(ws, 2)
    second = _take(digests)
    assert len(second) == len(first)
    # The planning request is the same; the answer loop's prefix changed.
    assert second != first
    assert [a == b for a, b in zip(first, second, strict=True)].count(False) == 1


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_reordered_tool_list_between_turns_changes_the_prefix(
    kind: str, served: Any, digests: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import tools

    ws, _server = served
    turn: Callable[[Path, int], int] = KINDS[kind]
    turn(ws, 1)
    first = _take(digests)
    registry = dict(tools.REGISTRY)
    assert len(registry) > 1
    monkeypatch.setattr(tools, "REGISTRY", dict(reversed(list(registry.items()))))
    turn(ws, 2)
    second = _take(digests)
    assert len(second) == len(first)
    assert second != first
    assert [a == b for a, b in zip(first, second, strict=True)].count(False) == 1


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_an_edited_planning_prompt_between_turns_changes_the_prefix(
    kind: str, served: Any, digests: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.manager import Manager

    ws, _server = served
    turn: Callable[[Path, int], int] = KINDS[kind]
    turn(ws, 1)
    first = _take(digests)
    original = Manager._full_system_prompt
    monkeypatch.setattr(
        Manager, "_full_system_prompt", lambda self: original(self) + "\nBe brief."
    )
    turn(ws, 2)
    second = _take(digests)
    assert len(second) == len(first)
    assert second != first
    assert [a == b for a, b in zip(first, second, strict=True)].count(False) == 1


# The step request and the two tool loops, one request after another in the same
# conversation (a loop sends its system text with every one of its turns).


def _recording(seen: list[str], reply: Callable[[int], str]) -> Any:
    from ract.trace import model_record

    count = {"n": 0}

    def complete(messages: list[dict[str, Any]]) -> Rooted[dict[str, Any]]:
        model_record.record_request(
            provider="p", model="m", adapter="a", body=b"{}", messages=messages
        )
        count["n"] += 1
        return Rooted(
            value={"choices": [{"message": {"content": reply(count["n"])}}]},
            assumption="a",
            confidence=1.0,
            provenance=["t"],
        )

    return complete


def _two_turn_reply(n: int) -> str:
    # First a read-only tool call, then the final answer: two requests in one loop.
    if n == 1:
        return json.dumps({"tool": "list_dir", "arguments": {"path": "."}})
    return json.dumps({"final": "done"})


@pytest.mark.parametrize("loop_kind", ["answer loop", "step agent loop"])
def test_a_tool_loop_sends_one_prefix_on_each_of_its_turns(
    loop_kind: str, tmp_path: Path, digests: list[str]
) -> None:
    from ract.tools.loop import answer_with_tools, work_with_tools
    from ract.trace.run_trace import run_trace

    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    complete = _recording(digests, _two_turn_reply)
    with run_trace(tmp_path / "repo", "ab" * 16):
        if loop_kind == "answer loop":
            result = answer_with_tools(complete, "what is here?", tmp_path)
        else:
            result = work_with_tools(complete, "look around", tmp_path)
    assert result.is_ok(), result.error
    assert len(digests) == 2
    assert digests[0] == digests[1]


@pytest.mark.parametrize("loop_kind", ["answer loop", "step agent loop"])
def test_a_tool_loop_that_changed_its_system_text_would_be_seen(
    loop_kind: str, tmp_path: Path, digests: list[str]
) -> None:
    from ract.trace import model_record
    from ract.tools.loop import answer_with_tools, work_with_tools
    from ract.trace.run_trace import run_trace

    def complete(messages: list[dict[str, Any]]) -> Rooted[dict[str, Any]]:
        # What a drifting loop would do: its system message changes after the
        # first request.
        seen = len(digests)
        if seen == 1:
            messages[0] = {"role": "system", "content": "a different system text"}
        model_record.record_request(
            provider="p", model="m", adapter="a", body=b"{}", messages=messages
        )
        reply = _two_turn_reply(seen + 1)
        return Rooted(
            value={"choices": [{"message": {"content": reply}}]},
            assumption="a",
            confidence=1.0,
            provenance=["t"],
        )

    with run_trace(tmp_path / "repo", "ab" * 16):
        if loop_kind == "answer loop":
            answer_with_tools(complete, "what is here?", tmp_path)
        else:
            work_with_tools(complete, "look around", tmp_path)
    assert len(digests) == 2
    assert digests[0] != digests[1]


def test_the_step_request_sends_one_prefix_whatever_the_task(
    tmp_path: Path, digests: list[str]
) -> None:
    from ract import turn_context as tc
    from ract.executor import Executor
    from ract.manager import Plan, Step
    from ract.trace.run_trace import run_trace
    from tests.test_v7_r18_cache_state import _Recorded, _Router

    executor = Executor(_Router(_Recorded()))  # type: ignore[arg-type]
    with run_trace(tmp_path / "repo", "ab" * 16):
        for task, notes in (("say a", ["first note"]), ("say b", [])):
            plan = Plan(
                assumption="a",
                confidence=0.9,
                steps=[Step(action=task, provider_hint="x", expected_artifact="")],
            )
            tc.bind(None, queued=lambda notes=notes: list(notes))
            try:
                assert executor.execute(intent=task, plan=plan, context=task).is_ok()
            finally:
                tc.bind(None)
    assert len(digests) == 2
    assert digests[0] == digests[1]
