"""Reply and patch digests in the anti-laziness events are keyed.

A plain SHA-256 of a short reply ("You're right") or of a one-line patch
can be guessed offline and the guess confirmed against a trace. So
``whisperer.contract_violation`` and the patch differentiation gate's
``laziness.violated`` record HMAC-SHA256 under the project's item key,
with the form and the key's id; with no key they record empty digests
and say why.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import pytest

from ract.antilazy.patchdiff import GeneratedTest, Hunk, Patch
from ract.antilazy.pre_commit import enforce_g3
from ract.antilazy.sycophancy_v2 import classify
from ract.core.transaction import ResourceBudget, StepTransaction, new_step_id
from ract.trace import item_key, sink

REPLY = "You are absolutely right, yes."


@pytest.fixture
def writer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.chdir(tmp_path)
    listed = sink.ListSink(run_id=os.urandom(16))
    sink.set_writer(listed, force=True)
    yield listed
    sink.clear_writer()


def _payloads(listed: Any, kind: str) -> list[dict[str, Any]]:
    return [dict(e.payload) for e in listed.events if e.kind == kind]


def _no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(path: Path) -> bytes:
        raise item_key.ItemKeyUnavailable(f"no item key at {path}")

    monkeypatch.setattr(item_key, "create_key", refuse)


# ---------------------------------------------------------------------------
# whisperer.contract_violation
# ---------------------------------------------------------------------------


def test_the_reply_digests_are_the_hmac_under_the_project_key(
    writer: Any, tmp_path: Path
) -> None:
    result = classify("?", REPLY)
    assert result.is_sycophantic
    result.emit_event()
    (event,) = _payloads(writer, "whisperer.contract_violation")
    key = item_key.load(tmp_path)
    data = REPLY.encode("utf-8")
    assert event["response_full_hash"] == item_key.digest(key, data)
    assert event["response_excerpt_hash"] == item_key.digest(key, data[:256])
    assert event["response_full_hash"] != hashlib.sha256(data).hexdigest()
    assert event["response_full_hash"] != result.response_full_hash
    assert event["response_excerpt_hash"] != result.response_excerpt_hash
    assert event["response_full_hash_alg"] == "hmac-sha256/v1"
    assert event["response_excerpt_hash_alg"] == "hmac-sha256/v1"
    assert event["key_id"] == item_key.key_id(key)
    assert event["response_hash_error"] == ""


def test_no_key_gives_empty_reply_digests_with_a_reason(
    writer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_key(monkeypatch)
    classify("?", REPLY).emit_event()
    (event,) = _payloads(writer, "whisperer.contract_violation")
    for name in ("response_full_hash", "response_excerpt_hash"):
        assert event[name] == ""
        assert event[f"{name}_alg"] == ""
    assert event["key_id"] == ""
    assert "no item key" in event["response_hash_error"]


def test_a_reply_classified_without_a_trace_records_no_plain_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = classify("?", REPLY)
    listed = sink.ListSink(run_id=os.urandom(16))
    sink.set_writer(listed, force=True)
    try:
        result.emit_event()
    finally:
        sink.clear_writer()
    (event,) = _payloads(listed, "whisperer.contract_violation")
    assert event["response_full_hash"] == ""
    assert event["response_excerpt_hash"] == ""
    assert event["response_hash_error"]
    assert not item_key.key_path(tmp_path).exists()


# ---------------------------------------------------------------------------
# laziness.violated (patch differentiation gate)
# ---------------------------------------------------------------------------


class _NoTests:
    def generate(
        self, patch: Patch, baseline: Patch, target_function: str, max_tests: int
    ) -> tuple[GeneratedTest, ...]:
        return ()


class _Same:
    def run(self, test: GeneratedTest, patch: Patch) -> bool:
        return True


PATCH = Patch(
    hunks=(
        Hunk(
            path="src/calc.py",
            added_lines=("def mul(a, b):", "    return a * b"),
            removed_lines=("def mul(a, b):", "    return a * b"),
        ),
    )
)


def _g3(tmp_path: Path) -> None:
    txn = StepTransaction(
        step_id=new_step_id(),
        parent_snapshot="deadbeef",
        worktree_path=tmp_path / "wt",
        postconditions=(),
        timeout_seconds=60,
        budget=ResourceBudget(),
    )
    outcome = enforce_g3(txn, PATCH, tmp_path, generator=_NoTests(), runner=_Same())
    assert not outcome.passed


def test_the_patch_digest_is_the_hmac_under_the_project_key(
    writer: Any, tmp_path: Path
) -> None:
    _g3(tmp_path)
    (event,) = _payloads(writer, "laziness.violated")
    key = item_key.load(tmp_path)
    assert event["patch_digest"] == item_key.digest(key, PATCH.digest_bytes())
    assert event["patch_digest"] != PATCH.digest()
    assert event["patch_digest_alg"] == "hmac-sha256/v1"
    assert event["key_id"] == item_key.key_id(key)
    assert event["patch_digest_error"] == ""


def test_no_key_gives_an_empty_patch_digest_with_a_reason(
    writer: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_key(monkeypatch)
    _g3(tmp_path)
    (event,) = _payloads(writer, "laziness.violated")
    assert event["patch_digest"] == ""
    assert event["patch_digest_alg"] == ""
    assert event["key_id"] == ""
    assert "no item key" in event["patch_digest_error"]


def test_the_plain_patch_digest_is_unchanged_for_the_report() -> None:
    assert PATCH.digest() == hashlib.sha256(PATCH.digest_bytes()).hexdigest()
