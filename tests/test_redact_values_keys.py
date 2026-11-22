"""redact_values redacts dict keys and never loses an entry (V7-11).

A key can carry a secret, so keys are redacted too; when two keys
collapse to one placeholder (two secret-shaped keys, or a redacted key
over an existing "[redacted]"), both entries are kept, the later ones
with a counter.
"""

from __future__ import annotations

from ract.redaction import redact_values


def test_a_secret_shaped_key_is_redacted() -> None:
    out = redact_values({"sk-" + "a" * 30: 1})
    assert list(out) == ["[redacted]"]
    assert out["[redacted]"] == 1


def test_two_secret_like_keys_keep_both_entries() -> None:
    value = {"sk-" + "a" * 30: 1, "sk-" + "b" * 30: 2}
    out = redact_values(value)
    assert len(out) == 2
    assert sorted(out.values()) == [1, 2]
    keys = list(out)
    assert keys[0] == "[redacted]"
    assert keys[1] == "[redacted] #2"


def test_a_redacted_key_over_a_plain_placeholder_keeps_both() -> None:
    value = {"[redacted]": "kept", "sk-" + "a" * 30: 2}
    out = redact_values(value)
    assert len(out) == 2
    assert set(out.values()) == {"kept", 2}
    assert "[redacted]" in out


def test_plain_keys_are_unchanged_at_any_depth() -> None:
    out = redact_values({"command": "ls", "nested": {"status": "ok", "note": "x"}})
    assert list(out) == ["command", "nested"]
    assert list(out["nested"]) == ["status", "note"]
    assert out["nested"]["status"] == "ok"


def test_values_are_still_redacted() -> None:
    out = redact_values({"note": "the key is sk-" + "a" * 30})
    assert "sk-" not in str(out)
