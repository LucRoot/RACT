"""Keyed digests for the message items of ``context.assembled``.

A message item used to carry a plain SHA-256 of the message text, so a
short message (the plan request, a tool result, a reply) could be guessed
offline and the guess confirmed against the trace. A message item is now
an HMAC-SHA256 under a key kept for each project in the user state folder,
marked ``"alg": "hmac-sha256/v1"``. An item without ``alg`` is a plain
SHA-256 as before, so an old log reads and verifies as it did.

``trace inspect --model-view`` compares the items with a kept body; with
the key present a keyed item is compared, without it the comparison is
``unavailable`` with a reason, never a pass. ``--against-workspace`` says
plainly when the run recorded no workspace item, so nothing was compared.

Every test points every user folder at a temporary one.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path

import pytest

from ract.trace import sink
from ract.trace.model_record import BODY_SCHEMA, record_request, verify_kept_bodies
from ract.trace.run_trace import TraceUnavailable, prompts_root, run_trace
from ract.trace.writer import EventReader, JsonlEventWriter

RUN = "0123456789abcdef0123456789abcdef"
INTENT = "add a test"
PLAN_TEXT = f"Intent: {INTENT}\nEmit the JSON plan now."
MESSAGES = [
    {"role": "system", "content": "You plan code changes."},
    {"role": "user", "content": PLAN_TEXT},
]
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


def _record(repo: Path, *, keep: bool = True) -> Path:
    body = json.dumps({"model": "m", "messages": MESSAGES}).encode("utf-8")
    with run_trace(repo, RUN, keep_prompts=keep) as writer:
        record_request(
            provider="sample",
            model="m",
            adapter="sample",
            body=body,
            messages=MESSAGES,
        )
        path = writer.path
    return Path(path)


def _items(trace: Path) -> list[dict]:
    [event] = [
        e for e in EventReader.read_all_events(trace) if e.kind == "context.assembled"
    ]
    return event.payload["items"]


def _key_path(repo: Path) -> Path:
    from ract.key_paths import repo_key_dir

    return repo_key_dir(repo, "trace") / "items.key"


def _inspect(trace: Path, repo: Path, *extra: str, json_output: bool = False):
    from ract.trace.inspect import run_inspect

    out, err = io.StringIO(), io.StringIO()
    code = run_inspect(
        trace,
        model_view="1",
        against_workspace="--against-workspace" in extra,
        workspace=repo,
        json_output=json_output,
        columns=80,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue()


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_an_offline_guess_at_the_plan_message_does_not_match(repo: Path) -> None:
    trace = _record(repo, keep=False)
    items = _items(trace)
    guess = hashlib.sha256(PLAN_TEXT.encode("utf-8")).hexdigest()
    assert [item["pointer"] for item in items] == ["messages/0", "messages/1"]
    for item in items:
        assert item["alg"] == ALG
        assert item["sha256"] != guess
        assert item["sha256"] != hashlib.sha256(b"You plan code changes.").hexdigest()
    assert guess not in trace.read_text(encoding="utf-8")


def test_the_key_is_made_on_first_use_outside_the_project(repo: Path) -> None:
    assert not _key_path(repo).exists()
    _record(repo, keep=False)
    key = _key_path(repo)
    assert key.is_file()
    assert len(key.read_bytes()) == 32
    assert repo not in key.parents
    if os.name != "nt":
        assert key.stat().st_mode & 0o777 == 0o600
        assert key.parent.stat().st_mode & 0o777 == 0o700
    first = key.read_bytes()
    _record(repo, keep=False)
    assert key.read_bytes() == first


def test_a_key_that_cannot_be_read_stops_the_request(repo: Path) -> None:
    _key_path(repo).mkdir(parents=True)
    with pytest.raises(TraceUnavailable) as caught:
        _record(repo, keep=False)
    assert "item key" in str(caught.value)
    from ract.trace.run_trace import trace_path

    trace = trace_path(repo, RUN)
    kinds = (
        [e.kind for e in EventReader.read_all_events(trace)] if trace.exists() else []
    )
    assert "context.assembled" not in kinds
    assert "model.request" not in kinds


def _write_old_trace(repo: Path) -> Path:
    """A log in the old shape: plain digests, no alg, a kept body."""
    body = json.dumps({"model": "m", "messages": MESSAGES})
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    folder = prompts_root() / RUN
    folder.mkdir(parents=True)
    (folder / f"{digest}.json").write_text(
        json.dumps(
            {
                "schema": BODY_SCHEMA,
                "request_digest": digest,
                "redacted": False,
                "body": body,
            }
        ),
        encoding="utf-8",
    )
    items = []
    for index, message in enumerate(MESSAGES):
        data = message["content"].encode("utf-8")
        items.append(
            {
                "source": "system" if index == 0 else "history",
                "pointer": f"messages/{index}",
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
                "trust": "owned",
                "attestation": "unattested",
            }
        )
    trace = repo.parent / "old" / "events.jsonl"
    trace.parent.mkdir()
    writer = JsonlEventWriter(trace, run_id=bytes.fromhex(RUN))
    writer.emit("context.assembled", {"step_id": None, "items": items})
    writer.emit(
        "model.request",
        {
            "purpose": "plan",
            "request_digest": digest,
            "attempt": 1,
            "body_kept": True,
            "body_ref": f"{digest}.json",
            "body_digest": digest,
        },
    )
    writer.close()
    return trace


def test_an_old_trace_with_plain_items_still_verifies_and_inspects(
    repo: Path,
) -> None:
    from ract.trace.verify import verify_trace

    trace = _write_old_trace(repo)
    result = verify_trace(trace, force_cold=True, persist=False)
    assert result.status == "VALID"
    assert verify_kept_bodies(trace) == []
    code, out, _ = _inspect(trace, repo, json_output=True)
    view = json.loads(out)["model_view"]
    assert code == 0
    assert view["result"] == "MODEL_VIEW_OK"
    assert view["manifest"]["result"] == "pass"
    assert view["manifest"]["keyed"] == 0
    # No key is needed, and none is made, to read an old trace.
    assert not _key_path(repo).exists()


def test_a_changed_plain_item_fails_the_manifest_check(repo: Path) -> None:
    trace = _write_old_trace(repo)
    text = trace.read_text(encoding="utf-8")
    plain = hashlib.sha256(PLAN_TEXT.encode("utf-8")).hexdigest()
    assert plain in text
    # Change the body instead of the trace, so the chain still holds.
    [body_file] = list((prompts_root() / RUN).glob("*.json"))
    record = json.loads(body_file.read_text(encoding="utf-8"))
    record["body"] = record["body"].replace("add a test", "add a tess")
    body_file.write_text(json.dumps(record), encoding="utf-8")
    code, out, _ = _inspect(trace, repo, json_output=True)
    view = json.loads(out)["model_view"]
    assert view["manifest"]["result"] != "pass"
    assert code == 1


def test_a_keyed_trace_inspects_with_the_key_present(repo: Path) -> None:
    trace = _record(repo)
    code, out, _ = _inspect(trace, repo, json_output=True)
    view = json.loads(out)["model_view"]
    assert code == 0
    assert view["result"] == "MODEL_VIEW_OK"
    assert view["manifest"] == {
        "result": "pass",
        "reason": "",
        "items": 2,
        "keyed": 2,
        "compared": 2,
    }
    code, screen, _ = _inspect(trace, repo)
    flat = _flat(screen)
    assert "manifest: 2 message items; check against the kept body: pass" in flat


def test_a_keyed_trace_is_unavailable_without_the_key(repo: Path) -> None:
    trace = _record(repo)
    _key_path(repo).unlink()
    code, out, _ = _inspect(trace, repo, json_output=True)
    manifest = json.loads(out)["model_view"]["manifest"]
    assert code == 0
    assert manifest["result"] == "unavailable"
    assert "no item key" in manifest["reason"]
    assert manifest["compared"] == 0
    code, screen, _ = _inspect(trace, repo)
    flat = _flat(screen)
    assert "check against the kept body: unavailable" in flat
    assert ": pass" not in flat
    # Reading never makes a key.
    assert not _key_path(repo).exists()


def test_another_key_is_unavailable_not_a_failure(repo: Path) -> None:
    trace = _record(repo)
    _key_path(repo).write_bytes(b"\x01" * 32)
    code, out, _ = _inspect(trace, repo, json_output=True)
    manifest = json.loads(out)["model_view"]["manifest"]
    assert code == 0
    assert manifest["result"] == "unavailable"
    assert "not the one the run used" in manifest["reason"]


def test_an_unknown_digest_form_is_unavailable(repo: Path) -> None:
    trace = _write_old_trace(repo)
    lines = trace.read_text(encoding="utf-8").splitlines()
    # A new trace with an item naming a form this version does not know.
    items = _items(trace)
    items[1]["alg"] = "hmac-sha3/v9"
    other = repo.parent / "other" / "events.jsonl"
    other.parent.mkdir()
    writer = JsonlEventWriter(other, run_id=bytes.fromhex(RUN))
    writer.emit("context.assembled", {"step_id": None, "items": items})
    request = json.loads(lines[1])["payload"]
    writer.emit("model.request", request)
    writer.close()
    code, out, _ = _inspect(other, repo, json_output=True)
    manifest = json.loads(out)["model_view"]["manifest"]
    assert manifest["result"] == "unavailable"
    assert "hmac-sha3/v9" in manifest["reason"]
    assert code == 0


def test_the_key_is_never_in_the_trace_or_in_output(repo: Path) -> None:
    trace = _record(repo)
    key = _key_path(repo).read_bytes()
    forms = {
        key.hex(),
        key.hex().upper(),
        base64.b64encode(key).decode("ascii"),
        base64.urlsafe_b64encode(key).decode("ascii").rstrip("="),
    }
    texts = [trace.read_text(encoding="utf-8")]
    for body in (prompts_root() / RUN).glob("*.json"):
        texts.append(body.read_text(encoding="utf-8"))
    for json_output in (False, True):
        _code, out, err = _inspect(
            trace, repo, "--against-workspace", json_output=json_output
        )
        texts += [out, err]
    raw = trace.read_bytes()
    assert key not in raw
    for text in texts:
        for form in forms:
            assert form not in text


def test_against_workspace_with_nothing_to_compare_says_so(repo: Path) -> None:
    trace = _record(repo)
    for width in (80, 60, 40):
        from ract.trace.inspect import run_inspect

        out = io.StringIO()
        code = run_inspect(
            trace,
            model_view="1",
            against_workspace=True,
            workspace=repo,
            columns=width,
            out=out,
            err=io.StringIO(),
        )
        screen = out.getvalue()
        assert code == 0
        assert all(len(line) <= width for line in screen.splitlines())
        flat = _flat(screen)
        assert (
            "no workspace items were recorded in this run; nothing was compared" in flat
        )
        assert "names no workspace file" not in flat
    _code, out, _ = _inspect(trace, repo, "--against-workspace", json_output=True)
    view = json.loads(out)["model_view"]
    assert view["workspace_items_recorded"] == 0
    assert view["workspace_compared"] is False
    assert view["changed_in_workspace"] == []


def test_against_workspace_compares_a_keyed_workspace_item(repo: Path) -> None:
    import hmac

    from ract.trace.inspect import workspace_changes

    (repo / "same.md").write_text("same", encoding="utf-8")
    (repo / "edited.md").write_text("now", encoding="utf-8")
    _record(repo, keep=False)
    key = _key_path(repo).read_bytes()

    def mac(data: bytes) -> str:
        return hmac.new(key, data, hashlib.sha256).hexdigest()

    from ract.trace.item_key import key_id

    items = [
        {
            "pointer": "same.md",
            "sha256": mac(b"same"),
            "alg": ALG,
            "key_id": key_id(key),
        },
        {
            "pointer": "edited.md",
            "sha256": mac(b"then"),
            "alg": ALG,
            "key_id": key_id(key),
        },
    ]
    # Filed under the project in the user state folder, where the key is found.
    from ract.trace.run_trace import trace_path

    other = "f" * 32
    events = trace_path(repo, other)
    events.parent.mkdir(parents=True)
    writer = JsonlEventWriter(events, run_id=bytes.fromhex(other))
    writer.emit("context.assembled", {"items": items})
    writer.close()
    changed, not_compared = workspace_changes(events, repo)
    assert changed == ["edited.md"]
    assert not_compared == 0
    _key_path(repo).unlink()
    changed, _ = workspace_changes(events, repo)
    assert len(changed) == 2
    assert all("not compared" in line for line in changed)
