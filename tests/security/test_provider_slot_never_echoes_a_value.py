"""A provider slot whose settings cannot be used is named by its field, never
by a value from the file: a key pasted into the wrong field would be shown."""

from __future__ import annotations

import pytest

from ract import config_errors
from ract.providers.router import ProviderRouter

SENTINEL = "ZQsentinelKEYabcdefghijkl"


def _slot(**fields: object) -> dict[str, object]:
    slot: dict[str, object] = {
        "adapter": "openai_compatible",
        "base_url": "http://127.0.0.1:9/v1",
        "model": "m",
        "api_key": "x",
    }
    slot.update(fields)
    return slot


@pytest.mark.parametrize(
    "fields, named",
    [
        ({"timeout": SENTINEL}, "'timeout'"),
        ({"max_retries": SENTINEL}, "'max_retries'"),
        ({"retry_delay": f"a'b\\{SENTINEL}"}, "'retry_delay'"),
        ({"adapter": SENTINEL}, "Unknown provider adapter"),
        ({"adapter": [SENTINEL]}, "Unknown provider adapter"),
        ({"adapter": {"x": SENTINEL}}, "Unknown provider adapter"),
        ({"max_tokens": {SENTINEL: None}}, "'max_tokens'"),
        ({"max_tokens": {SENTINEL: 1}}, "'max_tokens'"),
        ({"max_retries": SENTINEL + " " + "z" * 300}, "'max_retries'"),
        ({"timeout": SENTINEL.encode()}, "'timeout'"),
        ({"timeout": [[SENTINEL]]}, "'timeout'"),
        ({"retry_delay": "Q7"}, "'retry_delay'"),
        ({"reasoning_effort": SENTINEL}, "'reasoning_effort'"),
        ({"rate_limit": {"capacity": SENTINEL, "refill_rate_per_sec": 1}}, "capacity"),
    ],
)
def test_the_slot_error_names_the_field_not_the_value(
    fields: dict[str, object], named: str
) -> None:
    result = ProviderRouter({"m": _slot(**fields)}).get_adapter("m")
    assert not result.is_ok()
    words = f"{result.error} {result.assumption}"
    assert SENTINEL not in words, words
    assert named in words, words
    assert config_errors.is_config_problem(result.error or "")


def test_a_near_adapter_name_is_suggested() -> None:
    result = ProviderRouter({"m": _slot(adapter="openai_compatable")}).get_adapter("m")
    assert "did you mean openai_compatible?" in (result.error or "")
    assert "openai_compatable" not in (result.error or "")


def test_racts_own_words_are_kept() -> None:
    words = config_errors.slot_misconfigured(
        "m",
        config_errors.ConfigValueError("reasoning_effort must be one of: low, high"),
        _slot(),
    )
    assert words.endswith("reasoning_effort must be one of: low, high")


@pytest.mark.parametrize("value", ["Q7", "ab", {"Q7": 1}, b"Q7"])
def test_any_other_error_text_is_never_printed(value: object) -> None:
    # A short value the field search may not find: still only a fixed sentence.
    words = config_errors.slot_misconfigured(
        "m", ValueError(f"could not convert string to float: {value!r}"), _slot()
    )
    assert "Q7" not in words and "ab" not in words.split("slot")[-1]
    assert words.endswith("(ValueError)")


def test_a_value_inside_a_list_is_found() -> None:
    words = config_errors.slot_misconfigured(
        "m", TypeError(f"bad [{SENTINEL!r}]"), _slot(headers=[SENTINEL])
    )
    assert SENTINEL not in words
    assert "'headers'" in words
