"""V7-R18: the prefix digest of a request, recorded in ``context.assembled``.

The static part of a request (the system text and the tool schemas, in the order
given) is digested as a prefix. A conversation that only appends messages keeps
the prefix digest; a changed system text or a reordered tool list changes it, so
a prefix change is visible in the trace. The field is new, outside the hashed
envelope, and the closed key set of the model events names it.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from ract.trace.model_record import record_request, verify_kept_bodies
from ract.trace.run_trace import run_trace
from ract.trace.writer import EventReader

RUN = "fedcba9876543210fedcba9876543210"
TOOLS_A = [
    {"type": "function", "function": {"name": "read_file"}},
    {"type": "function", "function": {"name": "grep"}},
]
TOOLS_B = list(reversed(TOOLS_A))


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "state"
    home.mkdir()
    for key in (
        "LOCALAPPDATA",
        "APPDATA",
        "HOME",
        "USERPROFILE",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.setenv(key, str(home))
    return tmp_path / "repo"


def _request(system: str, user_turns: list[str], tools: list[dict]) -> list[dict]:
    messages: list[dict] = [{"role": "system", "content": system}]
    for text in user_turns:
        messages.append({"role": "user", "content": text})
    return messages


def _record(repo: Path, messages: list[dict], tools: list[dict]) -> str:
    body = repr((messages, tools)).encode("utf-8")
    with run_trace(repo, RUN, keep_prompts=True) as writer:
        record_request(
            provider="sample",
            model="sample-model",
            adapter="sample",
            body=body,
            messages=messages,
            tools=tools,
        )
    last = [
        ev
        for ev in EventReader.read_all_events(writer.path)
        if ev.kind == "context.assembled"
    ][-1]
    return str(last.payload["prefix_digest"])


def test_appended_messages_keep_the_prefix_digest(state: Path) -> None:
    first = _record(state, _request("be brief", ["hello"], TOOLS_A), TOOLS_A)
    second = _record(state, _request("be brief", ["hello", "more"], TOOLS_A), TOOLS_A)
    assert first == second


def test_a_changed_system_text_changes_the_prefix_digest(state: Path) -> None:
    before = _record(state, _request("be brief", ["hi"], TOOLS_A), TOOLS_A)
    after = _record(state, _request("be long", ["hi"], TOOLS_A), TOOLS_A)
    assert before != after


def test_reordered_tools_change_the_prefix_digest(state: Path) -> None:
    before = _record(state, _request("be brief", ["hi"], TOOLS_A), TOOLS_A)
    after = _record(state, _request("be brief", ["hi"], TOOLS_B), TOOLS_B)
    assert before != after


def _two_system_messages(first: str, second: str) -> list[dict]:
    return [
        {"role": "system", "content": first},
        {"role": "system", "content": second},
        {"role": "user", "content": "hi"},
    ]


def test_two_splits_of_the_same_system_text_give_different_digests(
    state: Path,
) -> None:
    # "ab" + "c" and "a" + "bc" join to the same bytes; each part is
    # length-prefixed, so the prefix digests differ.
    one = _record(state, _two_system_messages("ab", "c"), TOOLS_A)
    two = _record(state, _two_system_messages("a", "bc"), TOOLS_A)
    assert one != two


def _blocks(text: str) -> list[dict]:
    return [
        {"role": "system", "content": [{"type": "text", "text": text}]},
        {"role": "user", "content": "hi"},
    ]


def test_a_change_inside_list_of_blocks_system_content_changes_the_digest(
    state: Path,
) -> None:
    one = _record(state, _blocks("be brief"), TOOLS_A)
    two = _record(state, _blocks("be long"), TOOLS_A)
    assert one != two


def test_list_content_and_its_json_text_give_different_digests(
    state: Path,
) -> None:
    from ract.canonical import dumps_jcs  # noqa: PLC0415

    blocks = [{"type": "text", "text": "x"}]
    as_list = [{"role": "system", "content": blocks}, {"role": "user", "content": "hi"}]
    as_text = [
        {"role": "system", "content": dumps_jcs(blocks).decode("utf-8")},
        {"role": "user", "content": "hi"},
    ]
    assert _record(state, as_list, TOOLS_A) != _record(state, as_text, TOOLS_A)


@pytest.mark.parametrize(
    "content",
    [
        [{"type": "text", "text": "x", "weight": float("nan")}],
        [{"type": "text", "text": "x", "weight": float("inf")}],
    ],
)
def test_system_content_the_encoder_refuses_refuses_the_request(
    state: Path, content: list
) -> None:
    from ract.trace.model_record import RequestRefused  # noqa: PLC0415
    from ract.trace.run_trace import trace_path  # noqa: PLC0415

    messages = [{"role": "system", "content": content}]
    with pytest.raises(RequestRefused):
        with run_trace(state, RUN, keep_prompts=True):
            record_request(
                provider="sample",
                model="sample-model",
                adapter="sample",
                body=b"{}",
                messages=messages,
                tools=TOOLS_A,
            )
    path = trace_path(state, RUN)
    written = EventReader.read_all_events(path) if path.is_file() else []
    assert not [ev for ev in written if ev.kind == "context.assembled"]


def test_the_digest_frames_each_part_with_its_length() -> None:
    from ract.trace.model_record import _prefix_digest  # noqa: PLC0415

    def frame(part: bytes) -> bytes:
        return len(part).to_bytes(8, "big") + part

    expected = hashlib.sha256(
        (2).to_bytes(8, "big") + frame(b"ab") + frame(b"c") + frame(b"[]")
    ).hexdigest()
    assert _prefix_digest([b"ab", b"c"], b"[]") == expected
    # A system part may not run into the tool bytes either.
    assert _prefix_digest([b"ab"], b"c") != _prefix_digest([b"a"], b"bc")
    assert _prefix_digest([], b"") != _prefix_digest([b""], b"")


def test_the_new_field_is_in_the_closed_key_set_and_verifies(state: Path) -> None:
    _record(state, _request("be brief", ["hi"], TOOLS_A), TOOLS_A)
    from ract.trace.run_trace import trace_path  # noqa: PLC0415

    assert verify_kept_bodies(trace_path(state, RUN)) == []
