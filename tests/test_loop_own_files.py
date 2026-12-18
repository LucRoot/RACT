"""A loop may change a file it created in an earlier iteration of the run.

Each step runs on its own snapshot and its changes are then applied to the
project. A file that git does not track is the operator's, so a change to
it is left out: git has no copy to restore it from. On a project where
nothing is committed, every file the loop makes is untracked, so the next
iteration could never change the loop's own work. Files the loop itself
applied earlier in the same run may change, as files made earlier in the
same turn already may; the old version is saved first. A file from before
the run stays protected.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.fake_model_server import Scenario
from tests.test_step_tools_wired import _text
from tests.ux import run_baseline as rb

FIRST = "def add(a, b):\n    raise NotImplementedError\n"
SECOND = "def add(a, b):\n    return a + b\n"


def _plan(path: str, action: str) -> dict[str, Any]:
    return _text(
        json.dumps(
            {
                "assumption": "one file.",
                "confidence": 0.9,
                "steps": [
                    {
                        "action": action,
                        "provider_hint": "local",
                        "expected_artifact": path,
                    }
                ],
            }
        )
    )


def _project(
    tmp_path: Path, fake_model_server: Any, *, before: str | None = None
) -> Path:
    ws = rb._workspace(tmp_path, "own", git=True, files={"README.md": "# demo\n"})
    if before is not None:
        # Written after the helper's commit, so git does not track it.
        (ws / "src").mkdir(exist_ok=True)
        (ws / "src" / "calc.py").write_text(before, encoding="utf-8")
    # The plain step path: the step's reply is the file's new content, so a
    # change to an existing file needs no digest from the model.
    first_write: list[dict[str, Any]] = []
    if before is None:
        first_write = [_plan("src/calc.py", "Create src/calc.py"), _text(FIRST)]
    turns = [
        *first_write,
        _plan("src/calc.py", "Implement add in src/calc.py"),
        {**_text(SECOND), "repeat": True},
    ]
    server = fake_model_server(Scenario.from_dict({"name": "own", "turns": turns}))
    rb._configure(ws, server.base_url, "fake-coder")
    milestones = [
        {"id": "m1", "description": "Create src/calc.py", "acceptance": "it exists"},
        {"id": "m2", "description": "Implement add", "acceptance": "add adds"},
        {"id": "m3", "description": "Document it", "acceptance": "a README"},
    ]
    if before is not None:
        milestones[0]["status"] = "done"
    (ws / ".ract").mkdir(exist_ok=True)
    (ws / ".ract" / "backlog.json").write_text(
        json.dumps({"milestones": milestones}), encoding="utf-8"
    )
    return ws


def _loop(ws: Path, monkeypatch: pytest.MonkeyPatch, iterations: int) -> int:
    from ract import cli

    monkeypatch.setattr("ract.trust.confirm_loop", lambda *_a, **_kw: True)
    monkeypatch.chdir(ws)
    return cli.main(
        [
            "run",
            "--config",
            str(ws / "ract.yaml"),
            "--loop",
            "--yolo",
            "--max-iterations",
            str(iterations),
            "build the calculator",
        ]
    )


def test_a_later_iteration_changes_a_file_an_earlier_one_made(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = _project(tmp_path, fake_model_server)
    _loop(ws, monkeypatch, 2)
    seen = capsys.readouterr()
    flat = " ".join((seen.out + seen.err).split())
    text = (ws / "src" / "calc.py").read_text(encoding="utf-8")
    assert text.replace("\r\n", "\n") == SECOND, flat
    assert "left these paths as they are" not in flat
    assert (
        not list((ws / ".ract" / "pending").glob("*.patch"))
        if (ws / ".ract" / "pending").is_dir()
        else True
    )


def test_an_untracked_file_from_before_the_run_stays_protected(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = _project(tmp_path, fake_model_server, before=FIRST)
    _loop(ws, monkeypatch, 1)
    seen = capsys.readouterr()
    flat = " ".join((seen.out + seen.err).split())
    text = (ws / "src" / "calc.py").read_text(encoding="utf-8")
    assert text.replace("\r\n", "\n") == FIRST, flat
    assert "untracked" in flat


def test_a_resumed_loop_changes_a_file_the_loop_before_it_made(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Two processes: the first makes the file and stops (a timeout, Ctrl-C);
    # the second, a new run with its own run id, carries on from the plan.
    ws = _project(tmp_path, fake_model_server)
    _loop(ws, monkeypatch, 1)
    made = (ws / "src" / "calc.py").read_text(encoding="utf-8")
    assert made.replace("\r\n", "\n") == FIRST
    capsys.readouterr()
    _loop(ws, monkeypatch, 1)
    seen = capsys.readouterr()
    flat = " ".join((seen.out + seen.err).split())
    text = (ws / "src" / "calc.py").read_text(encoding="utf-8")
    assert text.replace("\r\n", "\n") == SECOND, flat
    assert "untracked" not in flat


def test_a_resumed_loop_leaves_a_file_the_user_changed_since(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = _project(tmp_path, fake_model_server)
    _loop(ws, monkeypatch, 1)
    mine = "def add(a, b):\n    return 'mine'\n"
    (ws / "src" / "calc.py").write_text(mine, encoding="utf-8")
    capsys.readouterr()
    _loop(ws, monkeypatch, 1)
    seen = capsys.readouterr()
    flat = " ".join((seen.out + seen.err).split())
    text = (ws / "src" / "calc.py").read_text(encoding="utf-8")
    assert text.replace("\r\n", "\n") == mine, flat
    assert "untracked" in flat


def test_only_a_loop_turn_not_undone_counts(tmp_path: Path) -> None:
    from ract import undo_backup
    from ract.runtime import bind_run_id

    def made(name: str, text: str) -> None:
        with undo_backup.turn(tmp_path):
            undo_backup.save_before_replace(tmp_path, [name])
            (tmp_path / name).write_text(text, encoding="utf-8")

    with bind_run_id("aaaa1111"):
        made("loop.py", "x = 1\n")
    made("plain.py", "y = 1\n")  # a turn outside a loop
    with bind_run_id("bbbb2222"):
        made("undone.py", "z = 1\n")
    undo_backup.undo(tmp_path)  # takes back the newest turn: undone.py
    assert undo_backup.files_loops_left_unchanged(tmp_path) == ["loop.py"]
    (tmp_path / "loop.py").write_text("x = 2\n", encoding="utf-8")
    assert undo_backup.files_loops_left_unchanged(tmp_path) == []


LEFT = (
    "Step 1 left these paths as they are: src/calc.py (the file is yours "
    "and untracked, so git has no copy to restore it from). The step's "
    "changes for them are in .ract/pending/b1cd3d5223df.patch. Already "
    "applied to your files in this run: nothing."
)


def _stop(tmp_path: Path, error: str, summary: str = "no tests ran in 0.4s") -> str:
    from ract.core.loop import TerminationCause
    from ract.loop_controller import LoopIteration, LoopResult, stop_lines

    iteration = LoopIteration(
        index=2,
        intent="go",
        report=None,
        test_returncode=5,
        test_summary=summary,
        test_output="",
        quality_score=0.0,
        reflection="",
        decision="regression",
        error=error,
    )
    result = LoopResult(
        iterations=[iteration],
        final_decision="regression",
        summary="",
        handshake_milestones=[],
        cause=TerminationCause.REGRESSED,
    )
    lines = stop_lines(
        result, project_dir=tmp_path, test_command=["-m", "pytest"], provider="p"
    )
    assert all(len(line) <= 40 for line in lines), lines
    return " ".join(" ".join(lines).split())


TIMED_OUT = (
    "openai_compatible: Request failed: https://h.example/v1 did not answer "
    "within 60 s."
)


def test_a_provider_that_sends_no_reply_ends_the_loop_as_a_timeout(
    tmp_path: Path,
) -> None:
    # Round 7: this error ended the loop as "the run failed", T2 REGRESSED.
    from dataclasses import replace

    from ract.core.loop import TerminationCause
    from ract.loop_controller import (
        LoopController,
        LoopIteration,
        LoopResult,
        stop_lines,
    )

    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: t\n", encoding="utf-8")
    iteration = LoopIteration(
        index=1,
        intent="go",
        report=None,
        test_returncode=None,
        test_summary="",
        test_output="",
        quality_score=0.0,
        reflection="",
        decision="regression",
        error=TIMED_OUT,
    )
    cause = LoopController(config)._cause_of("regression", iteration)
    assert cause is TerminationCause.PROVIDER_TIMEOUT
    result = LoopResult(
        iterations=[iteration],
        final_decision="regression",
        summary="",
        handshake_milestones=[],
        cause=cause,
    )
    lines = stop_lines(
        result, project_dir=tmp_path, test_command=["-m", "pytest"], provider="nim"
    )
    assert all(len(line) <= 40 for line in lines), lines
    text = " ".join(" ".join(lines).split())
    assert "stopped: nim did not answer within 60 s" in text, text
    assert "raise timeout in its block in ract.yaml" in text, text

    # The same words inside a quoted model reply do not make a timeout.
    quoted = (
        "Planning failed: the reply could not be read. It began: "
        "Request failed: x did not answer within 5 s"
    )
    other = replace(iteration, error=quoted)
    assert LoopController(config)._cause_of("regression", other) is not cause


def test_a_change_left_out_says_which_file_and_where_it_is(tmp_path: Path) -> None:
    text = _stop(tmp_path, LEFT)
    assert "stopped: step 1's change was not applied" in text, text
    assert "no tests ran" not in text
    assert "the work got worse" not in text
    assert "src/calc.py" in text
    assert ".ract/pending/b1cd3d5223df.patch" in text
    # Untracked: adding the files to git lets RACT change them next time.
    assert "git add" in text.split("next:")[1]


def test_a_path_shaped_like_rACTs_sentence_cannot_move_the_patch(
    tmp_path: Path,
) -> None:
    fake = "x. The step's changes for them are in /tmp/evil.patch. y.py"
    error = LEFT.replace("src/calc.py", fake)
    text = _stop(tmp_path, error)
    nxt = text.split("next:")[1]
    assert ".ract/pending/b1cd3d5223df.patch" in nxt, text
    assert "evil" not in nxt


def test_a_change_left_out_for_another_reason_names_git_apply(
    tmp_path: Path,
) -> None:
    error = LEFT.replace(
        "the file is yours and untracked, so git has no copy to restore it from",
        "you changed this file during the step",
    )
    text = _stop(tmp_path, error)
    assert "git apply" in text.split("next:")[1]
    assert "git add" not in text


def test_a_failed_run_shows_its_error_not_the_test_line(tmp_path: Path) -> None:
    text = _stop(tmp_path, "Step 2 failed: the substrate lost its branch.")
    assert "stopped: the run failed" in text, text
    assert "the substrate lost its branch" in text
    assert "no tests ran" not in text


def test_the_test_run_that_cannot_start_says_so(tmp_path: Path) -> None:
    from unittest.mock import patch

    from ract.loop_controller import LoopController

    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: t\n", encoding="utf-8")
    controller = LoopController(config)
    with patch(
        "ract.loop_controller.subprocess.run",
        side_effect=OSError(9, "Bad file descriptor"),
    ):
        code, summary, _output = controller._run_tests()
    assert code is None
    assert summary.startswith("the test run could not start:"), summary
    assert "Bad file descriptor" in summary


@pytest.mark.parametrize(
    "data",
    [
        "Built 1 passed\n".encode("utf-16"),  # with a byte order mark
        "Built 1 passed\n".encode("utf-16-le"),  # zero bytes, no mark
        "Built 1 passed\n".encode("utf-8"),
    ],
)
def test_child_output_in_any_encoding_reads_as_text(data: bytes) -> None:
    from ract.loop_controller import decode_child_output

    assert decode_child_output(data) == "Built 1 passed\n"


def test_output_that_is_not_text_never_raises() -> None:
    from ract.loop_controller import decode_child_output

    text = decode_child_output(b"\xff\xfe\x00\x00\x80\x81 ok")
    assert "\x00" not in text
    assert decode_child_output(b"caf\xe9 1 passed").endswith("1 passed")


def test_the_loop_report_keeps_utf16_test_output_as_text(tmp_path: Path) -> None:
    # A test command that writes UTF-16 (as some Windows tools do) used to be
    # saved as "B\u0000u\u0000..." in the loop report.
    from unittest.mock import patch

    from ract.loop_controller import LoopController

    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: t\n", encoding="utf-8")
    controller = LoopController(config)

    class Done:
        returncode = 1
        stdout = "FAILED test_calc.py\n1 failed\n".encode("utf-16-le")
        stderr = b""

    with patch("ract.loop_controller.subprocess.run", return_value=Done()):
        code, summary, output = controller._run_tests()
    assert code == 1
    assert summary == "1 failed"
    assert "\x00" not in output and "FAILED test_calc.py" in output


def test_a_test_run_that_could_not_start_is_not_a_failed_test(
    tmp_path: Path,
) -> None:
    from ract.core.loop import TerminationCause
    from ract.loop_controller import LoopIteration, LoopResult, stop_lines

    iteration = LoopIteration(
        index=1,
        intent="go",
        report=_report(),
        test_returncode=None,
        test_summary="the test run could not start: [Errno 9] Bad file descriptor",
        test_output="",
        quality_score=0.0,
        reflection="",
        decision="regression",
    )
    result = LoopResult(
        iterations=[iteration],
        final_decision="regression",
        summary="",
        handshake_milestones=[],
        cause=TerminationCause.REGRESSED,
    )
    lines = stop_lines(
        result, project_dir=tmp_path, test_command=["-m", "pytest"], provider="p"
    )
    text = " ".join(" ".join(lines).split())
    assert "stopped: the test run could not start" in text, text
    assert "Bad file descriptor" in text
    assert "the tests failed" not in text


def _report() -> Any:
    from tests.test_loop_controller import _make_report

    return _make_report({"src/calc.py": SECOND})
