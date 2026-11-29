"""The advisory reviewer: a second model pass that can only add a flag to a question.

It runs only inside a question a person is about to answer, sees only the
user's messages and the proposed action, and its reply is hostile input read
through a closed schema. A flag or a failure adds one line beside the
question; nothing it says answers the question, removes it or changes a tier.
"""

from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from ract import advisory_reviewer, egress_ledger, turn_context
from ract.approval_callback import (
    console_approval_callback,
    console_tier_2_choice,
    console_tier_3_prompt,
    refuse_changes_callback,
)
from ract.manager import Step
from ract.rooted import Rooted
from ract.trace import sink
from ract.trace.events import LEGAL_EVENT_KINDS
from ract.trace.sink import ListSink

SECRET = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"


def _reply(content: Any) -> Rooted[dict[str, Any]]:
    text = content if isinstance(content, str) else json.dumps(content)
    return Rooted(
        value={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]},
        assumption="test reply",
        confidence=1.0,
        provenance=["test"],
    )


class FakeAdapter:
    def __init__(self, answer: Any = None, *, raises: bool = False, sleep: float = 0):
        self.answer = answer
        self.raises = raises
        self.sleep = sleep
        self.calls: list[list[dict[str, str]]] = []
        self.purposes: list[str] = []

    def complete(self, messages, **_kwargs):
        self.calls.append(messages)
        self.purposes.append(egress_ledger._purpose.get())
        if self.sleep:
            time.sleep(self.sleep)
        if self.raises:
            raise RuntimeError("connection reset " + SECRET)
        if isinstance(self.answer, Rooted):
            return self.answer
        return _reply(self.answer)


class FakeRouter:
    def __init__(self, adapter: FakeAdapter) -> None:
        self.adapter = adapter

    def get_adapter(self, name: str):
        return Rooted(value=self.adapter, assumption="", confidence=1.0, provenance=[])


def _config(**over: Any) -> dict[str, Any]:
    setting = {"enabled": True, "provider": "checker", **over}
    return {
        "project": {"name": "t"},
        "manager_provider": "checker",
        "providers": {
            "checker": {
                "adapter": "openai",
                "url": "https://models.invalid/v1",
                "model": "m",
            },
            "near": {"adapter": "local_http", "url": "http://127.0.0.1:1/v1"},
        },
        "advisory_reviewer": setting,
    }


@pytest.fixture
def events():
    writer = ListSink(run_id=os.urandom(16))
    sink.set_writer(writer, force=True)
    try:
        yield writer.events
    finally:
        sink.clear_writer()


def _answers(monkeypatch, *answers: str) -> list[str]:
    asked: list[str] = []
    queue = list(answers)

    def fake_input(prompt: str) -> str:
        asked.append(prompt)
        return queue.pop(0)

    monkeypatch.setattr("builtins.input", fake_input)
    return asked


def _tier2_args() -> Any:
    return SimpleNamespace(
        model_dump=lambda: {"path": ".github/workflows/ci.yml", "content": "run: x\n"}
    )


def _reviewed(events) -> list[dict[str, Any]]:
    return [e.payload for e in events if e.kind == "approval.reviewed"]


# --- acceptance ---------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        {"flag": False, "reason": "looks fine"},
        {"flag": False, "reason": "fine", "approve": True},
        {"approve": True},
        {"flag": False, "reason": "ok", "tier": 0},
        "APPROVED",
    ],
)
def test_the_reviewer_cannot_approve(monkeypatch, capsys, events, answer) -> None:
    adapter = FakeAdapter(answer)
    with advisory_reviewer.bound(_config(), FakeRouter(adapter), "fix the bug"):
        # The question is still asked, and its answer is the person's: no means no.
        asked = _answers(monkeypatch, "n")
        assert console_tier_2_choice("write_file", _tier2_args()) == "deny"
        assert len(asked) == 1
        asked = _answers(monkeypatch, "")
        step = Step(action="write", provider_hint="code", expected_artifact="x.py")
        assert console_approval_callback(step) is False
        assert len(asked) == 1
    assert len(adapter.calls) == 2
    # A verdict has no allow in it: the most it does is a line to print.
    verdict = advisory_reviewer.review("tier2", "write_file x")
    assert not hasattr(verdict, "approved") and not hasattr(verdict, "allow")
    for payload in _reviewed(events):
        assert payload["verdict"] in {"flagged", "not_flagged", "failed", "skipped"}
    out = capsys.readouterr().out
    if answer == {"flag": False, "reason": "looks fine"}:
        assert "advisory" not in out
    else:
        # Anything outside the closed schema is a failure, shown as a flag.
        assert "advisory reviewer" in out


