"""The headless contract: `ract -p --no-prompt` denies instead of asking.

A headless run has nobody to answer, so every action that would ask a
person is denied and listed in the result's `denials`, never approved.
`--no-prompt` states that mode, and refuses the two flags that answer a
question in advance (`--accept-edits`, `--trust-project`). A refused
change made by `default` mode is listed in `denials` too, with or without
the flag. Fake model server; no prompt function may be called.
"""

from __future__ import annotations

import builtins
import io
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from ract import approval_callback, console_interrupt, ract_runner, redaction
from ract.headless import run_headless
from tests.test_session_turn import _repo

DOCS = Path(__file__).resolve().parents[1] / "docs"


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every user folder points into the test's own temporary folder."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(home))
    for name in (
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.setenv(name, str(home / name.lower()))


@pytest.fixture
def no_asking(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every way RACT asks a person fails the test, and is recorded."""
    asked: list[str] = []

    def refuse(name: str) -> Any:
        def ask(*_args: Any, **_kwargs: Any) -> Any:
            asked.append(name)
            raise AssertionError(f"a headless run asked a person: {name}")

        return ask

    monkeypatch.setattr(builtins, "input", refuse("input"))
    monkeypatch.setattr(console_interrupt, "read_line", refuse("read_line"))
    monkeypatch.setattr(approval_callback, "read_line", refuse("read_line"))
    for name in (
        "console_approval_callback",
        "console_plan_approval",
        "console_tier_2_choice",
        "console_tier_3_prompt",
        "console_git_init_offer",
    ):
        monkeypatch.setattr(approval_callback, name, refuse(name))
        monkeypatch.setattr(ract_runner, name, refuse(name))
    return asked


def _run(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, *flags: str
) -> tuple[int, dict[str, Any], str, bool]:
    """One in-process `ract -p ... --output-format json` run.

    The last value is True when src/calc.py is unchanged.
    """
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    calc = ws / "src" / "calc.py"
    before = calc.read_bytes()
    monkeypatch.chdir(ws)
    out, err = io.StringIO(), io.StringIO()
    code = run_headless(
        ["-p", *flags, "fix add", "--output-format", "json"],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    result = json.loads(out.getvalue())
    return code, result, err.getvalue(), calc.read_bytes() == before


def test_headless_denies_instead_of_asking_and_lists_the_denials(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, no_asking: list[str]
) -> None:
    code, result, _err, unchanged = _run(
        tmp_path, fake_model_server, monkeypatch, "--no-prompt"
    )

    assert no_asking == []  # nobody was asked
    assert code == result["exit_code"] == 3
    assert result["schema"] == "ract.result/1"
    assert result["error"]["kind"] == "refused"
    assert result["changed"] == [] and unchanged
    assert result["session"].startswith("h-")
    assert set(result["cost"]) >= {"tokens_in", "tokens_out"}
    assert result["denials"], "the refused change is not listed"
    for denial in result["denials"]:
        assert set(denial) == {"rule", "action", "tier"}
        assert denial["tier"] == "T2"
    assert any("src/calc.py" in d["action"] for d in result["denials"])


def test_a_default_mode_refusal_is_listed_without_the_flag(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, no_asking: list[str]
) -> None:
    code, result, _err, unchanged = _run(tmp_path, fake_model_server, monkeypatch)

    assert no_asking == []
    assert code == 3 and unchanged
    assert result["denials"]
    assert any("src/calc.py" in d["action"] for d in result["denials"])


@pytest.mark.parametrize("flag", ["--accept-edits", "--trust-project"])
def test_no_prompt_refuses_a_flag_that_answers_in_advance(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, flag: str
) -> None:
    code, result, err, unchanged = _run(
        tmp_path, fake_model_server, monkeypatch, "--no-prompt", flag
    )

    assert code == result["exit_code"] == 2
    assert result["error"]["kind"] == "usage"
    assert flag in result["error"]["message"]
    assert result["turns"] == 0 and result["changed"] == [] and unchanged
    assert flag in err


def test_a_denied_action_is_masked_before_it_is_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import turn_context
    from ract.manager import Step

    secret = "k" * 30 + "SECRETVALUE"
    # The known values are put back as they were when the test ends.
    monkeypatch.setattr(redaction, "_known", redaction._known)
    assert redaction.register_known(secret)
    seen: list[tuple[str, dict[str, Any]]] = []
    turn_context.bind(threading.Event(), lambda kind, data: seen.append((kind, data)))
    try:
        step = Step(
            action="x" * 150 + secret + " and more",
            provider_hint="coder",
            expected_artifact="src/calc.py",
        )
        assert approval_callback.refuse_changes_callback(step) is False
    finally:
        turn_context.bind(None)
    actions = [d["action"] for kind, d in seen if kind == "approval.requested"]
    assert len(actions) == 1
    assert "SECRETVALUE" not in actions[0]
    assert "k" * 5 not in actions[0]


def test_a_refused_plan_is_listed_as_one_denial() -> None:
    from ract import turn_context
    from ract.headless import denials
    from ract.manager import Plan, Step
    from ract.session_events import EventStream, SessionEvent

    stream = EventStream(session="s-no-prompt")
    seen: list[SessionEvent] = []
    stream.subscribe(seen.append)
    plan = Plan(
        assumption="",
        confidence=0.5,
        steps=[
            Step(action="edit a", provider_hint="", expected_artifact="src/a.py"),
            Step(action="edit b", provider_hint="", expected_artifact="src/b.py"),
        ],
    )
    turn_context.bind(
        threading.Event(), lambda kind, data: stream.emit(kind, data, turn=1)
    )
    try:
        resolution = approval_callback.refuse_plan_needing_approval(plan)
    finally:
        turn_context.bind(None)
    assert resolution is not None and resolution.kind == "refused"
    assert denials(seen) == [
        {
            "rule": "default-mode plan",
            "action": "a plan of 2 steps that changes src/a.py, src/b.py",
            "tier": "T2",
        }
    ]


def test_the_docs_say_exit_0_is_not_a_check_of_the_work() -> None:
    text = " ".join((DOCS / "EVENTS_SESSION.md").read_text("utf-8").split())
    assert "exit code 0 means the run finished" in text
    assert "not that the work is correct" in text
    assert "--no-prompt" in text


def test_the_help_names_no_prompt(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_headless(["-p", "--help"]) == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "--no-prompt" in help_text
    assert "Exit 0 means the run finished, not that the work is correct" in help_text
