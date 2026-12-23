"""A second request in one interactive session reaches the planner.

Since 0.6.0 every turn after the first resumed the session, and the resume
replaced the new line with the session's first request. These tests send
the lines through the real run layer with only the model stubbed.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from ract import cli
from ract.harness import Harness
from ract.manager import Plan, Step
from ract.ract_runner import _session_store_for, run_ract
from ract.repl import ReplSession
from ract.rooted import Rooted


def _write_config(tmp_path: Path) -> Path:
    config = {
        "project": {"name": "second-line"},
        "manager_provider": "local",
        "providers": {
            "local": {
                "adapter": "local_http",
                "url": "http://127.0.0.1:11434/v1",
                "model": "test-model",
            }
        },
    }
    config_path = tmp_path / "ract.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "manager.txt").write_text("You help.", encoding="utf-8")
    return config_path


def _stub_harness() -> MagicMock:
    plan = Plan(assumption="planned", confidence=0.9, steps=[Step("a", "b", "c")])
    harness = MagicMock(spec=Harness)
    harness.planner = MagicMock()
    harness.planner.plan.return_value = Rooted(
        value=plan, assumption="planned", confidence=0.9
    )
    return harness


def _planned(harness: MagicMock) -> list[str]:
    return [call.args[0] for call in harness.planner.plan.call_args_list]


def _dry(config_path: Path, harness: MagicMock, intent: str, **kwargs):
    with patch(
        "ract.ract_runner.Harness.from_config_path",
        return_value=Rooted(value=harness, assumption="loaded", confidence=1.0),
    ):
        return run_ract(config_path, intent, dry_run=True, session_id="s1", **kwargs)


def test_a_resume_with_new_text_plans_the_new_text(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path)
    harness = _stub_harness()
    assert _dry(config_path, harness, "explain the package layout").is_ok()
    assert _dry(config_path, harness, "What is 2 + 2?", resume=True).is_ok()
    second = _planned(harness)[1]
    assert "This request: What is 2 + 2?" in second
    assert "Earlier request: explain the package layout" in second
    assert "Continue with original intent" not in second


def test_a_resume_with_no_new_text_continues_the_stored_request(
    tmp_path: Path,
) -> None:
    config_path = _write_config(tmp_path)
    harness = _stub_harness()
    assert _dry(config_path, harness, "explain the package layout").is_ok()
    assert _dry(config_path, harness, "", resume=True).is_ok()
    second = _planned(harness)[1]
    assert "Continue with original intent: explain the package layout" in second
    assert "This request:" not in second


def test_the_saved_record_holds_the_line_the_person_typed(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path)
    harness = _stub_harness()
    store = _session_store_for(config_path)
    assert _dry(config_path, harness, "explain the package layout").is_ok()
    assert _dry(config_path, harness, "What is 2 + 2?", resume=True).is_ok()
    assert store.load("s1")["intent"] == "What is 2 + 2?"
    # A resume with no new text keeps the request it continued.
    assert _dry(config_path, harness, "", resume=True).is_ok()
    assert store.load("s1")["intent"] == "What is 2 + 2?"


def test_the_second_line_of_a_session_reaches_the_planner(
    tmp_path: Path, monkeypatch
) -> None:
    """Two lines typed in one session, through the real CLI and run layer.

    The run is planned only (the model is stubbed, nothing is executed):
    the CLI's call reaches the real run_ract with the session and the
    resume the session chose.
    """
    config_path = _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    harness = _stub_harness()

    def plan_only(config, intent, **kwargs):
        kwargs["dry_run"] = True
        return run_ract(config, intent, **kwargs)

    monkeypatch.setattr("ract.cli.run_ract", plan_only)
    session = ReplSession(
        config_path,
        dispatch=cli.main,
        read_line=lambda prompt: "",
        console=MagicMock(),
        verbs=cli.CLI_VERBS,
    )
    with patch(
        "ract.ract_runner.Harness.from_config_path",
        return_value=Rooted(value=harness, assumption="loaded", confidence=1.0),
    ):
        cli.main(session.build_run_argv("explain the package layout"))
        second = session.build_run_argv("What is 2 + 2?")
        assert "--resume" in second
        cli.main(second)
    planned = _planned(harness)
    assert len(planned) == 2
    assert "What is 2 + 2?" in planned[1]
