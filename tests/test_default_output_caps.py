"""The harness sends no default output cap (output limits, proposal A).

A cap the user sets in ract.yaml is still sent. The small caps of the bounded
calls (the advisory reviewer, the capability probes, the setup health check)
are still sent. Every other literal the harness passes is "no cap".
"""

from __future__ import annotations

import pytest

from ract import provider_presets
from ract.providers.local_http_provider import LocalHttpProvider
from ract.providers.openai_provider import OpenAICompatibleProvider
from ract.providers.router import _ADAPTER_CLASSES

MSGS = [{"role": "user", "content": "hi"}]
HARNESS_LITERALS = [1024, 512, 256, 4096]
BOUNDED_LITERALS = [200, 8, 32]


def _payload(provider, requested: int, stream: bool = False) -> dict:
    return provider._build_payload(
        MSGS, model=None, max_tokens=requested, temperature=0.2, stream=stream
    )


@pytest.mark.parametrize("literal", HARNESS_LITERALS)
@pytest.mark.parametrize("stream", [False, True])
def test_hosted_provider_sends_no_cap_for_a_harness_literal(literal, stream):
    provider = OpenAICompatibleProvider({"url": "http://x/v1", "api_key": "k"})
    assert "max_tokens" not in _payload(provider, literal, stream)


@pytest.mark.parametrize("literal", BOUNDED_LITERALS)
def test_hosted_provider_keeps_the_small_caps_of_bounded_calls(literal):
    provider = OpenAICompatibleProvider({"url": "http://x/v1", "api_key": "k"})
    assert _payload(provider, literal)["max_tokens"] == literal


@pytest.mark.parametrize("literal", HARNESS_LITERALS + BOUNDED_LITERALS)
def test_a_configured_cap_is_sent_for_every_call(literal):
    provider = OpenAICompatibleProvider(
        {"url": "http://x/v1", "api_key": "k", "max_tokens": 300}
    )
    assert _payload(provider, literal)["max_tokens"] == 300


@pytest.mark.parametrize("literal", HARNESS_LITERALS + BOUNDED_LITERALS)
def test_a_configured_none_sends_no_cap_even_for_a_bounded_call(literal):
    provider = OpenAICompatibleProvider(
        {"url": "http://x/v1", "api_key": "k", "max_tokens": "none"}
    )
    assert "max_tokens" not in _payload(provider, literal)


def test_self_hosted_sends_no_cap_by_default():
    provider = LocalHttpProvider({"url": "http://127.0.0.1:8080/v1"})
    assert "max_tokens" not in _payload(provider, 1024)


def test_every_hosted_preset_sends_no_cap_for_a_plan_request():
    """The request body of each preset carries no max_tokens for a plan call."""
    for name, preset in provider_presets.PRESETS.items():
        for slot in preset["providers"].values():
            cls = _ADAPTER_CLASSES[slot["adapter"]]
            provider = cls({**slot, "api_key": "k"})
            assert "max_tokens" not in _payload(provider, 1024), name
            assert "max_tokens" not in _payload(provider, 1024, True), name


def test_no_adapter_or_preset_encodes_a_required_cap():
    """The code names no API that rejects a call without max_tokens.

    If one is added, this test must be replaced by a check that its adapter
    sends the model's documented largest output value.
    """
    assert set(_ADAPTER_CLASSES) == {
        "openai",
        "openai_compatible",
        "local_http",
        "local",
        "internal",
    }
    for preset in provider_presets.PRESETS.values():
        for slot in preset["providers"].values():
            assert "max_tokens" not in slot
