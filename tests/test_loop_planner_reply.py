"""The milestone plan is read from a reply with words or reasoning around it.

A model often puts a sentence or a reasoning block before the JSON. The loop
used to fail on such a reply, write no backlog and run without milestones.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from ract.loop_controller import LoopController
from ract.loop_planner import (
    MAX_PLAN_REPLY_BYTES,
    LoopPlanner,
)
from ract.manager import PLAN_UNUSABLE_HINT
from ract.rooted import Rooted

PLAN = {
    "milestones": [
        {"id": "m1", "description": "Add the parser", "acceptance": "It parses"},
        {"id": "m2", "description": "Add the tests", "acceptance": "Tests pass"},
    ]
}
PLAN_JSON = json.dumps(PLAN)


def _planner(tmp_path: Path) -> LoopPlanner:
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: test\n", encoding="utf-8")
    return LoopPlanner(config)


def _generate(planner: LoopPlanner, reply: str) -> Rooted[Any]:
    harness = MagicMock()
    harness.manager.ask_text.return_value = Rooted(
        value=reply, assumption="answered", confidence=1.0
    )
    with patch(
        "ract.loop_planner.Harness.from_config_path",
        return_value=Rooted(value=harness, assumption="ok", confidence=1.0),
    ):
        return planner.generate_backlog("build it")


GOOD_REPLIES = {
    "bare": PLAN_JSON,
    "fenced": f"```json\n{PLAN_JSON}\n```",
    "sentence": f"Here is the plan:\n{PLAN_JSON}",
    "sentence_after": f"{PLAN_JSON}\nLet me know if you want changes.",
    "think_block": f"<think>Let me plan {{this}} out.</think>\n{PLAN_JSON}",
    "think_then_sentence": f"<think>hmm</think>Sure! Here:\n```json\n{PLAN_JSON}\n```",
    "example_first": ('An item looks like {"id": "x"}, and the plan is:\n' + PLAN_JSON),
    "other_object_first": f'{{"note": "draft"}}\n{PLAN_JSON}',
}


@pytest.mark.parametrize("name", list(GOOD_REPLIES))
def test_a_reply_with_the_plan_in_it_is_read(tmp_path: Path, name: str) -> None:
    result = _generate(_planner(tmp_path), GOOD_REPLIES[name])
    assert result.is_ok(), result.error
    assert [m.id for m in result.unwrap()] == ["m1", "m2"]


def test_the_first_object_with_milestones_wins(tmp_path: Path) -> None:
    other = {"milestones": [{"id": "z", "description": "d", "acceptance": "a"}]}
    reply = f"{PLAN_JSON}\nor maybe\n{json.dumps(other)}"
    result = _generate(_planner(tmp_path), reply)
    assert [m.id for m in result.unwrap()] == ["m1", "m2"]


def test_a_good_reply_saves_no_reply_file(tmp_path: Path) -> None:
    _generate(_planner(tmp_path), GOOD_REPLIES["sentence"])
    assert not (tmp_path / ".ract" / "plan_reply.txt").exists()


def test_an_empty_reply_fails_plainly_and_is_saved(tmp_path: Path) -> None:
    result = _generate(_planner(tmp_path), "")
    assert not result.is_ok()
    assert result.error == (
        "the plan reply could not be read (0 characters, empty); "
        "saved to .ract/plan_reply.txt"
    )
    assert result.hint == PLAN_UNUSABLE_HINT
    assert (tmp_path / ".ract" / "plan_reply.txt").read_bytes() == b""


def test_an_unclosed_reasoning_block_is_not_an_answer(tmp_path: Path) -> None:
    reply = f"<think>I should plan.\n{PLAN_JSON}"
    result = _generate(_planner(tmp_path), reply)
    assert not result.is_ok()
    assert "all of it reasoning" in (result.error or "")
    saved = (tmp_path / ".ract" / "plan_reply.txt").read_text(encoding="utf-8")
    assert saved == reply


def test_the_reply_is_saved_exactly_as_received(tmp_path: Path) -> None:
    reply = "<think>x</think>\nI cannot do that.\r\n{not json}\n"
    result = _generate(_planner(tmp_path), reply)
    assert not result.is_ok()
    assert f"({len(reply)} characters)" in (result.error or "")
    saved = tmp_path / ".ract" / "plan_reply.txt"
    assert saved.read_bytes() == reply.encode("utf-8")


def test_an_object_without_milestones_is_a_failure(tmp_path: Path) -> None:
    result = _generate(_planner(tmp_path), '{"steps": []} and {"a": {"b": 1}}')
    assert not result.is_ok()
    assert "plan reply could not be read" in (result.error or "")


def test_milestones_that_are_not_a_list_say_so(tmp_path: Path) -> None:
    result = _generate(_planner(tmp_path), '{"milestones": "later"}')
    assert not result.is_ok()
    assert "milestones" in (result.error or "")


def test_a_saved_reply_is_capped(tmp_path: Path) -> None:
    reply = "x" * (MAX_PLAN_REPLY_BYTES + 5000)
    result = _generate(_planner(tmp_path), reply)
    assert f"({len(reply)} characters)" in (result.error or "")
    saved = tmp_path / ".ract" / "plan_reply.txt"
    assert saved.stat().st_size == MAX_PLAN_REPLY_BYTES


def test_a_huge_run_of_open_braces_returns_quickly(tmp_path: Path) -> None:
    reply = "{" * 100_000
    started = time.monotonic()
    result = _generate(_planner(tmp_path), reply)
    assert time.monotonic() - started < 5
    assert not result.is_ok()
    assert "100000 characters" in (result.error or "")


def test_a_plan_after_the_scan_cap_is_not_found(tmp_path: Path) -> None:
    reply = "{" * 5000 + PLAN_JSON
    started = time.monotonic()
    result = _generate(_planner(tmp_path), reply)
    assert time.monotonic() - started < 5
    assert not result.is_ok()


def _dir_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        done = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            pytest.skip(f"no junction here: {done.stdout} {done.stderr}")
    else:
        link.symlink_to(target, target_is_directory=True)


def test_the_reply_is_never_saved_through_a_link(tmp_path: Path) -> None:
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    _dir_link(root / ".ract", outside)
    planner = _planner(root)
    result = _generate(planner, "no plan here")
    assert not result.is_ok()
    assert "could not be saved" in (result.error or "")
    assert list(outside.iterdir()) == []


def test_a_provider_failure_keeps_its_own_words(tmp_path: Path) -> None:
    harness = MagicMock()
    harness.manager.ask_text.return_value = Rooted(
        value=None,
        assumption="x",
        confidence=0.0,
        error="Provider call failed: HTTP 503",
    )
    with patch(
        "ract.loop_planner.Harness.from_config_path",
        return_value=Rooted(value=harness, assumption="ok", confidence=1.0),
    ):
        result = _planner(tmp_path).generate_backlog("x")
    assert "HTTP 503" in (result.error or "")
    assert not (tmp_path / ".ract" / "plan_reply.txt").exists()


# End to end through the real manager and the fake model server.


def _text(content: str) -> dict[str, Any]:
    return {"reply": {"kind": "text", "content": content}}


def test_a_loop_with_words_before_the_plan_saves_and_shows_it(
    tmp_path: Path, fake_model_server: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.fixtures.fake_model_server import Scenario
    from tests.test_session_turn import _repo

    server = fake_model_server(
        Scenario.from_dict(
            {"turns": [_text("Here is the plan:\n" + PLAN_JSON)] + [_text("no")] * 6}
        )
    )
    ws = _repo(tmp_path, server.base_url)
    controller = LoopController(
        ws / "ract.yaml", max_iterations=1, planner=LoopPlanner(ws / "ract.yaml")
    )
    with patch.object(controller, "_run_tests", return_value=(0, "ok", "")):
        controller.run("add a feature")

    backlog = json.loads((ws / ".ract" / "backlog.json").read_text(encoding="utf-8"))
    assert [m["id"] for m in backlog["milestones"]] == ["m1", "m2"]
    out = capsys.readouterr().out
    assert "plan: 2 milestones saved" in out
    assert "no plan was made" not in out
    assert not (ws / ".ract" / "plan_reply.txt").exists()
    first = server.requests[0].body["messages"]
    assert first[-1]["content"].startswith("You are planning work")


def test_a_second_run_continues_from_the_saved_plan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    planner = _planner(tmp_path)
    first = _generate(planner, "Here is the plan:\n" + PLAN_JSON)
    planner.save(first.unwrap())

    def _never(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("the model was asked again")

    controller = LoopController(tmp_path / "ract.yaml", planner=planner)
    with patch.object(planner, "generate_backlog", _never):
        backlog = controller._load_or_generate_backlog("again")
    assert backlog is not None and [m.id for m in backlog] == ["m1", "m2"]
    assert "plan: 2 milestones resumed" in capsys.readouterr().out


# A model that answers in plan shape (steps with files) instead of milestones.

SHAPE = Path(__file__).parent / "fixtures" / "planner_reply_plan_shape.json"


def _shape_text() -> str:
    return json.dumps(json.loads(SHAPE.read_text(encoding="utf-8")))


@pytest.mark.parametrize("before", ["", "Here is my plan:\n", "<think>ok</think>\n"])
def test_a_reply_in_plan_shape_gives_one_milestone_per_file_step(
    tmp_path: Path, before: str
) -> None:
    result = _generate(_planner(tmp_path), before + _shape_text())
    assert result.is_ok(), result.error
    milestones = result.unwrap()
    assert [m.id for m in milestones] == [f"m{i}" for i in range(1, 7)]
    assert milestones[0].description.startswith("create src/calculator.py")
    assert "src/calculator.py" in milestones[0].acceptance
    assert all("tell the user" not in m.description for m in milestones)


def test_steps_with_no_file_give_no_plan(tmp_path: Path) -> None:
    reply = json.dumps(
        {"steps": [{"action": "tell the user", "expected_artifact": ""}]}
    )
    result = _generate(_planner(tmp_path), reply)
    assert not result.is_ok()
    assert "plan reply could not be read" in (result.error or "")


@pytest.mark.parametrize("reply", ["", "I would start with the parser.", "{}"])
def test_a_reply_with_no_plan_says_no_plan_was_made(
    tmp_path: Path, reply: str, capsys: pytest.CaptureFixture[str]
) -> None:
    planner = _planner(tmp_path)
    controller = LoopController(tmp_path / "ract.yaml", planner=planner)
    with patch.object(
        planner, "generate_backlog", return_value=_generate(planner, reply)
    ):
        assert controller._load_or_generate_backlog("x") is None
    out = capsys.readouterr().out
    assert "no plan was made" in out
    assert "the loop runs without milestones" in out


def test_a_loop_with_a_plan_shaped_reply_saves_and_shows_milestones(
    tmp_path: Path, fake_model_server: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.fixtures.fake_model_server import Scenario
    from tests.test_session_turn import _repo

    server = fake_model_server(
        Scenario.from_dict({"turns": [_text(_shape_text())] + [_text("no")] * 6})
    )
    ws = _repo(tmp_path, server.base_url)
    controller = LoopController(
        ws / "ract.yaml", max_iterations=1, planner=LoopPlanner(ws / "ract.yaml")
    )
    with patch.object(controller, "_run_tests", return_value=(0, "ok", "")):
        controller.run("add a calculator")
    backlog = json.loads((ws / ".ract" / "backlog.json").read_text(encoding="utf-8"))
    assert len(backlog["milestones"]) == 6
    assert "plan: 6 milestones saved" in capsys.readouterr().out


# A reply cut at the output limit, and a reply that is not text.


def test_a_cut_reply_is_not_used_even_when_it_parses(tmp_path: Path) -> None:
    harness = MagicMock()
    harness.manager.last_finish = "length"
    harness.manager.ask_text.return_value = Rooted(
        value=PLAN_JSON, assumption="answered", confidence=1.0
    )
    with patch(
        "ract.loop_planner.Harness.from_config_path",
        return_value=Rooted(value=harness, assumption="ok", confidence=1.0),
    ):
        result = _planner(tmp_path).generate_backlog("x")
    assert not result.is_ok()
    assert result.error == (
        "the plan reply was cut at the output limit; saved to .ract/plan_reply.txt"
    )
    saved = tmp_path / ".ract" / "plan_reply.txt"
    assert saved.read_text(encoding="utf-8") == PLAN_JSON


class _Provider:
    def __init__(self, message: dict[str, Any], finish: str) -> None:
        self.message = message
        self.finish = finish

    def complete(self, messages: Any, **kwargs: Any) -> Rooted[Any]:
        body = {"choices": [{"message": self.message, "finish_reason": self.finish}]}
        return Rooted(value=body, assumption="ok", confidence=1.0)


def _manager(message: dict[str, Any], finish: str = "stop") -> Any:
    from ract.manager import Manager

    return Manager(_Provider(message, finish), "prompt")  # type: ignore[arg-type]


def test_ask_text_notes_a_cut_reply() -> None:
    manager = _manager({"content": "{"}, "length")
    assert manager.ask_text("p").unwrap() == "{"
    assert manager.last_finish == "length"
    plain = _manager({"content": "hi"})
    assert plain.ask_text("p").unwrap() == "hi"
    assert plain.last_finish != "length"


@pytest.mark.parametrize(
    "content", [[{"type": "text", "text": PLAN_JSON}], None, 7, {"a": 1}]
)
def test_a_reply_that_is_not_a_string_is_empty_and_saved(
    tmp_path: Path, content: Any
) -> None:
    manager = _manager({"content": content})
    reply = manager.ask_text("p").unwrap()
    assert reply == ""
    result = _generate(_planner(tmp_path), reply)
    assert "0 characters, empty" in (result.error or "")
    assert (tmp_path / ".ract" / "plan_reply.txt").is_file()
