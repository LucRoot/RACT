"""A reply with no recognised complete stop is never trusted (output limits).

In-process runs of the executor with a fake adapter whose reply carries a chosen
finish reason. A diff cut inside a hunk applies nothing; a file that parses is
written but marked unverified in the step's assumption (the report), whether or
not a session is listening; a recognised stop is unmarked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ract import turn_context
from ract.diff_applier import DiffApplier
from ract.executor.steps import Executor
from ract.manager import Plan, Step
from ract.rooted import Rooted

MARK = "unverified: the provider gave no finish reason"


class Adapter:
    """Returns the same reply each time, with the finish reason given."""

    def __init__(self, content: str, finish: str | None) -> None:
        self.content, self.finish, self.calls = content, finish, 0

    @property
    def name(self) -> str:
        return "fake"

    def capabilities(self) -> set[str]:
        return {"chat"}

    def complete(self, messages: Any, **_kwargs: Any) -> Rooted[dict[str, Any]]:
        self.calls += 1
        choice: dict[str, Any] = {"message": {"content": self.content}}
        if self.finish is not None:
            choice["finish_reason"] = self.finish
        return Rooted(
            value={"choices": [choice]},
            assumption="fake",
            confidence=1.0,
            provenance=["fake"],
        )


class Router:
    def __init__(self, adapter: Adapter) -> None:
        self._adapter = adapter

    def select_for_hint(self, hint: str) -> Rooted[Any]:
        return Rooted(
            value=self._adapter,
            assumption="fake",
            confidence=1.0,
            provenance=["fake"],
        )

    def fallback_chain(self, hint: str, max_attempts: int = 3) -> list[Rooted[Any]]:
        return []

    def health_check(self, slot_id: str) -> Rooted[bool]:
        return Rooted(value=True, assumption="fake", confidence=1.0)


def _run(tmp_path: Path, name: str, content: str, finish: str | None):
    adapter = Adapter(content, finish)
    executor = Executor(
        Router(adapter), project_dir=tmp_path, diff_applier=DiffApplier(tmp_path)
    )
    step = Step(action="change it", provider_hint="mock", expected_artifact=name)
    plan = Plan(assumption="a", confidence=0.9, steps=[step])
    return executor.execute(intent="change", plan=plan), adapter


def _assumptions(result: Any) -> str:
    return " | ".join(result.unwrap().assumptions)


BEFORE = "def f():\n    x = 1\n    y = 2\n    return x + y\n"
WHOLE_DIFF = (
    "diff --git a/a.py b/a.py\n"
    "@@ -1,4 +1,4 @@\n"
    " def f():\n"
    "-    x = 1\n"
    "-    y = 2\n"
    "+    x = 10\n"
    "+    y = 20\n"
    "     return x + y\n"
)
DIFFS = {
    "complete": WHOLE_DIFF,
    "no-count header": WHOLE_DIFF.replace("@@ -1,4 +1,4 @@", "@@ -1 +1 @@"),
    "cut inside its last line": WHOLE_DIFF[: WHOLE_DIFF.rindex("return") + 3],
    "cut inside a hunk": (
        "diff --git a/a.py b/a.py\n@@ -1,4 +1,5 @@\n def f():\n-    x = 1\n-    y = 2\n"
    ),
    "cut between hunks": (WHOLE_DIFF + "@@ -9,2 +9,2 @@\n"),
    "cut after a second file header": (
        WHOLE_DIFF + "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n"
    ),
}


@pytest.mark.parametrize("finish", ["", None, "weird"])
@pytest.mark.parametrize("kind", sorted(DIFFS))
def test_a_diff_with_no_recognised_stop_is_never_applied(
    kind: str, finish: str | None, tmp_path: Path
) -> None:
    target = tmp_path / "a.py"
    target.write_text(BEFORE, encoding="utf-8")
    result, adapter = _run(tmp_path, "a.py", DIFFS[kind], finish)
    assert not result.is_ok()
    # Nothing was reported as cut, so the words say "no finish reason given".
    assert "finish reason" in (result.error or "")
    assert "was cut off" not in (result.error or "")
    assert "the diff cannot be shown complete" in (result.error or "")
    # The advice fits the cause: raising max_tokens cannot help here.
    assert "ask for the whole file instead of a diff" in (result.hint or "")
    assert "reports why it stopped" in (result.hint or "")
    assert "max_tokens" not in (result.hint or "")
    assert target.read_text(encoding="utf-8") == BEFORE
    assert adapter.calls == 1  # one request, never asked again


@pytest.mark.parametrize("finish", ["stop", "end_turn", "STOP"])
def test_a_complete_diff_with_a_recognised_stop_applies(
    finish: str, tmp_path: Path
) -> None:
    target = tmp_path / "a.py"
    target.write_text(BEFORE, encoding="utf-8")
    result, adapter = _run(tmp_path, "a.py", WHOLE_DIFF, finish)
    assert result.is_ok(), result.error
    assert "x = 10" in target.read_text(encoding="utf-8")
    assert "unverified" not in _assumptions(result)
    assert adapter.calls == 1


def test_a_complete_diff_with_stop_is_applied_unmarked_even_if_it_miscounts(
    tmp_path: Path,
) -> None:
    target = tmp_path / "a.py"
    target.write_text(BEFORE, encoding="utf-8")
    miscounted = WHOLE_DIFF.replace("@@ -1,4 +1,4 @@", "@@ -1,9 +1,9 @@")
    result, _ = _run(tmp_path, "a.py", miscounted, "stop")
    assert result.is_ok(), result.error
    assert "x = 10" in target.read_text(encoding="utf-8")
    assert "unverified" not in _assumptions(result)


CUT_BUT_PARSES = {
    "conf/x.yaml": "name: notes\nitems:\n  - 1\n  - 2\n",
    "conf/x.toml": 'name = "notes"\n[tab]\nvalue = 2\n',
    "conf/x.ini": "[s]\nk = v\n",
    "src/x.py": 'NAME = "notes"\nVALUES = [1, 2, 3]\n',
    "conf/multi.yaml": "a: 1\n---\nb: 2\n",
    "docs/x.md": "# Notes\n\nSome text\n",
}


@pytest.mark.parametrize("name", sorted(CUT_BUT_PARSES))
@pytest.mark.parametrize("finish", ["", None])
def test_a_file_that_parses_is_written_but_always_marked_unverified(
    name: str, finish: str | None, tmp_path: Path
) -> None:
    result, _ = _run(tmp_path, name, CUT_BUT_PARSES[name], finish)
    assert result.is_ok(), result.error
    assert (tmp_path / name).read_text(encoding="utf-8") == CUT_BUT_PARSES[name]
    assert MARK in _assumptions(result)


@pytest.mark.parametrize("name", sorted(CUT_BUT_PARSES))
@pytest.mark.parametrize("finish", ["stop", "STOP", "end_turn"])
def test_a_recognised_stop_is_not_marked(
    name: str, finish: str, tmp_path: Path
) -> None:
    result, _ = _run(tmp_path, name, CUT_BUT_PARSES[name], finish)
    assert result.is_ok(), result.error
    assert "unverified" not in _assumptions(result)


def test_the_mark_is_in_the_report_when_no_session_listens(tmp_path: Path) -> None:
    turn_context.bind(None, None)
    assert not turn_context.has_reporter()
    result, _ = _run(tmp_path, "docs/x.md", "# Notes\n", None)
    assert MARK in _assumptions(result)


def test_a_cut_answer_is_recorded_as_cut_in_the_report(tmp_path: Path) -> None:
    turn_context.bind(None, None)
    result, _ = _run(tmp_path, "", "The module does one thing and", "length")
    assert result.is_ok(), result.error
    # The one phrase the notice and the verdict use.
    assert "this reply is cut off" in _assumptions(result)


def test_an_answer_that_stopped_is_recorded_plainly(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, "", "The module does one thing.", "stop")
    assert result.is_ok(), result.error
    assert "cut off" not in _assumptions(result)


def test_a_cut_answer_with_max_tokens_is_recorded_as_cut(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, "", "The module does one thing and", "max_tokens")
    assert "cut off" in _assumptions(result)
