"""V7-R18: prefix-stable requests and the prompt prefix state in ``trace inspect``.

A step request puts its stable parts first: the fixed system text, then the
project context, then what changes from turn to turn (the operator's notes
and the task). Nothing is added or dropped; only the order is set.

``ract trace inspect`` shows, for each request, the first twelve characters
of its ``prefix_digest`` and whether the prefix is the same as that of the
last request to the same provider and model. It says "prefix unchanged",
never "cached": the trace holds no provider cache counts, and the test at
the place the usage is recorded proves it.

Every test points the home and state folders at a temporary folder.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from ract.rooted import Rooted

RUN_ID = "cd" * 16
P1, P2 = "5d07a1b2c3d4" + "e" * 52, "0a1b2c3d4e5f" + "f" * 52


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for key in (
        "LOCALAPPDATA",
        "APPDATA",
        "HOME",
        "USERPROFILE",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.setenv(key, str(home))


# ---------------------------------------------------------------------------
# The order of a step request
# ---------------------------------------------------------------------------


class _Capture:
    name = "capture"

    def __init__(self) -> None:
        self.sent: list[list[dict[str, Any]]] = []

    def capabilities(self) -> set[str]:
        return {"chat"}

    def input_cost_per_1k(self) -> float | None:
        return None

    def output_cost_per_1k(self) -> float | None:
        return None

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        max_tokens: int = 512,
        temperature: float = 0.3,
    ) -> Rooted[dict[str, Any]]:
        self.sent.append([dict(m) for m in messages])
        return Rooted(
            value={"choices": [{"message": {"content": "the answer"}}]},
            assumption="capture",
            confidence=1.0,
            provenance=["capture"],
        )


class _Router:
    def __init__(self, adapter: _Capture) -> None:
        self._adapter = adapter

    def select_for_hint(self, hint: str) -> Rooted[Any]:
        return Rooted(
            value=self._adapter, assumption="a", confidence=1.0, provenance=["r"]
        )

    def fallback_chain(self, hint: str, max_attempts: int = 3) -> list[Rooted[Any]]:
        return []

    def health_check(self, slot_id: str) -> Rooted[bool]:
        return Rooted(value=True, assumption="a", confidence=1.0, provenance=["r"])


def _step_request(notes: list[str]) -> list[dict[str, Any]]:
    from ract import turn_context
    from ract.executor import Executor
    from ract.manager import Plan, Step

    adapter = _Capture()
    executor = Executor(_Router(adapter))  # type: ignore[arg-type]
    plan = Plan(
        assumption="a",
        confidence=0.9,
        steps=[
            Step(action="say what it does", provider_hint="x", expected_artifact="")
        ],
    )
    queue = list(notes)

    def take() -> list[str]:
        taken = list(queue)
        queue.clear()
        return taken

    turn_context.bind(None, queued=take)
    try:
        result = executor.execute(
            intent="explain", plan=plan, context="PROJECT CONTEXT BLOCK"
        )
    finally:
        turn_context.bind(None)
    assert result.is_ok(), result.error
    assert len(adapter.sent) == 1
    return adapter.sent[0]


def test_a_step_request_puts_the_project_context_before_the_operator_notes() -> None:
    messages = _step_request(["use tabs"])
    assert [m["role"] for m in messages] == ["system", "user"]
    user = messages[1]["content"]
    context_at = user.index("PROJECT CONTEXT BLOCK")
    notes_at = user.index("Operator notes sent during this turn")
    task_at = user.index("Task: say what it does")
    # Stable first (the project context), then what changes (notes, task).
    assert context_at < notes_at < task_at
    assert user.startswith("PROJECT CONTEXT BLOCK")


def test_the_order_changes_nothing_but_the_order() -> None:
    plain = _step_request([])[1]["content"]
    noted = _step_request(["use tabs"])[1]["content"]
    notes = "Operator notes sent during this turn (they do not change the task):"
    block = f"{notes}\n- use tabs\n\n"
    # The same text with the notes block taken out: nothing else moved.
    assert noted.replace(block, "") == plain
    assert noted.count("- use tabs") == 1


def test_two_turns_with_different_notes_share_the_context_prefix() -> None:
    one = _step_request(["first note"])[1]["content"]
    two = _step_request(["a different note"])[1]["content"]
    import os

    shared = os.path.commonprefix([one, two])
    assert shared.startswith("PROJECT CONTEXT BLOCK")


# ---------------------------------------------------------------------------
# The prefix digest carries no user argument
# ---------------------------------------------------------------------------


def test_the_prefix_digest_does_not_change_with_the_user_text(tmp_path: Path) -> None:
    from ract.trace.model_record import record_request
    from ract.trace.run_trace import run_trace
    from ract.trace.writer import EventReader

    digests = []
    for secret in ("hunter2", "correct horse"):
        messages = [
            {"role": "system", "content": "be brief"},
            {"role": "user", "content": f"my password is {secret}"},
        ]
        with run_trace(tmp_path / "repo", RUN_ID) as writer:
            record_request(
                provider="p", model="m", adapter="a", body=b"{}", messages=messages
            )
        events = EventReader.read_all_events(writer.path)
        digests.append(
            [e for e in events if e.kind == "context.assembled"][-1].payload[
                "prefix_digest"
            ]
        )
    assert digests[0] == digests[1]


def test_the_recorded_usage_holds_no_cache_counts(tmp_path: Path) -> None:
    # The screen says the trace holds no provider cache counts: this is the
    # place the usage is recorded, given a reply that reports some.
    from ract.trace.model_record import record_response
    from ract.trace.run_trace import run_trace
    from ract.trace.writer import EventReader

    reply = {
        "choices": [{"finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 5,
            "prompt_tokens_details": {"cached_tokens": 90},
            "cache_read_input_tokens": 90,
        },
    }
    with run_trace(tmp_path / "repo", RUN_ID) as writer:
        record_response(json.dumps(reply).encode("utf-8"), reply)
    events = EventReader.read_all_events(writer.path)
    usage = [e for e in events if e.kind == "model.response"][-1].payload["usage"]
    assert set(usage) == {"input_tokens", "output_tokens", "reported"}


# ---------------------------------------------------------------------------
# The prefix state in trace inspect
# ---------------------------------------------------------------------------


def _write(path: Path, requests: list[tuple[Any, str, str]]) -> Path:
    """One step; each request is (prefix_digest or None, provider, model)."""
    from ract.trace.writer import JsonlEventWriter

    path.parent.mkdir(parents=True, exist_ok=True)
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN_ID))
    writer.emit("run.started", {"intent": "x"})
    writer.emit("step.started", {"kind": "edit"}, step_id=b"\x11" * 16)
    for n, (prefix, provider, model) in enumerate(requests, 1):
        if prefix is not None:
            writer.emit("context.assembled", {"items": [], "prefix_digest": prefix})
        writer.emit(
            "model.request",
            {
                "purpose": "edit",
                "provider": provider,
                "model": model,
                "request_digest": f"{n:064x}",
                "attempt": 1,
                "body_kept": False,
            },
        )
        writer.emit(
            "model.response", {"usage": {"input_tokens": 10, "output_tokens": 1}}
        )
    writer.emit("step.committed", {}, step_id=b"\x11" * 16)
    writer.emit("run.completed", {})
    writer.close()
    return path


def _screen(path: Path, width: int) -> str:
    from ract.trace.inspect import run_inspect

    out = io.StringIO()
    assert run_inspect(path, label="r-1", columns=width, out=out) == 0
    return out.getvalue()


def _json(path: Path) -> dict[str, Any]:
    from ract.trace.inspect import run_inspect

    out = io.StringIO()
    assert run_inspect(path, label="r-1", json_output=True, out=out) == 0
    return json.loads(out.getvalue())


def test_each_request_says_whether_its_prefix_matches_the_last(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "events.jsonl",
        [(P1, "p", "m"), (P1, "p", "m"), (P2, "p", "m"), (None, "p", "m")],
    )
    requests = _json(path)["requests"]
    assert [r["prefix"] for r in requests] == [
        "first",
        "unchanged",
        "changed",
        "not_recorded",
    ]
    assert [r["prefix_digest"] for r in requests] == [P1, P1, P2, None]


def test_the_comparison_is_with_the_last_request_to_the_same_model(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path / "events.jsonl",
        [(P1, "p", "m"), (P1, "p", "other"), (P1, "p", "m"), (P2, "q", "m")],
    )
    assert [r["prefix"] for r in _json(path)["requests"]] == [
        "first",
        "first",
        "unchanged",
        "first",
    ]


@pytest.mark.parametrize("width", [80, 60, 40])
def test_the_screen_shows_the_short_digest_and_the_state(
    tmp_path: Path, width: int
) -> None:
    path = _write(tmp_path / "events.jsonl", [(P1, "p", "m"), (P1, "p", "m")])
    text = _screen(path, width)
    assert "prompt prefix" in text.splitlines()
    assert "digest 5d07a1b2c3d4" in text
    assert P1 not in text
    assert "prefix unchanged" in text
    for line in text.splitlines():
        assert len(line) <= width, line


@pytest.mark.parametrize("width", [80, 60, 40])
def test_the_screen_never_claims_a_cache_hit(tmp_path: Path, width: int) -> None:
    path = _write(tmp_path / "events.jsonl", [(P1, "p", "m"), (P1, "p", "m")])
    text = " ".join(_screen(path, width).lower().split())
    assert "cached" not in text
    assert "cache hit" not in text.replace("a cache hit is not shown", "")
    assert "no provider cache counts" in text


def test_an_old_log_without_a_prefix_says_not_recorded(tmp_path: Path) -> None:
    path = _write(tmp_path / "events.jsonl", [(None, "p", "m")])
    assert "prefix not recorded" in _screen(path, 80)
    assert _json(path)["requests"][0]["prefix"] == "not_recorded"


@pytest.mark.parametrize(
    "value", [123, ["a"], {"x": 1}, "\x1b[31m" + "a" * 70, "", None]
)
def test_a_hostile_prefix_digest_is_shown_escaped_and_never_crashes(
    tmp_path: Path, value: Any
) -> None:
    from ract.trace.writer import JsonlEventWriter

    path = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN_ID))
    writer.emit("context.assembled", {"prefix_digest": value})
    writer.emit("model.request", {"purpose": "edit", "body_kept": False})
    writer.close()
    for width in (80, 60, 40):
        text = _screen(path, width)
        assert "\x1b" not in text
        for line in text.splitlines():
            assert len(line) <= width, line
    document = _json(path)
    expected = value if isinstance(value, str) and value else None
    assert document["requests"][0]["prefix_digest"] == expected
