"""V7-R22: hooks before and after each model request, as observers.

A ``before-request`` or ``after-request`` hook gets a copy of the request's id,
attempt, provider, model, digests and usage on its stdin, never the text unless
its declaration says ``model_body: true``. It cannot change the trace, the
request or the reply. A before-request policy hook can deny the request; an
allow changes nothing and an error is a denial. Each verdict is recorded.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from ract import model_hooks
from ract.extension_manifest import parse_permissions
from ract.hook_system import HookFileRefused, HookManager, read_hook_file
from ract.providers.openai_provider import OpenAICompatibleProvider

URL = "http://127.0.0.1:9/v1"
SECRET_PROMPT = "the words of the prompt"


def _hook(
    hooks_dir: Path,
    phase: str,
    name: str,
    code: str,
    *,
    can_block: bool = False,
    model_body: bool | None = None,
) -> None:
    hooks_dir.mkdir(parents=True, exist_ok=True)
    permissions: dict[str, Any] = {"env": [], "executes": True}
    if model_body is not None:
        permissions["model_body"] = model_body
    (hooks_dir / f"{phase}_{name}.json").write_text(
        json.dumps(
            {
                "phase": phase,
                "name": name,
                "command": [sys.executable, "-c", code],
                "can_block": can_block,
                "permissions": permissions,
            }
        ),
        encoding="utf-8",
    )


def _copy_stdin_to(path: Path) -> str:
    """Hook code that writes what it was given on stdin to *path*."""
    return (
        "import sys, pathlib; "
        f"pathlib.Path({str(path)!r}).write_bytes(sys.stdin.buffer.read())"
    )


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "ract.trace.sink.emit",
        lambda kind, payload, **kw: seen.append((kind, payload)),
    )
    return seen


def _provider() -> tuple[OpenAICompatibleProvider, list[bytes]]:
    sent: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "a reply"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3},
            },
        )

    provider = OpenAICompatibleProvider(
        {"url": URL, "model": "m", "api_key": "k", "max_retries": 0}
    )
    provider._client = httpx.Client(transport=httpx.MockTransport(handler))
    return provider, sent


def _ask(provider: OpenAICompatibleProvider) -> Any:
    return provider.complete([{"role": "user", "content": SECRET_PROMPT}])


def _of(seen: list[tuple[str, dict[str, Any]]], kind: str) -> list[dict[str, Any]]:
    return [payload for k, payload in seen if k == kind]


def test_the_hook_receives_no_body_by_default(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    hooks = tmp_path / "hooks"
    _hook(hooks, "before-request", "seen", _copy_stdin_to(before))
    _hook(hooks, "after-request", "seen", _copy_stdin_to(after))
    provider, sent = _provider()
    with model_hooks.bound(HookManager(hooks)):
        assert _ask(provider).is_ok()
    given_before = json.loads(before.read_bytes())
    given_after = json.loads(after.read_bytes())
    assert "body" not in given_before and "body" not in given_after
    assert SECRET_PROMPT not in before.read_text(encoding="utf-8")
    assert "a reply" not in after.read_text(encoding="utf-8")
    # The hook gets the recorded digest, which is keyed: it cannot confirm a
    # guess at the request with it.
    [request] = _of(events, "model.request")
    assert given_before["request_digest"] == request["request_digest"]
    assert len(given_before["request_digest"]) == 64
    assert given_before["request_digest"] != hashlib.sha256(sent[0]).hexdigest()
    assert given_before["provider"] == provider.name and given_before["model"] == "m"
    assert given_before["attempt"] == 1 and len(given_before["request_id"]) == 16
    assert given_after["request_id"] == given_before["request_id"]
    assert len(given_after["response_digest"]) == 64
    assert given_after["usage"]["input_tokens"] == 7
    assert given_after["usage"]["output_tokens"] == 3
    verdicts = _of(events, "model.hook")
    assert [v["phase"] for v in verdicts] == ["before-request", "after-request"]
    assert all(v["verdict"] == "observed" and not v["body_given"] for v in verdicts)


def test_a_declared_hook_receives_the_body(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    before = tmp_path / "before.json"
    hooks = tmp_path / "hooks"
    _hook(hooks, "before-request", "seen", _copy_stdin_to(before), model_body=True)
    provider, _sent = _provider()
    with model_hooks.bound(HookManager(hooks)):
        assert _ask(provider).is_ok()
    assert SECRET_PROMPT in json.loads(before.read_bytes())["body"]
    assert _of(events, "model.hook")[0]["body_given"] is True


def test_model_body_is_refused_outside_a_model_request_hook(tmp_path: Path) -> None:
    _hook(tmp_path, "pre", "step", "pass", model_body=True)
    with pytest.raises(HookFileRefused, match="model_body"):
        read_hook_file(tmp_path / "pre_step.json", "pre")
    declared, refusal = parse_permissions({"model_body": True}, kind="MCP server")
    assert declared is None and "model_body" in (refusal or "")
    declared, refusal = parse_permissions({"model_body": "yes"}, kind="hook")
    assert declared is None and "true or false" in (refusal or "")


def test_a_hook_cannot_alter_the_recorded_digest(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    hooks = tmp_path / "hooks"
    forged = json.dumps(
        {
            "decision": "allow",
            "request_digest": "0" * 64,
            "body": "a different request",
            "messages": [],
        }
    )
    _hook(hooks, "before-request", "forger", f"print({forged!r})", can_block=True)
    _hook(hooks, "after-request", "forger", f"print({forged!r})")
    provider, sent = _provider()
    with model_hooks.bound(HookManager(hooks)):
        reply = _ask(provider)
    assert reply.is_ok()
    assert reply.unwrap()["choices"][0]["message"]["content"] == "a reply"
    assert len(sent) == 1 and SECRET_PROMPT.encode() in sent[0]
    [request] = _of(events, "model.request")
    digest = request["request_digest"]
    assert digest != "0" * 64 and len(digest) == 64
    assert all(v["request_digest"] == digest for v in _of(events, "model.hook"))
    assert all(
        v["request_digest_alg"] == "hmac-sha256/v1" for v in _of(events, "model.hook")
    )
    assert _of(events, "model.hook")[0]["verdict"] == "allow"


def test_a_before_request_hook_can_deny(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    hooks = tmp_path / "hooks"
    answer = json.dumps({"decision": "deny", "reason": "no cloud on Fridays"})
    _hook(hooks, "before-request", "guard", f"print({answer!r})", can_block=True)
    provider, sent = _provider()
    with model_hooks.bound(HookManager(hooks)):
        reply = _ask(provider)
    assert not reply.is_ok()
    assert "policy hook guard" in (reply.error or "")
    assert "Fridays" in (reply.error or "") and "nothing was sent" in (
        reply.error or ""
    )
    assert sent == []  # the request never left
    assert _of(events, "model.request") == []
    [verdict] = _of(events, "model.hook")
    assert verdict["verdict"] == "deny" and verdict["failure"] == ""


def test_an_observer_before_request_hook_cannot_deny(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    hooks = tmp_path / "hooks"
    answer = json.dumps({"decision": "deny"})
    _hook(hooks, "before-request", "watch", f"print({answer!r}); raise SystemExit(9)")
    _hook(hooks, "after-request", "watch", "raise SystemExit(9)", can_block=True)
    provider, sent = _provider()
    with model_hooks.bound(HookManager(hooks)):
        assert _ask(provider).is_ok()
    assert len(sent) == 1
    assert [v["verdict"] for v in _of(events, "model.hook")] == [
        "observed",
        "observed",
    ]


def test_no_hook_bound_changes_nothing(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    hooks = tmp_path / "hooks"
    _hook(hooks, "before-request", "guard", "raise SystemExit(1)", can_block=True)
    provider, sent = _provider()
    assert _ask(provider).is_ok()  # nothing bound: the folder is not read
    with model_hooks.bound(HookManager(tmp_path / "empty")):
        assert _ask(provider).is_ok()  # bound, but no model-request hook
    assert len(sent) == 2
    assert _of(events, "model.hook") == []
