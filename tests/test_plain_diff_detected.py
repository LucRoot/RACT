"""A plain unified diff (`---` then `+++` headers, no `diff --git` line) is recognised as a diff.

The check used `"+++ " in lines[:2]`, a list membership test that never matched
a real `+++ b/file` line, so a plain diff was written as file text and the rule
that a diff with no complete stop is never applied did not cover it.
"""

from __future__ import annotations

import pytest

from ract.executor.steps import Executor

_looks_like_diff = Executor._looks_like_diff

PLAIN = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n"
GIT = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n"


@pytest.mark.parametrize(
    "text",
    [
        PLAIN,
        GIT,
        "--- a/x\n+++ b/x\n",
        "--- app.py\t2026-01-01\n+++ app.py\t2026-01-02\n@@ -1 +1 @@\n-a\n+b\n",
        "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+x\n",
        "--- a/x\r\n+++ b/x\r\n@@ -1 +1 @@\r\n-a\r\n+b\r\n",
    ],
)
def test_a_unified_diff_is_recognised(text: str) -> None:
    assert _looks_like_diff(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "--- a/x\n",
        "--- a/x",
        "--- a note, not a diff\nsome text\n+++ later\n",
        "+++ b/x\n--- a/x\n",
        "# heading\n--- a/x\n+++ b/x\n",
        "plain text\n+++ b/x\n",
        "x = 1\n--- y\n",
        "---\ntitle: front matter\n---\n",
        "--- a/x\n\n+++ b/x\n",
    ],
)
def test_other_text_is_not_a_diff(text: str) -> None:
    assert _looks_like_diff(text) is False
