"""Two guards on a model reply, driven through the executor.

1. A streamed file reply that reports a cut-off finish word and then a later
   chunk with `stop` is still cut: nothing is written (the live stream path,
   not only the helper that assembles a stream).
2. A diff reply may change only the step's own file. The write hold and the
   protected-file rules judge the step's file, so a diff that would change any
   other file (plain or `diff --git`) is refused whole and nothing is applied.
   The check reads the diff with the applier's own parser, so what is checked
   and what is written cannot disagree.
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


# ---- 2. a diff may change only the step's own file ---------------------------

OLD = "def f():\n    return 1\n"
PLAIN_OK = (
    "--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return 2\n"
)
GIT_OK = "diff --git a/a.py b/a.py\n" + PLAIN_OK
OTHER = "tests/test_x.py"
PLAIN_OTHER = PLAIN_OK.replace("a.py", OTHER)
GIT_OTHER = f"diff --git a/{OTHER} b/{OTHER}\n" + PLAIN_OTHER
TWO_FILES = PLAIN_OK + PLAIN_OTHER


def _project(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(OLD, encoding="utf-8", newline="\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / OTHER).write_text(OLD, encoding="utf-8", newline="\n")
    (tmp_path / "AGENTS.md").write_text(OLD, encoding="utf-8", newline="\n")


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


# ---- 3. the check and the applier read the diff the same way -----------------

BODY = "def f():\n    return 1\n"
HUNK = "@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return 2\n"


def _tree(tmp_path: Path, *names: str) -> None:
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(BODY, encoding="utf-8", newline="\n")


def _text(tmp_path: Path, name: str) -> str:
    return (tmp_path / name).read_text(encoding="utf-8")


def test_a_look_alike_git_header_cannot_retarget_the_hunk(tmp_path: Path) -> None:
    # The applier reads any line that starts with "diff --git" (with no space after
    # it), so the check must not skip such a line.
    _tree(tmp_path, "src/a.py", "tests/t.py")
    diff = (
        "diff --git a/src/a.py b/src/a.py\n"
        "diff --git-x diff --git a/tests/t.py b/tests/t.py\n" + HUNK
    )
    _execute(tmp_path, Reply(diff), "src/a.py")
    assert _text(tmp_path, "tests/t.py") == BODY
    assert _text(tmp_path, "src/a.py") == BODY


def test_a_look_alike_header_with_a_tab_cannot_retarget_the_hunk(
    tmp_path: Path,
) -> None:
    _tree(tmp_path, "src/a.py", "tests/t.py")
    diff = (
        "diff --git a/src/a.py b/src/a.py\n"
        "diff --git\tdiff --git a/tests/t.py b/tests/t.py\n" + HUNK
    )
    _execute(tmp_path, Reply(diff), "src/a.py")
    assert _text(tmp_path, "tests/t.py") == BODY


def test_a_plus_header_naming_a_folder_called_a_is_not_the_step_file(
    tmp_path: Path,
) -> None:
    # The applier strips "a/" only from a --- line and "b/" only from a +++ line, so
    # "+++ a/src/a.py" means the file a/src/a.py (a vendored copy), not src/a.py.
    _tree(tmp_path, "src/a.py", "a/src/a.py")
    _execute(tmp_path, Reply("--- a/src/a.py\n+++ a/src/a.py\n" + HUNK), "src/a.py")
    assert _text(tmp_path, "a/src/a.py") == BODY
    assert _text(tmp_path, "src/a.py") == BODY


def test_a_look_alike_header_in_a_plain_diff_cannot_reach_agents_md(
    tmp_path: Path,
) -> None:
    _tree(tmp_path, "src/a.py", "AGENTS.md")
    diff = (
        "--- a/src/a.py\n+++ b/src/a.py\n"
        "diff --git-x diff --git a/AGENTS.md b/AGENTS.md\n" + HUNK
    )
    _execute(tmp_path, Reply(diff), "src/a.py")
    assert _text(tmp_path, "AGENTS.md") == BODY


def test_a_removed_line_that_reads_like_a_header_does_not_refuse_a_valid_diff(
    tmp_path: Path,
) -> None:
    sql = tmp_path / "src" / "q.sql"
    sql.parent.mkdir(parents=True)
    sql.write_text("-- note\nselect 1;\n", encoding="utf-8", newline="\n")
    diff = "--- a/src/q.sql\n+++ b/src/q.sql\n@@ -1,2 +1,1 @@\n--- note\n select 1;\n"
    _execute(tmp_path, Reply(diff), "src/q.sql")
    assert sql.read_text(encoding="utf-8") == "select 1;\n"


def test_a_file_name_with_spaces_is_applied_for_the_step_file(tmp_path: Path) -> None:
    _tree(tmp_path, "docs/my file.py")
    diff = (
        "diff --git a/docs/my file.py b/docs/my file.py\n"
        "--- a/docs/my file.py\n+++ b/docs/my file.py\n" + HUNK
    )
    _execute(tmp_path, Reply(diff), "docs/my file.py")
    assert "return 2" in _text(tmp_path, "docs/my file.py")


@pytest.mark.parametrize("expected", ["./src/a.py", "src\\a.py", "src/a.py"])
def test_the_step_file_may_be_spelled_in_other_ways(
    tmp_path: Path, expected: str
) -> None:
    _tree(tmp_path, "src/a.py")
    _execute(tmp_path, Reply("--- a/src/a.py\n+++ b/src/a.py\n" + HUNK), expected)
    assert "return 2" in _text(tmp_path, "src/a.py")


def test_a_diff_with_no_hunk_applies_nothing_and_is_refused(tmp_path: Path) -> None:
    _tree(tmp_path, "src/a.py")
    _execute(tmp_path, Reply("diff --git a/src/a.py b/src/a.py\n"), "src/a.py")
    assert _text(tmp_path, "src/a.py") == BODY


def test_hunk_targets_lists_what_apply_diff_would_write(tmp_path: Path) -> None:
    _tree(tmp_path, "src/a.py", "tests/t.py")
    applier = DiffApplier(tmp_path)
    one = applier.hunk_targets("--- a/src/a.py\n+++ b/src/a.py\n" + HUNK)
    assert [p.name for p in one] == ["a.py"] and one[0].parent.name == "src"
    two = applier.hunk_targets(
        "--- a/src/a.py\n+++ b/src/a.py\n"
        + HUNK
        + "--- a/tests/t.py\n+++ b/tests/t.py\n"
        + HUNK
    )
    assert [p.parent.name for p in two] == ["src", "tests"]
    assert applier.hunk_targets("no diff here") == []
    # Listing the targets writes nothing.
    assert _text(tmp_path, "src/a.py") == BODY and _text(tmp_path, "tests/t.py") == BODY


@pytest.mark.parametrize("name", ["fix.patch", "notes/change.diff", "FIX.PATCH"])
def test_a_patch_file_step_writes_the_diff_text_as_the_file(
    tmp_path: Path, name: str
) -> None:
    (tmp_path / "a.py").write_text(OLD, encoding="utf-8", newline="\n")
    _execute(tmp_path, Reply(PLAIN_OK), name)
    assert (tmp_path / name).read_text(encoding="utf-8").startswith("--- a/a.py")
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == OLD
