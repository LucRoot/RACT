"""A tier-2 change nobody can approve gets a hint that names the way out.

When a step would change an existing test, CI, build or control file and no
person can answer (headless, --yolo), the hint says that a person must
approve a change to that file, at a terminal, or that new tests go in a new
test file. It is chosen from the denial the run recorded, not from the
error's wording. A real setup failure keeps the doctor hint. Fake model
server; nothing runs.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from ract import turn_context
from ract.session_turn import _DEFAULT_HINT, hint_for
from tests.test_ft_plan_guard import OLD_TEST, _scripted, _turn


def test_the_headless_hint_names_the_file_and_the_way_out(
    tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _scripted(tmp_path, fake_model_server, OLD_TEST)
    _code, events = _turn(ws, refuse_changes=False, auto=False)
    errors = [e.data for e in events if e.kind == "error.surfaced"]
    assert errors, [e.kind for e in events]
    hint = str(errors[0]["hint"])
    assert OLD_TEST in hint
    assert "a person must approve" in hint
    assert "at a terminal" in hint
    assert "new test file" in hint
    assert "check-providers" not in hint
    assert "check-providers" not in json.dumps(errors)


def test_an_unattended_tier_2_denial_is_kept_by_the_turn() -> None:
    turn_context.bind(threading.Event(), lambda kind, data: None, written=[])
    try:
        assert turn_context.unattended_tier2() == []
        turn_context.record_denial(
            "T2", f"write_file {OLD_TEST}", rule="tier-2 write", target=OLD_TEST
        )
        # Another tier, or a question asked of nobody, is not a tier-2 file.
        turn_context.record_denial("T3", "run tests", rule="tier-3 command")
        assert turn_context.unattended_tier2() == [OLD_TEST]
    finally:
        turn_context.bind(None)
    assert turn_context.unattended_tier2() == []


def test_the_hint_is_chosen_from_the_denial_not_the_error_words() -> None:
    odd = "something unrelated went wrong"
    assert hint_for(odd) == _DEFAULT_HINT
    assert "check-providers" in hint_for(odd, tier2_files=[])
    hint = hint_for(odd, tier2_files=[OLD_TEST])
    assert OLD_TEST in hint and "a person must approve" in hint


def test_a_specific_failure_keeps_its_own_hint() -> None:
    error = "Request failed: connection refused"
    assert hint_for(error, tier2_files=[OLD_TEST]) == hint_for(error)


def test_several_files_are_named_briefly() -> None:
    files = [f"tests/test_{n}.py" for n in range(6)]
    hint = hint_for("x", tier2_files=files)
    assert files[0] in hint and "more" in hint
    assert len(hint) < 220
