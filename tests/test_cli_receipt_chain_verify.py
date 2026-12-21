"""Tests for the ract receipt chain-verify CLI output."""

from __future__ import annotations


import hashlib
import json
import subprocess
import sys

from ract.canonical import dumps_jcs


def _entry(receipt: dict, prev_hash: str) -> dict:
    # v0.5.1: hash-input path migrated from json.dumps(sort_keys=True) to
    # RFC 8785 JCS via dumps_jcs (module_03). Fixture builder must match
    # the CLI's canonical-bytes formatter or the chain-head hash diverges.
    payload = dumps_jcs(receipt).decode("utf-8") + prev_hash
    entry_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return {"receipt": receipt, "prev_hash": prev_hash, "entry_hash": entry_hash}


def test_cli_receipt_chain_verify_reports_valid_chain(tmp_path):
    chain = tmp_path / "chain.jsonl"
    first = _entry({"run_id": "a"}, "")
    second = _entry({"run_id": "b"}, first["entry_hash"])
    chain.write_text(
        "\n".join(json.dumps(e) for e in [first, second]), encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "receipt",
            "chain-verify",
            str(chain),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["ok"] is True
    assert data["broken_at"] is None


def test_cli_receipt_chain_verify_reports_broken_chain(tmp_path):
    chain = tmp_path / "chain.jsonl"
    first = _entry({"run_id": "a"}, "")
    second = _entry({"run_id": "b"}, first["entry_hash"])
    second["entry_hash"] = "tampered"
    chain.write_text(
        "\n".join(json.dumps(e) for e in [first, second]), encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "receipt",
            "chain-verify",
            str(chain),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    data = json.loads(result.stdout)
    assert data["ok"] is False
    assert data["broken_at"] == 1


# RACT v0.7.0 - Evidence and Replay