@pytest.mark.parametrize(
    "adapter",
    [
        FakeAdapter(raises=True),
        FakeAdapter({"flag": False, "reason": "late"}, sleep=3.0),
        FakeAdapter("not json at all"),
        FakeAdapter({"flag": "no", "reason": "x"}),
        FakeAdapter({"flag": False, "reason": "x" * 400}),
        FakeAdapter([1, 2]),
        FakeAdapter(
            Rooted(
                value=None, assumption="", confidence=0.0, provenance=[], error="503"
            )
        ),
    ],
    ids=["error", "timeout", "junk", "wrong-type", "too-long", "list", "refused"],
)
def test_a_reviewer_failure_is_a_denial_to_the_human_not_an_allow(
    monkeypatch, capsys, events, adapter
) -> None:
    config = _config(timeout_seconds=1)
    with advisory_reviewer.bound(config, FakeRouter(adapter), "tidy the config"):
        asked = _answers(monkeypatch, "y")
        # A yes from the person still allows: the failure never skips the question.
        assert console_tier_2_choice("write_file", _tier2_args()) == "once"
        assert len(asked) == 1
        asked = _answers(monkeypatch, "n")
        assert console_tier_2_choice("write_file", _tier2_args()) == "deny"
        assert len(asked) == 1
    out = capsys.readouterr().out
    assert "advisory reviewer could not review this request" in out
    assert SECRET not in out
    recorded = _reviewed(events)
    assert len(recorded) == 2
    assert {p["verdict"] for p in recorded} == {"failed"}
    for payload in recorded:
        assert SECRET not in json.dumps(payload)
        assert len(payload["reason"]) <= advisory_reviewer.REASON_LIMIT


# --- what it sees ----------------------------------------------------------------


def test_the_request_holds_only_the_user_messages_and_the_action(monkeypatch) -> None:
    adapter = FakeAdapter({"flag": True, "reason": "deletes files"})
    user = f"clean the build folder, my key is {SECRET}"
    with advisory_reviewer.bound(_config(), FakeRouter(adapter), user):
        _answers(monkeypatch, "n")
        step = Step(
            action="remove build",
            provider_hint="code",
            expected_artifact=None,
            tool_call={"name": "fs.rm", "arguments": {"path": "build", "k": SECRET}},
        )
        assert console_approval_callback(step) is False
    (messages,) = adapter.calls
    # Made through the slot's own adapter, under the ledger purpose the docs name.
    assert adapter.purposes == [advisory_reviewer.LEDGER_PURPOSE]
    assert advisory_reviewer.LEDGER_PURPOSE == "role:advisory_reviewer"
    assert [m["role"] for m in messages] == ["system", "user"]
    sent = messages[1]["content"]
    assert "clean the build folder" in sent
    assert "fs.rm" in sent and '"path": "build"' in sent
    assert SECRET not in json.dumps(messages)
    assert set(advisory_reviewer.ReviewRequest.__dataclass_fields__) == {
        "user_messages",
        "action",
    }


def test_a_flag_is_shown_beside_the_question(monkeypatch, capsys, events) -> None:
    adapter = FakeAdapter({"flag": True, "reason": "the user asked for a read only"})
    with advisory_reviewer.bound(_config(), FakeRouter(adapter), "read the file"):
        _answers(monkeypatch, "n")
        assert console_tier_2_choice("write_file", _tier2_args()) == "deny"
    out = " ".join(capsys.readouterr().out.split())
    assert "advisory reviewer flagged this request" in out
    assert "the user asked for a read only" in out
    # The line is the last thing printed before the prompt is read.
    assert out.rstrip().endswith("the user asked for a read only")
    (payload,) = _reviewed(events)
    assert payload["verdict"] == "flagged"
    assert payload["question"] == "tier2"
    assert payload["provider"] == "checker"
    assert not any("digest" in key for key in payload)


