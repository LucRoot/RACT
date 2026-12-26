"""A resumed run's step title shows the user's own request.

Builder's decision (DECISIONS.md, 11:25): render only. The step action the
model is sent keeps the resume summary, so the model keeps the session context;
the person reading the screen sees the request. The helper is
ract.session_render.shown_step_title.
"""

from __future__ import annotations

from ract.ract_runner import _resume_intent
from ract.session_events import SessionEvent
from ract.session_render import PlainRenderer, shown_step_title


class _Store:
    def __init__(self, outcomes: list[str] | None = None) -> None:
        self._state = {
            "intent": "Write add(a, b) in src/calc.py and a test for it",
            "outcomes": outcomes or ["step 1 done: src/calc.py"],
            "artifacts": {},
            "plan": None,
        }

    def load(self, session_id: str) -> dict:
        return self._state


def _augmented(new_line: str, outcomes: list[str] | None = None) -> str:
    text, _plan = _resume_intent("repl-x", _Store(outcomes), new_line)
    return text


def _step_started(action: str) -> SessionEvent:
    return SessionEvent(
        seq=1,
        t="2026-12-26T11:50:00",
        session="repl-x",
        turn=2,
        kind="step.started",
        data={"n": 1, "action": action, "target": None},
    )


def _rendered(action: str) -> list[str]:
    lines: list[str] = []
    PlainRenderer(lines.append, width=80).on_event(_step_started(action))
    return [line.rstrip("\n") for line in lines]


def test_a_resumed_step_line_shows_the_users_own_request() -> None:
    action = _augmented("Also handle subtraction")
    lines = _rendered(action)
    assert lines == ["[step 1] Also handle subtraction"]
    assert not any("Resuming session" in line for line in lines)


def test_the_model_still_gets_the_whole_resume_action() -> None:
    # The renderer shows a title; it must not change the action the model is sent.
    action = _augmented("Also handle subtraction")
    assert action.startswith("Resuming session 'repl-x'.")
    assert "Earlier request: Write add(a, b)" in action
    event = _step_started(action)
    PlainRenderer(lambda _line: None, width=80).on_event(event)
    assert event.data["action"] == action


def test_a_resume_with_no_new_line_shows_the_original_request() -> None:
    action = _augmented("")
    assert (
        shown_step_title(action) == "Write add(a, b) in src/calc.py and a test for it"
    )


def test_a_request_that_contains_this_request_still_shows_the_users_text() -> None:
    action = _augmented("Explain: This request: is the header")
    assert shown_step_title(action) == "Explain: This request: is the header"


def _approval(action: str) -> SessionEvent:
    return SessionEvent(
        seq=2,
        t="2026-12-26T13:50:00",
        session="repl-x",
        turn=2,
        kind="approval.requested",
        data={"id": "a1", "tier": "write", "action": action},
    )


def test_an_approval_line_on_a_resumed_run_shows_the_users_own_request() -> None:
    action = _augmented("Also handle subtraction")
    lines: list[str] = []
    PlainRenderer(lines.append, width=80).on_event(_approval(action))
    assert lines[0].rstrip("\n") == "? approval needed [write]: Also handle subtraction"


def test_an_approval_line_for_a_plain_action_is_unchanged() -> None:
    lines: list[str] = []
    PlainRenderer(lines.append, width=80).on_event(_approval("write src/calc.py"))
    assert lines[0].rstrip("\n") == "? approval needed [write]: write src/calc.py"


def test_a_step_that_is_not_resumed_is_unchanged() -> None:
    plain = "Write add(a, b) in src/calc.py"
    assert shown_step_title(plain) == plain
    assert _rendered(plain) == [f"[step 1] {plain}"]
