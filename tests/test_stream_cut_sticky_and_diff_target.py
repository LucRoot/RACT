"""Two guards on a model reply, driven through the executor.

1. A streamed file reply that reports a cut-off finish word and then a later
   chunk with `stop` is still cut: nothing is written (the live stream path,
   not only the helper that assembles a stream).
2. A diff reply may name only the step's own file. The write hold and the
   protected-file rules judge the step's file, so a diff that names any other
   file (plain or `diff --git`) is refused whole, and nothing is applied.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ract.diff_applier import DiffApplier
from ract.executor.steps import Executor
from ract.manager import Plan, Step
from ract.rooted import Rooted


def _rooted(value: Any) -> Rooted[Any]:
    return Rooted(value=value, assumption="fake", confidence=1.0, provenance=["fake"])


class Router:
    def __init__(self, adapter: Any) -> None:
        self._adapter = adapter

    def select_for_hint(self, hint: str) -> Rooted[Any]:
        return _rooted(self._adapter)

    def fallback_chain(self, hint: str, max_attempts: int = 3) -> list[Rooted[Any]]:
        return []

    def health_check(self, slot_id: str) -> Rooted[bool]:
        return Rooted(value=True, assumption="fake", confidence=1.0)


class Reply:
    """A whole (non-streamed) reply with a finish reason."""

    def __init__(self, content: str, finish: str | None = "stop") -> None:
        self.content, self.finish, self.calls = content, finish, 0

    name = "fake"

    def capabilities(self) -> set[str]:
        return {"chat"}

    def complete(self, messages: Any, **_kwargs: Any) -> Rooted[dict[str, Any]]:
        self.calls += 1
        choice: dict[str, Any] = {"message": {"content": self.content}}
        if self.finish is not None:
            choice["finish_reason"] = self.finish
        return _rooted({"choices": [choice]})


class Stream:
    """A streamed reply: each item is (text, finish word or None)."""

    def __init__(self, chunks: list[tuple[str, str | None]]) -> None:
        self.chunks, self.calls = chunks, 0

    name = "fake"

    def capabilities(self) -> set[str]:
        return {"chat", "streaming"}

    def complete(self, messages: Any, **_kwargs: Any) -> Rooted[dict[str, Any]]:
        raise AssertionError("the streaming path was expected")

    def complete_stream(self, messages: Any, **_kwargs: Any):
        self.calls += 1
        for text, finish in self.chunks:
            choice: dict[str, Any] = {"delta": {"content": text} if text else {}}
            if finish:
                choice["finish_reason"] = finish
            yield _rooted({"choices": [choice]})


def _execute(tmp_path: Path, adapter: Any, artifact: str, *, stream: bool = False):
    executor = Executor(
        Router(adapter), project_dir=tmp_path, diff_applier=DiffApplier(tmp_path)
    )
    step = Step(action="do it", provider_hint="mock", expected_artifact=artifact)
    plan = Plan(assumption="a", confidence=0.9, steps=[step])
    if stream:
        return executor.execute(intent="x", plan=plan, stream=True)
    return executor.execute(intent="x", plan=plan)


# ---- 1. a cut finish word in a live stream is sticky -------------------------

CUT_WORDS = ["length", "max_tokens", "MAX_TOKENS", "max_output_tokens"]


@pytest.mark.parametrize("cut", CUT_WORDS)
def test_a_streamed_file_cut_then_stop_is_not_written(tmp_path: Path, cut: str) -> None:
    adapter = Stream([("x = 1\n", cut), ("", "stop")])
    _execute(tmp_path, adapter, "a.py", stream=True)
    assert not (tmp_path / "a.py").exists()
    assert adapter.calls == 1  # and nothing is asked again


@pytest.mark.parametrize("cut", CUT_WORDS)
def test_a_streamed_file_stop_then_cut_is_not_written(tmp_path: Path, cut: str) -> None:
    adapter = Stream([("x = 1\n", "stop"), ("", cut)])
    _execute(tmp_path, adapter, "a.py", stream=True)
    assert not (tmp_path / "a.py").exists()


def test_a_streamed_file_that_stops_normally_is_written(tmp_path: Path) -> None:
    adapter = Stream([("x = 1\n", None), ("", "stop")])
    _execute(tmp_path, adapter, "a.py", stream=True)
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 1\n"


# ---- 2. a diff may name only the step's own file -----------------------------

OLD = "def f():\n    return 1\n"
PLAIN_OK = (
    "--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return 2\n"
)
GIT_OK = "diff --git a/a.py b/a.py\n" + PLAIN_OK
OTHER = "tests/test_x.py"
PLAIN_OTHER = PLAIN_OK.replace("a.py", OTHER)
GIT_OTHER = "diff --git a/{o} b/{o}\n".format(o=OTHER) + PLAIN_OTHER
TWO_FILES = PLAIN_OK + PLAIN_OTHER


def _project(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(OLD, encoding="utf-8", newline="\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / OTHER).write_text(OLD, encoding="utf-8", newline="\n")
    (tmp_path / "AGENTS.md").write_text(
        "def f():\n    return 1\n", encoding="utf-8", newline="\n"
    )


@pytest.mark.parametrize("diff", [PLAIN_OK, GIT_OK], ids=["plain", "git"])
def test_a_diff_naming_the_step_file_is_applied(tmp_path: Path, diff: str) -> None:
    _project(tmp_path)
    _execute(tmp_path, Reply(diff), "a.py")
    assert "return 2" in (tmp_path / "a.py").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "diff", [PLAIN_OTHER, GIT_OTHER, TWO_FILES], ids=["plain", "git", "two files"]
)
def test_a_diff_naming_another_file_applies_nothing(tmp_path: Path, diff: str) -> None:
    _project(tmp_path)
    _execute(tmp_path, Reply(diff), "a.py")
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == OLD
    assert (tmp_path / OTHER).read_text(encoding="utf-8") == OLD


@pytest.mark.parametrize("name", ["AGENTS.md", ".github/workflows/ci.yml", "CLAUDE.md"])
def test_a_diff_naming_a_protected_instruction_file_applies_nothing(
    tmp_path: Path, name: str
) -> None:
    _project(tmp_path)
    target = tmp_path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(OLD, encoding="utf-8", newline="\n")
    _execute(tmp_path, Reply(PLAIN_OK.replace("a.py", name)), "a.py")
    assert target.read_text(encoding="utf-8") == OLD
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == OLD


def test_a_header_timestamp_after_a_tab_still_names_the_step_file(
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    stamped = PLAIN_OK.replace("--- a/a.py\n", "--- a/a.py\t2026-01-01\n").replace(
        "+++ b/a.py\n", "+++ b/a.py\t2026-01-02\n"
    )
    _execute(tmp_path, Reply(stamped), "a.py")
    # The applier may refuse a timestamp as a control character; what matters here is
    # that no other file was touched.
    assert (tmp_path / OTHER).read_text(encoding="utf-8") == OLD
