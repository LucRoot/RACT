"""The trace anchor: a small record of a trace's head, kept outside it.

``ract trace anchor <run> <file>`` writes the head hash, the event count,
the time and the key id to a file the operator names, signed with the
operator key when one exists and labelled unsigned when none does.
``ract trace verify <run> --anchor <file>`` then fails when the trace was
cut short or rewritten since. Nothing is sent anywhere.
"""

from __future__ import annotations

import base64
import json
import os
import socket
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ract import redaction, terminal_gate
from ract.trace import anchor as anchor_mod
from ract.trace import run_trace, sink
from ract.trace.cli_trace import _trace_command
from ract.trace.writer import JsonlEventWriter

RUN = "0123456789abcdef0123456789abcdef"
PROMPT = "please refactor the billing module and keep it quiet"
SECRET = "sk-" + "Q" * 40
KNOWN = "known-secret-value-" + "z" * 24


@pytest.fixture(autouse=True)
def _homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every home and state folder points into this test's own folder."""
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        folder = tmp_path / "homes" / name.lower()
        folder.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(folder))
    # These tests are about the anchor, which they write to another folder as
    # a person at a terminal may. The output check without a person is in
    # tests/security/test_output_path_verbs.py.
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: True)
    sink.clear_writer()
    yield
    sink.clear_writer()
    redaction.clear_known()


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "ract.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    return repo


def _trace(repo: Path, count: int = 4) -> Path:
    redaction.register_known(KNOWN)
    with run_trace.run_trace(repo, RUN) as writer:
        for index in range(count):
            sink.emit(
                "prompt.sent",
                {"n": index, "text": PROMPT, "key": SECRET, "other": KNOWN},
            )
    return writer.path


def _anchor(path: Path, *extra: str) -> int:
    return _trace_command(["anchor", RUN, str(path), *extra])


def _verify(path: Path, *extra: str) -> int:
    return _trace_command(["verify", RUN, "--anchor", str(path), *extra])


def _signer(monkeypatch: pytest.MonkeyPatch, *, pin: bool = True) -> str:
    """An operator key for this test: the signer returns it, the pin names it."""
    from ract.policy.operator_key import PublicKey, key_id
    from ract.policy.operator_key import pin as pin_key

    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    kid = key_id(public)
    monkeypatch.setattr(anchor_mod, "_signer", lambda: (kid, private))
    if pin:
        pin_key(PublicKey(kid, public))
    return kid


# ---------------------------------------------------------------- acceptance


def test_a_truncated_trace_fails_against_its_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    log = _trace(repo, 4)
    out = tmp_path / "other-disk" / "run.anchor.json"
    out.parent.mkdir()
    assert _anchor(out) == 0
    assert _verify(out) == 0
    capsys.readouterr()

    lines = log.read_bytes().splitlines(keepends=True)
    log.write_bytes(b"".join(lines[:2]))
    # The chain alone still holds: a cut log is a valid shorter log.
    assert _trace_command(["verify", RUN, "--cold"]) == 0
    capsys.readouterr()
    assert _verify(out) == 2
    shown = capsys.readouterr().out
    assert "cut short" in shown
    assert "2 event" in shown and "4" in shown


def test_the_anchor_never_contains_a_prompt_or_a_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 3)
    unsigned = tmp_path / "unsigned.json"
    assert _anchor(unsigned) == 0
    _signer(monkeypatch)
    signed = tmp_path / "signed.json"
    assert _anchor(signed) == 0
    for path in (unsigned, signed):
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        for needle in (PROMPT, SECRET, KNOWN, "billing", "sk-", "prompt.sent"):
            assert needle not in text, (path.name, needle)
        record = json.loads(text)
        assert set(record) <= {
            "format",
            "run_id",
            "head",
            "events",
            "time",
            "signed",
            "key_id",
            "signature",
            "note",
        }
        assert record["format"] == "ract-trace-anchor/1"
        assert len(raw) <= anchor_mod.MAX_ANCHOR_BYTES