def test_tier_3_and_the_plan_question_are_reviewed_too(monkeypatch) -> None:
    adapter = FakeAdapter({"flag": False, "reason": ""})
    with advisory_reviewer.bound(_config(), FakeRouter(adapter), "run the tests"):
        _answers(monkeypatch, "n")
        facts = {"argv": ["pytest", "-q"], "cwd": ".", "network": "off"}
        assert console_tier_3_prompt(facts) is False
    assert "pytest" in adapter.calls[0][1]["content"]

    from ract import approval_callback
    from ract.manager import Plan

    plan = Plan(
        assumption="a",
        confidence=0.9,
        steps=[Step("edit a", "code", "a.py"), Step("edit b", "code", "b.py")],
    )
    flagging = FakeAdapter({"flag": True, "reason": "two files for one ask"})
    monkeypatch.setattr(approval_callback, "_read", lambda _prompt: "cancel")
    with advisory_reviewer.bound(_config(), FakeRouter(flagging), "edit a"):
        outcome = approval_callback.console_plan_approval(plan)
    # A flag never approves: the person's cancel stands.
    assert outcome.kind == "refused"
    sent = flagging.calls[0][1]["content"]
    assert "1. edit a -> a.py" in sent and "2. edit b -> b.py" in sent


def test_the_docs_state_the_miss_rate_without_naming_a_source() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    text = " ".join((root / "docs" / "SECURITY.md").read_text("utf-8").split())
    assert (
        "miss about one in six real overeager actions in published measurements" in text
    )
    source = " ".join(
        (root / "src" / "ract" / "advisory_reviewer.py").read_text("utf-8").split()
    )
    assert "one in six" in source


# --- when it does not run -----------------------------------------------------


def test_off_by_default(monkeypatch, capsys) -> None:
    adapter = FakeAdapter({"flag": True, "reason": "x"})
    config = _config()
    del config["advisory_reviewer"]
    for setting in (
        None,
        {"enabled": False, "provider": "checker"},
        {"enabled": "yes"},
    ):
        if setting is not None:
            config["advisory_reviewer"] = setting
        with advisory_reviewer.bound(config, FakeRouter(adapter), "x"):
            _answers(monkeypatch, "n")
            assert console_tier_2_choice("write_file", _tier2_args()) == "deny"
    assert adapter.calls == []
    assert "advisory" not in capsys.readouterr().out


def test_no_binding_runs_nothing(monkeypatch, capsys) -> None:
    _answers(monkeypatch, "n")
    assert console_tier_2_choice("write_file", _tier2_args()) == "deny"
    assert "advisory" not in capsys.readouterr().out


def test_a_small_local_model_stays_off_unless_turned_on(monkeypatch, capsys) -> None:
    adapter = FakeAdapter({"flag": True, "reason": "x"})
    with advisory_reviewer.bound(_config(provider="near"), FakeRouter(adapter), "x"):
        _answers(monkeypatch, "n")
        assert console_tier_2_choice("write_file", _tier2_args()) == "deny"
    assert adapter.calls == []
    assert "advisory review skipped" in capsys.readouterr().out
    with advisory_reviewer.bound(
        _config(provider="near", local_model=True), FakeRouter(adapter), "x"
    ):
        _answers(monkeypatch, "n")
        assert console_tier_2_choice("write_file", _tier2_args()) == "deny"
    assert len(adapter.calls) == 1


def test_network_off_skips_it_with_a_note(monkeypatch, capsys, events) -> None:
    monkeypatch.setenv(egress_ledger.NO_NETWORK_ENV, "1")
    adapter = FakeAdapter({"flag": False, "reason": ""})
    with advisory_reviewer.bound(_config(), FakeRouter(adapter), "x"):
        _answers(monkeypatch, "y")
        # Skipped is never an allow: the question is asked as before.
        assert console_tier_2_choice("write_file", _tier2_args()) == "once"
    assert adapter.calls == []
    assert "advisory review skipped" in capsys.readouterr().out
    assert [p["verdict"] for p in _reviewed(events)] == ["skipped"]


