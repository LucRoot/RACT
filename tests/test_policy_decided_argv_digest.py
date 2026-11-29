"""The tier-3 ``policy.decided`` event: a keyed command digest, masked text.

A plain SHA-256 of a command line can be guessed offline and the guess
confirmed against a trace, so the event's ``argv_digest`` is HMAC-SHA256
under the project's item key, marked with its form and the key's id. When
no key can be had the digest is empty and the event says why. The rule and
the reason are masked before they are cut.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import pytest

from ract.canonical import dumps_jcs
from ract.trace import item_key, sink
from ract.tools import tests_tool

ARGV = ("python", "-m", "pytest", "tests/test_x.py")
SECRET = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"


@pytest.fixture
def writer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.chdir(tmp_path)
    listed = sink.ListSink(run_id=os.urandom(16))
    sink.set_writer(listed, force=True)
    yield listed
    sink.clear_writer()


def _decided(listed: Any) -> list[dict[str, Any]]:
    return [
        dict(event.payload) for event in listed.events if event.kind == "policy.decided"
    ]


def test_the_digest_is_the_hmac_under_the_project_key(
    writer: Any, tmp_path: Path
) -> None:
    tests_tool._record_decision("allow", "project", "py", "allow-rule", ARGV)
    (event,) = _decided(writer)
    key = item_key.load(tmp_path)
    data = dumps_jcs(list(ARGV))
    assert event["argv_digest"] == item_key.digest(key, data)
    assert event["argv_digest"] != hashlib.sha256(data).hexdigest()
    assert event["argv_digest_alg"] == "hmac-sha256/v1"
    assert event["key_id"] == item_key.key_id(key)
    assert event["argv_digest_error"] == ""
    assert "argv" not in event


def test_the_run_keeps_one_key_for_its_records(writer: Any) -> None:
    tests_tool._record_decision("allow", "project", "py", "allow-rule", ARGV)
    tests_tool._record_decision("deny", "operator", "", "declined", ARGV)
    first, second = _decided(writer)
    assert first["argv_digest"] == second["argv_digest"]
    assert first["key_id"] == second["key_id"]
    assert writer._ract_item_key == item_key.load(Path.cwd())


def test_a_secret_in_the_reason_and_rule_is_masked_before_the_cut(
    writer: Any,
) -> None:
    reason = "x" * 290 + " " + SECRET
    rule = "y" * 190 + " " + SECRET
    tests_tool._record_decision("deny", "user", rule, reason, ARGV)
    (event,) = _decided(writer)
    assert len(event["reason"]) <= 300
    assert len(event["rule"]) <= 200
    # Cut first, the head of the key would have passed unmasked.
    assert "sk-A1b2" not in event["reason"]
    assert "sk-A1b2" not in event["rule"]
    assert SECRET[:8] not in event["reason"] + event["rule"]


def test_no_key_gives_an_empty_digest_with_a_reason(
    writer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_key(path: Path) -> bytes:
        raise item_key.ItemKeyUnavailable(f"no item key at {path}")

    monkeypatch.setattr(item_key, "create_key", no_key)
    tests_tool._record_decision("deny", "user", "", "refused", ARGV)
    (event,) = _decided(writer)
    assert event["argv_digest"] == ""
    assert event["argv_digest_alg"] == ""
    assert event["key_id"] == ""
    assert "no item key" in event["argv_digest_error"]


def test_no_run_trace_makes_no_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "ract.trace.sink.emit", lambda kind, payload, **kw: seen.append(payload)
    )
    tests_tool._record_decision("deny", "user", "", "refused", ARGV)
    assert seen[0]["argv_digest"] == ""
    assert seen[0]["argv_digest_error"]
    assert not item_key.key_path(tmp_path).exists()


def test_no_command_records_no_digest(writer: Any) -> None:
    tests_tool._record_decision("deny", "user", "", "tier 3 is off", ())
    (event,) = _decided(writer)
    assert event["argv_digest"] == ""
    assert event["argv_digest_error"] == "no command"


def test_the_tool_gate_event_has_the_same_fields(writer: Any) -> None:
    from ract.core.threat_model import CapabilityTier
    from ract.tools import _record_decision

    _record_decision(
        "web_fetch", None, CapabilityTier.TIER_3_EXTERNAL, "deny", "none", "", "x"
    )
    tests_tool._record_decision("deny", "user", "", "refused", ARGV)
    gate, command = _decided(writer)
    digest_fields = {"argv_digest", "argv_digest_alg", "key_id", "argv_digest_error"}
    assert digest_fields <= set(gate)
    assert digest_fields <= set(command)
    assert all(gate[name] == "" for name in digest_fields)


def test_the_tool_gate_masks_its_rule_and_reason_before_the_cut(writer: Any) -> None:
    from ract.core.threat_model import CapabilityTier
    from ract.tools import _record_decision

    rule = "y" * 190 + " " + SECRET
    reason = "x" * 290 + " " + SECRET
    _record_decision(
        "web_fetch", None, CapabilityTier.TIER_3_EXTERNAL, "deny", "none", rule, reason
    )
    (event,) = _decided(writer)
    assert len(event["rule"]) <= 200
    assert len(event["reason"]) <= 300
    assert SECRET[:8] not in event["rule"] + event["reason"]


def test_a_key_that_cannot_be_read_is_unavailable_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(path: Path) -> bytes:
        raise PermissionError(13, "access denied", str(path))

    monkeypatch.setattr(item_key, "read_key", denied)
    path = tmp_path / "keys" / "p" / "trace" / "items.key"
    with pytest.raises(item_key.ItemKeyUnavailable, match="could not be read"):
        item_key.create_key(path)
    # A second call finds the key file and reads it inside the same guard.
    with pytest.raises(item_key.ItemKeyUnavailable):
        item_key.create_key(path)


def test_an_unreadable_key_gives_an_empty_digest_with_a_reason(
    writer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(path: Path) -> bytes:
        raise PermissionError(13, "access denied", str(path))

    monkeypatch.setattr(item_key, "read_key", denied)
    tests_tool._record_decision("deny", "user", "", "refused", ARGV)
    (event,) = _decided(writer)
    assert event["argv_digest"] == ""
    assert event["key_id"] == ""
    assert "could not be read" in event["argv_digest_error"]


def test_an_os_error_from_the_key_helper_gives_an_empty_digest(
    writer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(writer: Any) -> bytes:
        raise PermissionError(13, "access denied")

    monkeypatch.setattr("ract.trace.model_record.writer_item_key", broken)
    tests_tool._record_decision("deny", "user", "", "refused", ARGV)
    (event,) = _decided(writer)
    assert event["argv_digest"] == ""
    assert event["argv_digest_alg"] == ""
    assert "could not be read" in event["argv_digest_error"]