# ---------------------------------------------------------------- more


def test_a_rewritten_trace_fails_against_its_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    log = _trace(repo, 3)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    # A whole new chain, as long as the old one and validly hashed.
    log.unlink()
    writer = JsonlEventWriter(log, bytes.fromhex(RUN))
    for index in range(3):
        writer.emit("prompt.sent", {"n": index, "text": "something else"})
    writer.close()
    assert _trace_command(["verify", RUN, "--cold"]) == 0
    capsys.readouterr()
    assert _verify(out) == 2
    assert "rewritten" in capsys.readouterr().out


def test_a_trace_that_grew_still_verifies_against_an_older_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    with run_trace.run_trace(repo, RUN):
        sink.emit("prompt.sent", {"n": 9})
    assert _verify(out) == 0


def test_an_unsigned_anchor_is_labelled_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    assert "unsigned" in capsys.readouterr().out
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["signed"] is False
    assert record["key_id"] is None and record["signature"] is None
    assert "unsigned" in record["note"]
    assert _verify(out) == 0
    assert "unsigned" in capsys.readouterr().out


def test_a_signed_anchor_verifies_and_an_edited_one_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    log = _trace(repo, 4)
    kid = _signer(monkeypatch)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["signed"] is True and record["key_id"] == kid
    assert len(base64.b64decode(record["signature"])) == 64
    assert _verify(out) == 0
    capsys.readouterr()

    # Cut the log, then lower the anchor's count to match: the edit is caught.
    lines = log.read_bytes().splitlines(keepends=True)
    log.write_bytes(b"".join(lines[:2]))
    edited = dict(record, events=2)
    from ract.trace.writer import EventReader

    edited["head"] = EventReader.read_all_events(log)[-1].hash.hex()
    forged = tmp_path / "forged.json"
    forged.write_text(json.dumps(edited), encoding="utf-8")
    assert _verify(forged) == 1
    assert "signature" in capsys.readouterr().out


def test_a_signed_anchor_without_a_pinned_key_is_not_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    _signer(monkeypatch, pin=False)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    capsys.readouterr()
    assert _verify(out) == 1
    assert "pinned" in capsys.readouterr().out


def _rewrite(log: Path, count: int) -> None:
    """Replace the trace with a whole new, validly hashed chain of *count* events."""
    log.unlink()
    writer = JsonlEventWriter(log, bytes.fromhex(RUN))
    for index in range(count):
        writer.emit("prompt.sent", {"n": index, "x": "rewritten"})
    writer.close()


