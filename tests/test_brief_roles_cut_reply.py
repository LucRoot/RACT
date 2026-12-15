"""A brief cut at the output limit is no brief (output limits).

The fence and the dialect brief read the finish reason: "length" (or the server's
"max_tokens") or empty text gives no brief and confidence 0.0; a reply that
stopped is unchanged.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from ract.chestertons_fence import ChestertonsFence
from ract.legacy_whisperer import LegacyWhisperer
from ract.providers.base import ProviderAdapter
from ract.rooted import Rooted


class Provider(ProviderAdapter):
    def __init__(self, text: str, finish: str | None) -> None:
        super().__init__({})
        self._text, self._finish = text, finish

    @property
    def name(self) -> str:
        return "fake"

    def models(self) -> list[str]:
        return ["fake"]

    def capabilities(self) -> set[str]:
        return {"chat"}

    def complete(self, messages, *, model=None, max_tokens=512, temperature=0.3):
        choice: dict = {"message": {"content": self._text}}
        if self._finish is not None:
            choice["finish_reason"] = self._finish
        return Rooted(
            value={"choices": [choice]},
            assumption="fake",
            confidence=1.0,
            provenance=["fake"],
        )


def _fence(tmp_path: Path, provider: Provider):
    target = tmp_path / "legacy.py"
    target.write_text("def old_way():\n    pass\n", encoding="utf-8")
    fence = ChestertonsFence(tmp_path, provider)
    with patch.object(fence, "_run_git", return_value="abc123 fix race\n"):
        return fence.inspect(target)


def _brief(tmp_path: Path, provider: Provider):
    (tmp_path / "widget.py").write_text("class Widget:\n    pass\n", encoding="utf-8")
    return LegacyWhisperer(tmp_path, provider).brief("add state")


CUT_WORDS = ["length", "max_tokens", "MAX_TOKENS", "Length", "LENGTH"]


@pytest.mark.parametrize("finish", CUT_WORDS)
def test_a_cut_fence_brief_is_no_brief(finish: str, tmp_path: Path) -> None:
    result = _fence(tmp_path, Provider("It exists because of a race that", finish))
    assert not result.is_ok()
    assert result.confidence == 0.0
    assert "cut off at the output limit" in (result.error or "")


@pytest.mark.parametrize("finish", CUT_WORDS)
def test_a_cut_dialect_brief_is_no_brief(finish: str, tmp_path: Path) -> None:
    result = _brief(tmp_path, Provider("1. Imports are sorted and", finish))
    assert not result.is_ok()
    assert result.confidence == 0.0
    assert "cut off at the output limit" in (result.error or "")


@pytest.mark.parametrize(
    "word, expected",
    [
        ("MAX_TOKENS", "length"),
        ("Length", "length"),
        ("LENGTH", "length"),
        ("STOP", "stop"),
        ("Tool_Calls", "tool_calls"),
        ("weird", "unknown"),
    ],
)
def test_the_normalized_finish_word_ignores_case(word: str, expected: str) -> None:
    from ract.providers.model_reply import normalize

    body = {"choices": [{"message": {"content": "x"}, "finish_reason": word}]}
    assert normalize(body).finish_reason == expected


def test_an_empty_fence_reply_is_no_brief(tmp_path: Path) -> None:
    result = _fence(tmp_path, Provider("", "length"))
    assert not result.is_ok() and result.confidence == 0.0


def test_a_none_content_is_no_brief_not_a_crash(tmp_path: Path) -> None:
    provider = Provider(None, "stop")  # type: ignore[arg-type]
    assert not _brief(tmp_path, provider).is_ok()


@pytest.mark.parametrize("finish", ["stop", None, "STOP", "End_Turn"])
def test_a_reply_that_stopped_is_unchanged(finish: str | None, tmp_path: Path) -> None:
    fence = _fence(tmp_path, Provider("Handles a race.", finish))
    assert fence.is_ok() and fence.unwrap() == "Handles a race."
    assert fence.confidence == 0.8
    brief = _brief(tmp_path, Provider("Use Widget.", finish))
    assert brief.is_ok() and brief.unwrap() == "Use Widget."
    assert brief.confidence == 0.8
