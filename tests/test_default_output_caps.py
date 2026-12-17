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


def _slot_provider(slot):
    return _ADAPTER_CLASSES[slot["adapter"]]({**slot, "api_key": "k"})


def test_every_preset_but_the_cap_required_one_sends_no_cap_for_a_plan_request():
    """The request body of each preset carries no max_tokens for a plan call."""
    for name, preset in provider_presets.PRESETS.items():
        for slot in preset["providers"].values():
            if name == "anthropic":
                continue
            provider = _slot_provider(slot)
            assert "max_tokens" not in _payload(provider, 1024), name
            assert "max_tokens" not in _payload(provider, 1024, True), name


@pytest.mark.parametrize("stream", [False, True])
def test_the_anthropic_preset_keeps_the_harness_value(stream):
    """Its API may require a cap and the code does not know a better value."""
    provider = _slot_provider(
        provider_presets.PRESETS["anthropic"]["providers"]["anthropic"]
    )
    assert _payload(provider, 1024, stream)["max_tokens"] == 1024
    assert _payload(provider, 4096, stream)["max_tokens"] == 4096


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("https://api.anthropic.com./v1", True),
        ("https://API.Anthropic.com/v1", True),
        ("https://api.anthropic.com.evil.test/v1", False),
        ("https://api.anthropic.com@evil.test/v1", False),
    ],
)
def test_the_cap_host_check_reads_the_parsed_host(url, kept):
    """A trailing dot or upper case names the same host; look-alikes do not."""
    provider = OpenAICompatibleProvider({"url": url, "api_key": "k"})
    assert ("max_tokens" in _payload(provider, 1024)) is kept


@pytest.mark.parametrize("url", ["http://[bad", "https://[api.anthropic.com/v1"])
@pytest.mark.parametrize("stream", [False, True])
def test_a_malformed_url_is_an_unknown_host_and_never_raises(url, stream):
    """The host check reads the URL; a URL it cannot parse sends no cap."""
    provider = OpenAICompatibleProvider({"url": url, "api_key": "k"})
    assert provider._cap_may_be_required() is False
    assert "max_tokens" not in _payload(provider, 1024, stream)
    assert _payload(provider, 200, stream)["max_tokens"] == 200


def test_the_anthropic_host_still_obeys_a_configured_cap():
    slot = provider_presets.PRESETS["anthropic"]["providers"]["anthropic"]
    capped = _ADAPTER_CLASSES["openai"]({**slot, "api_key": "k", "max_tokens": 300})
    assert _payload(capped, 1024)["max_tokens"] == 300
    off = _ADAPTER_CLASSES["openai"]({**slot, "api_key": "k", "max_tokens": "none"})
    assert "max_tokens" not in _payload(off, 1024)


@pytest.mark.parametrize("stream", [False, True])
def test_a_hosted_body_has_no_cap_field_of_any_name(stream):
    """No max_tokens as null or 0 either: the field is not in the body at all."""
    import json

    provider = OpenAICompatibleProvider({"url": "http://x/v1", "api_key": "k"})
    text = json.dumps(_payload(provider, 1024, stream))
    for name in (
        "max_tokens",
        "max_output_tokens",
        "max_completion_tokens",
        "n_predict",
        "num_predict",
    ):
        assert name not in text


def test_no_adapter_or_preset_sets_a_cap_of_its_own():
    """No preset sets max_tokens; the one host that may need a cap is named.

    A host in the cap-required set keeps the harness value (see the tests
    above). The model's largest output value is not known to the code.
    """
    from ract.providers.openai_provider import _CAP_MAY_BE_REQUIRED_HOSTS

    assert _CAP_MAY_BE_REQUIRED_HOSTS == frozenset({"api.anthropic.com"})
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


class _Stop(Exception):
    """Ends the request once the payload has been built."""


def _milestone_payload(provider) -> dict:
    """The payload the milestone request builds, without sending it."""
    from unittest.mock import patch

    from ract.manager import Manager

    seen: dict = {}
    real = provider._build_payload

    def capture(*args, **kwargs):
        seen.update(real(*args, **kwargs))
        raise _Stop

    with patch.object(provider, "_build_payload", side_effect=capture):
        with pytest.raises(_Stop):
            Manager(provider, "You are the manager.").ask_text("plan it")
    return seen


def test_the_milestone_request_sends_no_output_cap_to_a_hosted_provider():
    # A thinking model spends its output on reasoning first; a fixed cap on
    # the milestone request cuts it (output limits belong on the input side).
    provider = OpenAICompatibleProvider({"url": "http://x/v1", "api_key": "k"})
    payload = _milestone_payload(provider)
    assert payload["messages"]
    assert "max_tokens" not in payload


def test_the_milestone_request_sends_no_output_cap_to_a_local_server():
    provider = LocalHttpProvider({"url": "http://127.0.0.1:8080/v1"})
    assert "max_tokens" not in _milestone_payload(provider)


def test_a_configured_cap_still_applies_to_the_milestone_request():
    provider = OpenAICompatibleProvider(
        {"url": "http://x/v1", "api_key": "k", "max_tokens": 300}
    )
    assert _milestone_payload(provider)["max_tokens"] == 300