def test_an_unsigned_anchor_is_refused_while_an_operator_key_is_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The downgrade: rewrite the trace, then write an unsigned anchor for it."""
    repo = _repo(tmp_path, monkeypatch)
    log = _trace(repo, 4)
    _signer(monkeypatch)
    signed = tmp_path / "signed.json"
    assert _anchor(signed) == 0
    _rewrite(log, 4)
    assert _verify(signed, "--cold") == 2
    record = anchor_mod.make_record(anchor_mod.read_head(log), None)
    forged = tmp_path / "unsigned.json"
    anchor_mod.write_record(forged, record)
    capsys.readouterr()
    assert _verify(forged, "--cold") == 1
    # The anchor lines are folded to the screen; the words are read across lines.
    shown = " ".join(capsys.readouterr().out.split())
    assert "a signed anchor is required because an operator key is pinned" in shown


def _unsigned_for_current_trace(tmp_path: Path, log: Path) -> Path:
    record = anchor_mod.make_record(anchor_mod.read_head(log), None)
    out = tmp_path / "unsigned-now.json"
    anchor_mod.write_record(out, record)
    return out


@pytest.mark.parametrize(
    "config_text",
    [
        "{not: [valid\n",
        "operator_key: {key_id: 'ed25519:0000000000000000', public_key: '!!'}\n",
        "operator_key: just text\n",
        "- a list, not a mapping\n",
    ],
)
def test_an_unreadable_or_damaged_pin_does_not_let_an_unsigned_anchor_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    config_text: str,
) -> None:
    from ract.policy import config_dir

    repo = _repo(tmp_path, monkeypatch)
    log = _trace(repo, 3)
    _signer(monkeypatch)
    _rewrite(log, 3)
    forged = _unsigned_for_current_trace(tmp_path, log)
    (config_dir() / "config.yaml").write_text(config_text, encoding="utf-8")
    capsys.readouterr()
    assert _verify(forged, "--cold") == 1
    shown = capsys.readouterr().out
    assert "the pinned operator key cannot be read" in shown


def test_a_config_without_a_pin_still_lets_an_unsigned_anchor_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.policy import config_dir

    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    folder = config_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.yaml").write_text("tier3: off\n", encoding="utf-8")
    assert _verify(out) == 0


def test_an_unsigned_anchor_with_a_pin_still_catches_a_cut_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    log = _trace(repo, 4)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    _signer(monkeypatch)
    lines = log.read_bytes().splitlines(keepends=True)
    log.write_bytes(b"".join(lines[:2]))
    capsys.readouterr()
    assert _verify(out, "--cold") == 2
    shown = " ".join(capsys.readouterr().out.split())
    assert "cut short" in shown
    assert "a signed anchor is required because an operator key is pinned" in shown


def test_anchoring_unsigned_while_a_key_is_pinned_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    _signer(monkeypatch)
    monkeypatch.setattr(anchor_mod, "_signer", lambda: None)
    capsys.readouterr()
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["signed"] is False
    assert "refuses this unsigned anchor" in capsys.readouterr().err


def test_a_run_id_that_is_not_the_anchors_run_is_another_run_not_a_gone_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    capsys.readouterr()
    assert _trace_command(["verify", "f" * 32, "--anchor", str(out)]) == 1
    seen = capsys.readouterr()
    shown = seen.out + seen.err
    assert "the anchor is for another run" in shown
    assert "the trace is gone" not in shown


def test_a_deleted_trace_fails_against_its_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    log = _trace(repo, 4)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    log.unlink()
    capsys.readouterr()
    assert _verify(out) == 2
    seen = capsys.readouterr()
    assert "the anchor counted 4 events; the trace is gone" in seen.out + seen.err
    # Without an anchor a missing log stays exit 3.
    assert _trace_command(["verify", RUN]) == 3


def test_a_signed_anchor_without_a_pin_still_catches_a_cut_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    log = _trace(repo, 4)
    _signer(monkeypatch, pin=False)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    lines = log.read_bytes().splitlines(keepends=True)
    log.write_bytes(b"".join(lines[:1]))
    capsys.readouterr()
    assert _verify(out, "--cold") == 2
    shown = capsys.readouterr().out
    assert "the signature was not checked" in shown
    assert "cut short" in shown


def test_anchoring_warns_when_the_key_is_not_the_pinned_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.policy.operator_key import PublicKey, key_id
    from ract.policy.operator_key import pin as pin_key

    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    kid = _signer(monkeypatch, pin=False)
    other = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )
    pin_key(PublicKey(key_id(other), other))
    capsys.readouterr()
    assert _anchor(tmp_path / "a.json") == 0
    err = capsys.readouterr().err
    assert kid in err and "not the pinned" in err


def test_anchoring_warns_when_no_key_is_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    _signer(monkeypatch, pin=False)
    capsys.readouterr()
    assert _anchor(tmp_path / "a.json") == 0
    assert "no operator key is pinned" in capsys.readouterr().err


def test_an_operator_key_that_cannot_be_unlocked_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)

    def locked() -> None:
        raise anchor_mod.AnchorRefused("the operator key is not unlocked")

    monkeypatch.setattr(anchor_mod, "_signer", locked)
    out = tmp_path / "a.json"
    assert _anchor(out) == 1
    assert not out.exists()
    assert "nothing was written" in " ".join(capsys.readouterr().err.split())


def test_without_an_operator_key_the_signer_says_unsigned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(tmp_path, monkeypatch)
    assert anchor_mod._signer() is None


def test_an_anchor_is_never_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    out = tmp_path / "a.json"
    out.write_text("keep me", encoding="utf-8")
    assert _anchor(out) == 1
    assert out.read_text(encoding="utf-8") == "keep me"


def test_a_broken_trace_is_not_anchored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    log = _trace(repo, 3)
    lines = log.read_bytes().splitlines(keepends=True)
    lines[1] = lines[1].replace(b'"n":1', b'"n":7')
    log.write_bytes(b"".join(lines))
    out = tmp_path / "a.json"
    assert _anchor(out) == 2
    assert not out.exists()


def test_a_torn_last_line_is_left_out_of_the_anchor_and_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    log = _trace(repo, 3)
    with open(log, "ab") as fh:
        fh.write(b'{"id":"00')
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    assert "torn" in capsys.readouterr().out
    assert json.loads(out.read_text(encoding="utf-8"))["events"] == 3


def test_a_missing_trace_is_exit_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(tmp_path, monkeypatch)
    assert _anchor(tmp_path / "a.json") == 3
    assert not (tmp_path / "a.json").exists()


def test_an_anchor_for_another_run_is_not_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    record = json.loads(out.read_text(encoding="utf-8"))
    record["run_id"] = "f" * 32
    out.write_text(json.dumps(record), encoding="utf-8")
    assert _verify(out) == 1


def test_the_json_verify_reports_the_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    capsys.readouterr()
    assert _verify(out, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["anchor"]["matches"] is True
    assert data["anchor"]["signed"] is False
    assert data["anchor"]["events"] == 2


HOSTILE = [
    b"",
    b"not json",
    b"[]",
    b'{"format": "ract-trace-anchor/1"}',
    b'{"format":"ract-trace-anchor/1","format":"x"}',
    b'{"events": NaN}',
    b"\xff\xfe\x00",
    b'{"format":"ract-trace-anchor/1","run_id":"\\u001b[2J' + b"a" * 30 + b'"}',
    b"{" * 5000,
    b" " * (8 * 1024),
]


@pytest.mark.parametrize("data", HOSTILE)
def test_a_hostile_anchor_file_is_refused_in_words(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    data: bytes,
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    bad = tmp_path / "bad.json"
    bad.write_bytes(data)
    assert _verify(bad) == 1
    seen = capsys.readouterr()
    shown = seen.out + seen.err
    assert "Traceback" not in shown
    assert "\x1b" not in shown
    assert "anchor" in shown


def test_a_hostile_anchor_record_with_wrong_types_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    good = json.loads(out.read_text(encoding="utf-8"))
    for field, value in (
        ("events", True),
        ("events", 1.5),
        ("events", 0),
        ("events", 10**30),
        ("head", "Z" * 64),
        ("time", "yesterday"),
        ("signed", "no"),
        ("extra", 1),
    ):
        out.write_text(json.dumps(dict(good, **{field: value})), encoding="utf-8")
        assert _verify(out) == 1, (field, value)


def test_a_linked_anchor_file_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    link = tmp_path / "link.json"
    try:
        os.symlink(out, link)
    except (OSError, NotImplementedError):
        pytest.skip("this machine cannot make a file link without privilege")
    assert _verify(link) == 1


def test_anchor_and_verify_open_no_network_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Construction site: no socket is made while an anchor is written or checked."""
    repo = _repo(tmp_path, monkeypatch)
    _trace(repo, 2)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a socket was made")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    out = tmp_path / "a.json"
    assert _anchor(out) == 0
    assert _verify(out) == 0
