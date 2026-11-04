"""V7-0G: a ``security`` environment variable may only tighten a control (spec WP9).

The registry (``ract.env_registry``) gives each ``RACT_*`` variable a class. The
spec's rule for the ``security`` class is that the variable is honored only in
the tightening direction: setting it can refuse more, never allow more. This file
lists, for every ``security`` row, which way it moves its control, and checks the
class against that list.

Two variables only tighten today: ``RACT_NO_NETWORK`` (refuses every non-loopback
request) and ``RACT_FAKE_RUNNER`` (answers commands from a script; a fake result
never counts as verified). Three widen a control: ``RACT_EMBED_ONLINE`` allows a
model download, ``RACT_KEY_HOSTS`` names more hosts a key may reach, and
``RACT_PRESET_BASE_URL`` replaces a preset's address in what setup writes. Until
the class is settled (an open question with a default), the class test is a
strict expected failure that names them.
"""

from __future__ import annotations

import pytest

from ract import egress_ledger, env_registry

TIGHTENS = {
    "RACT_NO_NETWORK": "refuses every request to a host that is not this machine",
    "RACT_FAKE_RUNNER": "answers commands from a script; a fake result never counts as verified",
}

WIDENS = {
    "RACT_EMBED_ONLINE": "'1' allows an embedding model download",
    "RACT_KEY_HOSTS": "names more hosts each environment key may reach",
    "RACT_PRESET_BASE_URL": "replaces a preset's address in what setup writes",
}


def _security_rows() -> set[str]:
    return {var.name for var in env_registry.ENV_VARS if var.cls == "security"}


def test_every_security_row_has_a_stated_direction() -> None:
    unstated = _security_rows() - set(TIGHTENS) - set(WIDENS)
    assert not unstated, (
        f"security variables with no stated direction: {sorted(unstated)}"
    )
    stale = (set(TIGHTENS) | set(WIDENS)) - {var.name for var in env_registry.ENV_VARS}
    assert not stale, (
        f"names in this file that are not in the registry: {sorted(stale)}"
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-0G: three security-class variables widen a control; the class is an open question",
)
def test_a_security_variable_cannot_relax_a_control() -> None:
    widening = sorted(_security_rows() & set(WIDENS))
    assert not widening, f"security-class variables that widen a control: {widening}"


@pytest.mark.parametrize("value", ["1", "yes", "true", "on", "anything", " 1 "])
def test_no_network_any_value_but_an_off_word_refuses(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(egress_ledger.NO_NETWORK_ENV, value)
    monkeypatch.setattr(egress_ledger, "_no_network", False)
    assert egress_ledger.network_off() == egress_ledger.NO_NETWORK_ENV


@pytest.mark.parametrize("value", ["0", "false", "no", "off", "OFF", " no ", ""])
def test_no_network_an_off_word_leaves_the_switch_off(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(egress_ledger.NO_NETWORK_ENV, value)
    monkeypatch.setattr(egress_ledger, "_no_network", False)
    assert egress_ledger.network_off() is None
