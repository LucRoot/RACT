"""Output limits: the hints name a self-hosted server's own limit, and a replay
of a recording with no output cap sends no cap."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from ract.providers.openai_provider import OpenAICompatibleProvider
from ract.session_turn import hint_for
from ract.trace.replay_run import Call, _run_call

CUT_ERRORS = [
    "Step 1's reply for a.py was cut off (finish reason length). "
    "It is void: nothing was written.",
    "The reply was cut off at the output limit: nothing was finished.",
    "The model hit its output limit (finish_reason=length) before finishing.",
]


@pytest.mark.parametrize("error", CUT_ERRORS)
def test_the_cut_hints_name_the_server_limit_and_max_tokens(error: str) -> None:
    hint = hint_for(error)
    assert "max_tokens" in hint
    assert "--n-predict" in hint
    assert "context size" in hint


def test_the_no_finish_reason_hint_says_what_to_ask_for() -> None:
    hint = hint_for(
        "Step 1's reply for a.py was not used: the provider gave no finish "
        "reason, so the diff cannot be shown complete. Nothing was written."
    )
    assert "ask for the whole file instead of a diff" in hint
    assert "use a provider that reports why it stopped" in hint


def _adapter(config: dict[str, Any]) -> tuple[OpenAICompatibleProvider, list[dict]]:
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    adapter = OpenAICompatibleProvider(
        {"url": "http://127.0.0.1:9/v1", "model": "m", **config}
    )
    adapter._client = httpx.Client(transport=httpx.MockTransport(handler))
    return adapter, sent


def _call(max_tokens: int | None) -> Call:
    return Call(
        requests=[],
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=max_tokens,
    )


def test_a_replay_of_an_uncapped_recording_sends_no_cap_on_a_hosted_adapter() -> None:
    adapter, sent = _adapter({})
    assert _run_call(_call(None), adapter) is False
    assert "max_tokens" not in sent[0]
    # The adapter's own setting is put back: the next capped call sends its cap.
    assert _run_call(_call(77), adapter) is False
    assert sent[1]["max_tokens"] == 77


def test_a_replay_of_a_recording_made_with_the_old_1024_literal_sends_1024() -> None:
    """A run recorded before the default cap was dropped still replays.

    The replay asks with the cap the recorded body had, so the request is the
    recorded one and the hosted adapter's server accepts it (here a mock that
    answers 200).
    """
    adapter, sent = _adapter({})
    assert _run_call(_call(1024), adapter) is False
    assert sent[0]["max_tokens"] == 1024
    assert adapter._max_tokens_configured is False
    # The next uncapped recording still sends no cap.
    assert _run_call(_call(None), adapter) is False
    assert "max_tokens" not in sent[1]


def test_a_replay_of_a_capped_recording_sends_the_recorded_cap() -> None:
    adapter, sent = _adapter({})
    _run_call(_call(300), adapter)
    assert sent[0]["max_tokens"] == 300


def test_a_cap_set_in_the_provider_block_is_still_sent_so_it_shows_as_divergence() -> (
    None
):
    adapter, sent = _adapter({"max_tokens": 50})
    _run_call(_call(None), adapter)
    assert sent[0]["max_tokens"] == 50
    assert adapter._max_tokens_configured is True
    assert adapter._max_tokens_override == 50
