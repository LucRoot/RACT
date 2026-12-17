"""A step that ends with an answer and no write gets one reminder, once.

The model is scripted, one reply per turn (no network). The reminder only
asks; it approves nothing. When the step still writes nothing, its error
carries what the model said and what RACT asked for.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ract.tools.loop import StepWork, work_with_tools
from tests.test_step_agent_loop import CALC, Model, _call, _final, _fix, _reply

UNPARSED = 'Sure! {"tool": "read_file", "arguments": {"path": "src/calc.py"}'
NUDGE_WORDS = "The step is not done: src/calc.py is unchanged."


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "src").mkdir(parents=True)
    (root / "src" / "calc.py").write_bytes(CALC)
    return root


def _users(model: Model) -> list[str]:
    return [m["content"] for m in model.requests[-1] if m["role"] == "user"]


def test_the_step_writes_on_the_third_turn_after_the_reminder(ws: Path) -> None:
    model = Model(UNPARSED, _final("done"), _reply(_fix()), _final("fixed"))
    work = StepWork()
    done = work_with_tools(
        model, "fix add", ws, work=work, expected_artifact="src/calc.py"
    )
    assert done.is_ok(), done.error
    assert b"a + b" in (ws / "src" / "calc.py").read_bytes()
    assert len(work.changes) == 1
    assert work.reformat_sent and work.write_nudged
    reminder = [u for u in _users(model) if u.startswith("The step is not done")]
    assert len(reminder) == 1
    assert NUDGE_WORDS in reminder[0] and "write_file" in reminder[0]
    assert "edit_file" in reminder[0] and "read_file" in reminder[0]


def test_two_finals_in_a_row_end_the_step_and_the_reminder_is_sent_once(
    ws: Path,
) -> None:
    model = Model(_final("done"), _final("really done"))
    work = StepWork()
    done = work_with_tools(
        model, "fix add", ws, work=work, expected_artifact="src/calc.py"
    )
    assert done.is_ok()
    assert work.changes == [] and work.write_nudged
    assert len(model.requests) == 2
    assert sum(u.startswith("The step is not done") for u in _users(model)) == 1
    assert (ws / "src" / "calc.py").read_bytes() == CALC


def test_a_final_after_a_real_write_sends_no_reminder(ws: Path) -> None:
    model = Model(_reply(_fix()), _final("fixed"))
    work = StepWork()
    done = work_with_tools(
        model, "fix add", ws, work=work, expected_artifact="src/calc.py"
    )
    assert done.is_ok()
    assert len(work.changes) == 1 and not work.write_nudged
    assert len(model.requests) == 2
    assert not any(u.startswith("The step is not done") for u in _users(model))


def test_a_step_with_no_expected_file_gets_no_reminder(ws: Path) -> None:
    model = Model(_final("done"))
    work = StepWork()
    done = work_with_tools(model, "look around", ws, work=work)
    assert done.is_ok()
    assert len(model.requests) == 1 and not work.write_nudged


def test_the_reminder_counts_against_the_turn_limit(ws: Path) -> None:
    from ract.tools.loop import LoopBudgets

    model = Model(_final("done"), _final("done"))
    done = work_with_tools(
        model,
        "fix add",
        ws,
        budgets=LoopBudgets(max_turns=1),
        work=StepWork(),
        expected_artifact="src/calc.py",
    )
    assert not done.is_ok()
    assert len(model.requests) == 1


# ------------------------------------------------- the step's own message


def _step_error(tmp_path: Path, fake_model_server: Any, final: str) -> str:
    import json

    from tests.fixtures.fake_model_server import Scenario
    from tests.test_session_turn import _repo
    from tests.test_step_tools_wired import (
        PLAN,
        _calls,
        _errors,
        _text,
        _turn,
    )
    from tests.ux import run_baseline as rb

    ws = _repo(tmp_path, "http://127.0.0.1:9/v1")
    turns = [
        _text(json.dumps(PLAN)),
        _calls(("read_file", {"path": "src/calc.py"})),
        {**_text(json.dumps({"final": final})), "repeat": True},
    ]
    server = fake_model_server(Scenario.from_dict({"name": "nudge", "turns": turns}))
    rb._configure(ws, server.base_url, "fake-coder")
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\nagent:\n  step_tools: true\n",
        encoding="utf-8",
    )
    code, events = _turn(ws)
    assert code != 0
    return str(_errors(events)[0]["message"])


def test_the_error_carries_the_models_words_and_the_reminder(
    tmp_path: Path, fake_model_server: Any
) -> None:
    message = _step_error(tmp_path, fake_model_server, "I looked, all fine.")
    assert message.startswith("Step 1 ended without changing src/calc.py")
    assert "after one reminder to write the file" in message
    assert "the model said: I looked, all fine." in message
    assert message.endswith("Nothing was applied to your files.")


def test_the_models_words_are_escaped_and_cut(
    tmp_path: Path, fake_model_server: Any
) -> None:
    message = _step_error(tmp_path, fake_model_server, "\x1b[31m" + "word " * 100)
    assert "\x1b" not in message
    said = message.split("the model said: ", 1)[1]
    assert said.split(". Nothing was applied")[0].endswith("...")
    assert len(message) < 400


# ------------------------------------- only a write to the file counts


def test_a_test_run_is_not_a_write_so_the_reminder_is_sent(ws: Path) -> None:
    model = Model(
        _reply(_call("read_file", path="src/calc.py")),
        _reply(_call("run_tests")),
        _final("done"),
        _final("done again"),
    )
    work = StepWork()
    done = work_with_tools(
        model, "fix add", ws, work=work, expected_artifact="src/calc.py"
    )
    assert done.is_ok(), done.error
    assert work.write_nudged
    assert any(u.startswith("The step is not done") for u in _users(model))


def test_a_write_to_another_file_gets_the_reminder_naming_the_expected_file(
    ws: Path,
) -> None:
    other = _call("write_file", path="src/other.py", content="x = 1\n", create=True)
    model = Model(_reply(other), _final("done"), _final("done again"))
    work = StepWork()
    done = work_with_tools(
        model, "fix add", ws, work=work, expected_artifact="src/calc.py"
    )
    assert done.is_ok(), done.error
    assert (ws / "src" / "other.py").exists()
    assert work.changes and work.write_nudged
    assert any(NUDGE_WORDS in u for u in _users(model))


def test_a_write_to_the_expected_file_spelled_another_way_sends_no_reminder(
    ws: Path,
) -> None:
    model = Model(_reply(_fix()), _final("fixed"))
    work = StepWork()
    done = work_with_tools(
        model, "fix add", ws, work=work, expected_artifact="./src//calc.py"
    )
    assert done.is_ok(), done.error
    assert not work.write_nudged and len(model.requests) == 2


def test_only_a_write_tool_that_touched_the_file_counts_as_a_write() -> None:
    from ract.tools.loop import _wrote_file

    run = {"tool": "run_tests", "path": "src/calc.py"}
    assert not _wrote_file([run], "src/calc.py")
    assert not _wrote_file([{"tool": "write_file", "path": "a.py"}], "src/calc.py")
    assert _wrote_file(
        [run, {"tool": "edit_file", "path": "src/calc.py"}], "src/calc.py"
    )
    assert _wrote_file(
        [{"tool": "move_file", "destination": "src/calc.py"}], "src/calc.py"
    )
    patch = {"tool": "apply_patch", "files": [{"path": "src/calc.py"}]}
    assert _wrote_file([patch], "src/calc.py")