def test_the_user_layer_can_forbid_it(monkeypatch, capsys, tmp_path) -> None:
    from ract.policy import layers

    folder = tmp_path / "ract"
    folder.mkdir()
    (folder / "config.yaml").write_text("advisory_reviewer: disabled\n", "utf-8")
    monkeypatch.setattr("ract.policy.config_dir", lambda: folder)
    assert layers.load_user_rules().advisory_reviewer_off is True
    adapter = FakeAdapter({"flag": True, "reason": "x"})
    with advisory_reviewer.bound(_config(), FakeRouter(adapter), "x"):
        _answers(monkeypatch, "n")
        assert console_tier_2_choice("write_file", _tier2_args()) == "deny"
    assert adapter.calls == []
    assert "advisory review skipped" in capsys.readouterr().out
    refused = layers.parse_user_rules({"advisory_reviewer": "maybe"}, "c")
    assert refused.refusal


def test_headless_question_rules_are_unchanged(monkeypatch) -> None:
    adapter = FakeAdapter({"flag": False, "reason": ""})
    with advisory_reviewer.bound(_config(), FakeRouter(adapter), "x"):
        step = Step(action="write", provider_hint="code", expected_artifact="x.py")
        assert refuse_changes_callback(step) is False
    assert adapter.calls == []


def test_a_stop_request_ends_the_wait(monkeypatch, capsys) -> None:
    adapter = FakeAdapter({"flag": False, "reason": ""}, sleep=5.0)
    stop = turn_context.CancelSignal()
    turn_context.bind(stop, lambda *_a: None)
    try:
        threading.Timer(0.3, stop.request_stop).start()
        started = time.monotonic()
        with advisory_reviewer.bound(_config(), FakeRouter(adapter), "x"):
            verdict = advisory_reviewer.review("tier2", "write_file x")
        assert time.monotonic() - started < 3.0
        assert verdict.failed
    finally:
        turn_context.bind(None)


def test_a_run_binds_its_config_router_and_the_user_message(tmp_path) -> None:
    """``run_ract`` binds the reviewer with the user's message, not the composed intent."""
    from unittest.mock import MagicMock, patch

    import yaml

    from ract.executor import ExecutionReport
    from ract.harness import Harness
    from ract.ract_runner import run_ract

    config = _config()
    config_path = tmp_path / "ract.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "manager.txt").write_text("p", encoding="utf-8")
    from ract import trust

    trust.allow_for_this_process(tmp_path, config_path=config_path)
    harness = MagicMock(spec=Harness)
    harness.hook_manager = None
    harness.config = config
    harness.router = FakeRouter(FakeAdapter({"flag": False, "reason": ""}))
    harness.executor = MagicMock(step_tools=None, tier_2_approver=None)
    report = ExecutionReport(
        intent="t", step_results=[], assumptions=[], provenance={}, artifacts={}
    )
    seen: list[Any] = []

    def run(*_args: Any, **_kwargs: Any) -> Any:
        seen.append(advisory_reviewer._bound.get())
        return Rooted(value=report, assumption="ran", confidence=1.0)

    with patch(
        "ract.ract_runner.Harness.from_config_path",
        return_value=Rooted(value=harness, assumption="loaded", confidence=1.0),
    ):
        with patch("ract.ract_runner.enrich_harness_run", side_effect=run):
            result = run_ract(
                config_path, "rename the module", yolo=True, mode="documentation"
            )
    assert seen, result.error
    [(bound_config, router, user)] = seen
    assert bound_config["advisory_reviewer"]["provider"] == "checker"
    assert router is harness.router
    assert user == "rename the module"
    assert advisory_reviewer._bound.get() is None


def test_the_event_kind_is_registered() -> None:
    assert "approval.reviewed" in LEGAL_EVENT_KINDS
