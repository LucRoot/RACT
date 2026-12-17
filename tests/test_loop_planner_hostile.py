"""A backlog file or a model plan may be hostile: the loop never crashes on it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from ract.loop_controller import LoopController
from ract.loop_planner import MAX_BACKLOG_BYTES, MAX_MILESTONES, LoopPlanner, Milestone
from ract.rooted import Rooted


def _planner(tmp_path: Path) -> LoopPlanner:
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: test\n", encoding="utf-8")
    return LoopPlanner(config)


def _write(tmp_path: Path, text: str | bytes) -> None:
    path = tmp_path / ".ract" / "backlog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    "text",
    [
        '{"milestones": 5}',
        '{"milestones": "x"}',
        "[1, 2]",
        "not json",
        '{"milestones": [1, null, "x"]}',
        '{"milestones": [{"id": {}, "description": [], "acceptance": 1}]}',
    ],
)
def test_a_hostile_backlog_is_unread_and_never_raises(
    tmp_path: Path, text: str
) -> None:
    planner = _planner(tmp_path)
    _write(tmp_path, text)
    assert planner.load() is None
    assert planner.last_unread  # it says why


def test_a_backlog_over_the_size_cap_is_unread(tmp_path: Path) -> None:
    planner = _planner(tmp_path)
    _write(tmp_path, b" " * (MAX_BACKLOG_BYTES + 1))
    assert planner.load() is None
    assert "too large" in planner.last_unread


def test_a_backlog_over_the_count_cap_is_unread(tmp_path: Path) -> None:
    planner = _planner(tmp_path)
    rows = [
        {"id": f"m{i}", "description": "d", "acceptance": "a"}
        for i in range(MAX_MILESTONES + 1)
    ]
    _write(tmp_path, json.dumps({"milestones": rows}))
    assert planner.load() is None
    assert "more than" in planner.last_unread


def test_fields_that_are_not_text_are_coerced_or_the_row_skipped(
    tmp_path: Path,
) -> None:
    planner = _planner(tmp_path)
    rows = [
        {"id": "m1", "description": 5, "acceptance": "a"},
        {"id": "m2", "description": {"x": 1}, "acceptance": "a"},
        "junk",
        {"id": "m3", "description": "ok", "acceptance": "b", "status": "bogus"},
    ]
    _write(tmp_path, json.dumps({"milestones": rows}))
    loaded = planner.load()
    assert loaded is not None
    assert [(m.id, m.description) for m in loaded] == [("m1", "5")]


def test_a_good_backlog_still_loads(tmp_path: Path) -> None:
    planner = _planner(tmp_path)
    planner.save([Milestone(id="m1", description="d", acceptance="a")])
    assert planner.load() == [Milestone(id="m1", description="d", acceptance="a")]
    assert planner.last_unread == ""


def test_a_fresh_plan_over_the_count_cap_is_refused(tmp_path: Path) -> None:
    planner = _planner(tmp_path)
    rows = [
        {"id": f"m{i}", "description": "d", "acceptance": "a"}
        for i in range(MAX_MILESTONES + 1)
    ]
    result = planner._json_to_milestones({"milestones": rows})
    assert not result.is_ok()
    assert "more than" in (result.error or "")


def test_save_goes_through_one_replace_and_leaves_no_temporary(
    tmp_path: Path,
) -> None:
    planner = _planner(tmp_path)
    planner.save([Milestone(id="m1", description="d", acceptance="a")])
    with patch("os.replace", side_effect=OSError("boom")):
        with pytest.raises(OSError):
            planner.save([Milestone(id="m2", description="d", acceptance="a")])
    # The old file is whole and no temporary file stays.
    assert [m.id for m in planner.load() or []] == ["m1"]
    assert [p.name for p in (tmp_path / ".ract").iterdir()] == ["backlog.json"]


def test_a_symlinked_backlog_is_unread(tmp_path: Path) -> None:
    planner = _planner(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text('{"milestones": []}', encoding="utf-8")
    link = tmp_path / ".ract" / "backlog.json"
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are not available here")
    assert planner.load() is None
    assert "link" in planner.last_unread


def _loop(tmp_path: Path) -> tuple[LoopController, LoopPlanner]:
    planner = _planner(tmp_path)
    controller = LoopController(
        tmp_path / "ract.yaml", max_iterations=2, planner=planner
    )
    return controller, planner


def _failing(*_a: Any, **_k: Any) -> Rooted[Any]:
    return Rooted(value=None, assumption="x", confidence=0.0, error="no")


def test_the_loop_survives_a_hostile_backlog_and_says_so(
    tmp_path: Path, capsys: Any
) -> None:
    controller, planner = _loop(tmp_path)
    _write(tmp_path, '{"milestones": 5}')
    generated = Rooted(value=None, assumption="x", confidence=0.0, error="nope")
    with patch.object(planner, "generate_backlog", return_value=generated):
        with patch("ract.loop_controller.run_ract", _failing):
            controller.run("add features")
    out = capsys.readouterr().out
    assert "backlog not read" in out
    assert all(len(x) <= 40 for x in out.splitlines() if "[loop]" not in x)


def test_showing_the_plan_never_raises_on_odd_milestones(
    tmp_path: Path, capsys: Any
) -> None:
    controller, planner = _loop(tmp_path)
    odd = Milestone(id="m1", description=5, acceptance="a")  # type: ignore[arg-type]
    generated = Rooted(value=[odd], assumption="x", confidence=1.0)
    with patch.object(planner, "generate_backlog", return_value=generated):
        with patch("ract.loop_controller.run_ract", _failing):
            controller.run("add features")
    assert "plan:" in capsys.readouterr().out


def test_an_unreadable_backlog_is_kept_aside_and_a_new_plan_saved(
    tmp_path: Path, capsys: Any
) -> None:
    controller, planner = _loop(tmp_path)
    _write(tmp_path, '{"milestones": 5}')
    (tmp_path / ".ract" / "backlog.json.unread").write_text("old", encoding="utf-8")
    plan = Rooted(
        value=[Milestone(id="m1", description="d", acceptance="a")],
        assumption="x",
        confidence=1.0,
    )
    with patch.object(planner, "generate_backlog", return_value=plan):
        with patch("ract.loop_controller.run_ract", _failing):
            controller.run("add features")
    kept = tmp_path / ".ract" / "backlog.json.unread"
    assert kept.read_text(encoding="utf-8") == '{"milestones": 5}'
    assert [m.id for m in planner.load() or []] == ["m1"]
    assert "kept as backlog.json.unread" in " ".join(capsys.readouterr().out.split())


def test_a_directory_named_backlog_is_reported_not_ignored(tmp_path: Path) -> None:
    planner = _planner(tmp_path)
    (tmp_path / ".ract" / "backlog.json").mkdir(parents=True)
    assert planner.load() is None
    assert planner.last_unread


def test_a_junction_or_link_is_not_followed(tmp_path: Path) -> None:
    from unittest.mock import patch as p

    planner = _planner(tmp_path)
    _write(tmp_path, '{"milestones": []}')
    with p("ract.workspace_path._is_link_or_junction", return_value=True):
        assert planner.load() is None
    assert "link" in planner.last_unread


def test_a_save_error_is_said_and_the_loop_goes_on(tmp_path: Path, capsys: Any) -> None:
    from ract.workspace_state import StateDirRefused

    controller, planner = _loop(tmp_path)
    controller.backlog = [Milestone(id="m1", description="d", acceptance="a")]
    for error in (OSError("disk full"), StateDirRefused("a link")):
        with patch.object(planner, "save", side_effect=error):
            controller._save_backlog()
    out = capsys.readouterr().out
    assert "backlog not saved" in out
    assert "disk full" in out and "a link" in out
