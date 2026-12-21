"""Keyed request, body, response and prefix digests, and a sound item key.

A plain SHA-256 of a request body confirms a guess at it: for the internal
provider the body is exactly the user's last message. The request, body,
response, template and prefix digests are now HMAC-SHA256 under the
project's item key, each marked by a ``<field>_alg`` field; a log without
that field holds plain digests and verifies as before.

The key is found from the trace's own run folder, never from the current
folder; it is written whole or not at all, so a torn key cannot stop every
later run; and a key that cannot be used is named by its path.

Every test points every user folder at a temporary one.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import secrets
import sys
import threading
import time
from pathlib import Path

import pytest

from ract.trace import sink
from ract.trace.model_record import record_request, record_response
from ract.trace.model_record import verify_kept_bodies
from ract.trace.run_trace import TraceUnavailable, run_trace
from ract.trace.writer import EventReader

RUN = "0123456789abcdef0123456789abcdef"
SYSTEM = "You plan code changes."
ALG = "hmac-sha256/v1"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    state.mkdir()
    for key in (
        "LOCALAPPDATA",
        "APPDATA",
        "HOME",
        "USERPROFILE",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.setenv(key, str(state))
    sink.clear_writer()
    root = tmp_path / "repo"
    root.mkdir()
    yield root
    sink.clear_writer()


def _key_path(repo: Path) -> Path:
    from ract.key_paths import repo_key_dir

    return repo_key_dir(repo, "trace") / "items.key"


def _messages(user: str) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": user},
    ]


def _record(
    repo: Path,
    user: str = "yes",
    *,
    adapter: str = "sample",
    body: bytes | None = None,
    keep: bool = True,
    reply: bytes | None = None,
) -> Path:
    messages = _messages(user)
    if body is None:
        body = json.dumps({"model": "m", "messages": messages}).encode("utf-8")
    with run_trace(repo, RUN, keep_prompts=keep) as writer:
        record_request(
            provider="p", model="m", adapter=adapter, body=body, messages=messages
        )
        if reply is not None:
            record_response(reply, json.loads(reply))
        path = writer.path
    return Path(path)


def _payload(trace: Path, kind: str) -> dict:
    [event] = [e for e in EventReader.read_all_events(trace) if e.kind == kind]
    return event.payload


def _inspect(trace: Path, workspace: Path) -> tuple[int, dict]:
    from ract.trace.inspect import run_inspect

    out = io.StringIO()
    code = run_inspect(
        trace,
        model_view="1",
        workspace=workspace,
        json_output=True,
        out=out,
        err=io.StringIO(),
    )
    return code, json.loads(out.getvalue())["model_view"]


# -- the other digests are keyed --------------------------------------------


def test_a_guess_at_an_internal_provider_body_does_not_match(repo: Path) -> None:
    trace = _record(repo, "yes", adapter="InternalProvider", body=b"yes")
    request = _payload(trace, "model.request")
    assert request["request_digest_alg"] == ALG
    for guess in (b"no", b"yes"):
        assert request["request_digest"] != hashlib.sha256(guess).hexdigest()
    assert request["body_digest_alg"] == ALG
    assert request["body_digest"] != hashlib.sha256(b"yes").hexdigest()


def test_a_guess_at_a_chat_body_does_not_match(repo: Path) -> None:
    trace = _record(repo, "yes")
    request = _payload(trace, "model.request")
    for guess in ("no", "yes"):
        body = json.dumps({"model": "m", "messages": _messages(guess)}).encode()
        assert request["request_digest"] != hashlib.sha256(body).hexdigest()


def test_the_template_and_prefix_digests_are_keyed(repo: Path) -> None:
    from ract.trace.model_record import _prefix_digest

    trace = _record(repo)
    assembled = _payload(trace, "context.assembled")
    assert assembled["template_digest_alg"] == ALG
    assert assembled["prefix_digest_alg"] == ALG
    plain_template = hashlib.sha256(SYSTEM.encode()).hexdigest()
    assert assembled["template_digest"] != plain_template
    assert assembled["prefix_digest"] != _prefix_digest([b"s" + SYSTEM.encode()], b"")
    key = _key_path(repo).read_bytes()
    expected = hmac.new(key, SYSTEM.encode(), hashlib.sha256).hexdigest()
    assert assembled["template_digest"] == expected


def test_the_response_digest_is_keyed(repo: Path) -> None:
    reply = json.dumps({"choices": [{"message": {"content": "yes"}}]}).encode()
    trace = _record(repo, reply=reply)
    response = _payload(trace, "model.response")
    assert response["response_digest_alg"] == ALG
    assert response["response_digest"] != hashlib.sha256(reply).hexdigest()


def test_a_keyed_trace_verifies_with_its_new_fields(repo: Path) -> None:
    trace = _record(repo)
    assert verify_kept_bodies(trace) == []
    code, view = _inspect(trace, repo)
    assert code == 0
    assert view["result"] == "MODEL_VIEW_OK"


def test_the_body_check_is_unavailable_without_the_key(repo: Path) -> None:
    trace = _record(repo)
    _key_path(repo).unlink()
    code, view = _inspect(trace, repo)
    assert code == 0
    assert view["result"] == "MODEL_VIEW_UNAVAILABLE"
    assert "key" in view["reason"]
    # Not checked, so neither a match nor a failure.
    from ract.trace.model_record import check_kept_bodies

    report = check_kept_bodies(trace)
    assert report.matched == 0 and report.mismatched == []
    assert report.not_checked and "key" in report.not_checked[0]
    assert verify_kept_bodies(trace) == []


# -- the key is found from the trace, not the current folder ---------------


def test_the_key_is_found_from_the_trace_folder(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace = _record(repo)
    elsewhere = tmp_path / "elsewhere"
    (repo / "sub").mkdir()
    elsewhere.mkdir()
    for folder in (repo / "sub", elsewhere):
        monkeypatch.chdir(folder)
        code, view = _inspect(trace, folder)
        assert code == 0
        assert view["result"] == "MODEL_VIEW_OK"
        assert view["manifest"]["result"] == "pass"


# -- the key file is written whole or not at all ----------------------------


def test_an_empty_key_file_names_its_path_and_how_to_recover(repo: Path) -> None:
    key = _key_path(repo)
    key.parent.mkdir(parents=True)
    key.write_bytes(b"")
    with pytest.raises(TraceUnavailable) as caught:
        _record(repo, keep=False)
    text = str(caught.value)
    assert str(key) in text
    assert "delete" in text and "unavailable" in text
    key.unlink()
    _record(repo, keep=False)
    assert len(key.read_bytes()) == 32


def test_a_reader_waits_briefly_for_a_short_key(repo: Path) -> None:
    from ract.trace import item_key

    key = _key_path(repo)
    key.parent.mkdir(parents=True)
    key.write_bytes(b"")
    whole = secrets.token_bytes(32)

    def finish() -> None:
        time.sleep(0.1)
        key.write_bytes(whole)

    filler = threading.Thread(target=finish)
    filler.start()
    try:
        assert item_key.load(repo) == whole
    finally:
        filler.join()


def test_a_slow_concurrent_creator_does_not_fail_the_other(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.trace import item_key

    real = secrets.token_bytes
    started = threading.Event()

    def slow(n: int) -> bytes:
        started.set()
        time.sleep(0.5)
        return real(n)

    monkeypatch.setattr(item_key.secrets, "token_bytes", slow)
    path = _key_path(repo)
    got: dict[str, bytes] = {}

    def first() -> None:
        got["a"] = item_key.load_or_create(repo)

    worker = threading.Thread(target=first)
    worker.start()
    started.wait()
    got["b"] = item_key.load_or_create(repo)
    worker.join()
    assert got["a"] == got["b"] == path.read_bytes()
    assert len(got["a"]) == 32
    assert [p.name for p in path.parent.iterdir()] == ["items.key"]


def test_a_key_error_names_the_path(repo: Path) -> None:
    key = _key_path(repo)
    key.mkdir(parents=True)
    with pytest.raises(TraceUnavailable) as caught:
        _record(repo, keep=False)
    assert str(key) in str(caught.value)


def _same_account(ace_sid: str, user_sid: str) -> bool:
    """Whether an access list entry's account, as SDDL writes it, is this user.

    SDDL writes some well-known accounts as two letters: the built-in
    Administrator account (RID 500, a CI runner's user) is ``LA``, not its
    ``S-1-5-21-...-500`` number. Both are read back to a SID and compared.
    """
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32.ConvertStringSidToSidW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    sids = []
    try:
        for text in (ace_sid, user_sid):
            sid = ctypes.c_void_p()
            if not advapi32.ConvertStringSidToSidW(text, ctypes.byref(sid)):
                return False
            sids.append(sid)
        return bool(advapi32.EqualSid(sids[0], sids[1]))
    finally:
        for sid in sids:
            kernel32.LocalFree(sid)


def _my_sid() -> str:
    import subprocess

    done = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return done.stdout.strip().split(",")[-1].strip('"')


@pytest.mark.skipif(sys.platform != "win32", reason="Windows account names")
def test_an_account_sddl_writes_in_letters_is_read_as_its_sid() -> None:
    import ctypes
    from ctypes import wintypes

    # The built-in Administrator account, as SDDL writes it and by number.
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32.ConvertStringSidToSidW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.LPWSTR),
    ]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    sid = ctypes.c_void_p()
    assert advapi32.ConvertStringSidToSidW("LA", ctypes.byref(sid))
    text = wintypes.LPWSTR()
    assert advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text))
    number = str(text.value)
    kernel32.LocalFree(text)
    kernel32.LocalFree(sid)
    assert number.startswith("S-1-5-21-") and number.endswith("-500")
    assert _same_account("LA", number)
    assert _same_account(number, number)
    assert not _same_account("LA", "S-1-5-18")  # the system account


@pytest.mark.skipif(sys.platform != "win32", reason="a Windows access list")
def test_the_key_folder_has_an_owner_only_protected_access_list(
    repo: Path,
) -> None:
    import ctypes
    from ctypes import wintypes

    _record(repo, keep=False)
    folder = _key_path(repo).parent
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    needed = wintypes.DWORD(0)
    advapi32.GetFileSecurityW(str(folder), 4, None, 0, ctypes.byref(needed))
    buffer = ctypes.create_string_buffer(needed.value)
    assert advapi32.GetFileSecurityW(
        str(folder), 4, buffer, needed, ctypes.byref(needed)
    )
    text = wintypes.LPWSTR()
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.c_void_p,
    ]
    assert advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        buffer, 1, 4, ctypes.byref(text), None
    )
    sddl = text.value or ""
    kernel32.LocalFree(text)
    assert sddl.startswith("D:P")
    aces = sddl[3:].strip("()").split(")(")
    sids = {ace.split(";")[-1] for ace in aces}
    # One entry, for this user: a number for most accounts, letters for a
    # well-known one (the built-in Administrator account is LA).
    assert len(sids) == 1, sddl
    assert _same_account(sids.pop(), _my_sid()), sddl


# -- the manifest check -------------------------------------------------------


def _row(trace: Path):
    from ract.trace import inspect as ti

    view = ti.load_run(trace)
    return ti, view, view.requests[0]


def test_a_partial_item_list_fails(repo: Path) -> None:
    trace = _record(repo)
    ti, view, row = _row(trace)
    row.items = [row.items[0]]
    assert ti.check_manifest(view, row).result == "fail"


def test_a_duplicated_item_list_fails(repo: Path) -> None:
    trace = _record(repo)
    ti, view, row = _row(trace)
    row.items = [row.items[0]] * 2
    assert ti.check_manifest(view, row).result == "fail"
    row = _row(trace)[2]
    row.items = [row.items[0]] * 5
    assert ti.check_manifest(view, row).result == "fail"


def test_the_manifest_is_unavailable_when_the_chain_fails(repo: Path) -> None:
    trace = _record(repo)
    lines = trace.read_text(encoding="utf-8").splitlines(keepends=True)
    index = next(i for i, line in enumerate(lines) if "context.assembled" in line)
    tampered = lines[index].replace('"total_bytes":', '"total_bytes":1')
    assert tampered != lines[index]
    lines[index] = tampered
    trace.write_text("".join(lines), encoding="utf-8")
    _code, view = _inspect(trace, repo)
    assert view["manifest"]["result"] == "unavailable"
    assert "chain" in view["manifest"]["reason"]


def test_an_internal_provider_body_is_unavailable_never_fail(repo: Path) -> None:
    text = json.dumps({"messages": [{"role": "user", "content": "x"}]})
    trace = _record(repo, text, adapter="InternalProvider", body=text.encode())
    code, view = _inspect(trace, repo)
    assert view["manifest"]["result"] == "unavailable"
    assert "raw" in view["manifest"]["reason"]
    assert code == 0


def test_an_old_trace_without_alg_fields_still_inspects_ok(repo: Path) -> None:
    from ract.trace.writer import JsonlEventWriter

    body = b'{"messages": []}'
    digest = hashlib.sha256(body).hexdigest()
    old = repo.parent / "old" / "events.jsonl"
    old.parent.mkdir()
    writer = JsonlEventWriter(old, run_id=bytes.fromhex(RUN))
    writer.emit(
        "context.assembled",
        {"items": [], "prefix_digest": "5" * 64, "template_digest": "6" * 64},
    )
    writer.emit("model.request", {"request_digest": digest, "body_kept": False})
    writer.emit("model.response", {"response_digest": "7" * 64})
    writer.close()
    assert verify_kept_bodies(old) == []
    code, view = _inspect(old, repo)
    assert code == 0
    assert view["result"] == "MODEL_VIEW_UNAVAILABLE"
    assert not _key_path(repo).exists()
    assert os.path.exists(old)
