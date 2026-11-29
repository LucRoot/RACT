from __future__ import annotations

_SENTINEL = object()

import pytest

from ract.git_mode import GitMode, _SENTINEL


def test_enable_toggles_enabled_flag():
    mode = GitMode()
    assert not mode.is_enabled()
    mode.enable()
    assert mode.is_enabled()
    mode.disable()
    assert not mode.is_enabled()


def test_is_enabled_reflects_state():
    mode = GitMode()
    assert mode.is_enabled() is False
    mode.enable()
    assert mode.is_enabled() is True
    mode.disable()
    assert mode.is_enabled() is False


def test_stage_raises_when_disabled():
    mode = GitMode()
    with pytest.raises(RuntimeError, match="Git mode is not enabled"):
        mode.stage(["src/main.py"])
    # CLI_EXPECTATIONS.md row 12: the bare sentence named no way to enable it.
    with pytest.raises(RuntimeError, match=r"git_mode: true"):
        mode.stage(["src/main.py"])


def test_stage_returns_plan_with_correct_assumption_and_steps():
    mode = GitMode()
    mode.enable()
    plan = mode.stage(["src/main.py"])
    assert plan.assumption == "Stage files for commit"
    assert plan.confidence == 0.95
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert step.action == "git add"
    assert step.provider_hint == "subprocess"
    assert step.expected_artifact == "staged files"


def test_commit_returns_plan_with_message_and_confidence():
    mode = GitMode()
    mode.enable()
    plan = mode.commit(message="Fix bug")
    assert plan.assumption == "Commit with message: Fix bug"
    assert plan.confidence == 0.97
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert step.action == "git commit"
    assert step.provider_hint == "subprocess"
    assert step.expected_artifact == "commit"


def test_commit_without_message_uses_default():
    mode = GitMode()
    mode.enable()
    plan = mode.commit()
    assert plan.assumption == "Commit with message: Automated commit"


def test_stage_and_commit_raise_when_not_enabled():
    mode = GitMode()
    with pytest.raises(RuntimeError, match="Git mode is not enabled"):
        mode.stage(["file"])
    with pytest.raises(RuntimeError, match="Git mode is not enabled"):
        mode.commit("msg")


def test_root_knot_sentinel_is_defined_in_module():
    # Verify that the module defines exactly one _SENTINEL sentinel
    import ract.git_mode as mod

    assert hasattr(mod, "_SENTINEL")
    assert _SENTINEL is mod._SENTINEL


def test_commit_files_stages_and_commits_existing_paths(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    mode = GitMode()
    mode.enable()

    file = tmp_path / "src" / "foo.py"
    file.parent.mkdir()
    file.write_text("x", encoding="utf-8")

    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(mode, "_run_git", fake_run)
    result = mode.commit_files([str(file)], message="Add foo")

    assert result.returncode == 0
    assert ["git", "add", str(file)] in calls
    assert any(c[:2] == ["git", "commit"] and "Add foo" in c for c in calls)


def test_commit_files_skips_missing_paths(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    mode = GitMode()
    mode.enable()

    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(mode, "_run_git", fake_run)
    result = mode.commit_files(["missing.py"], message="Add foo")

    assert result.returncode == 0
    assert ["git", "add"] not in calls and ["git", "commit"] not in calls
    assert "None of" in result.stdout


def test_commit_files_resets_on_commit_failure(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    mode = GitMode()
    mode.enable()

    file = tmp_path / "src" / "foo.py"
    file.parent.mkdir()
    file.write_text("x", encoding="utf-8")

    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[:2] == ["git", "commit"]:
            return MagicMock(returncode=1, stdout="", stderr="bad commit")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(mode, "_run_git", fake_run)
    with pytest.raises(RuntimeError, match="Git commit failed"):
        mode.commit_files([str(file)], message="Add foo")

    assert any(c[:3] == ["git", "reset", "HEAD"] for c in calls)


def test_enabled_in_takes_only_exactly_true():
    from ract.git_mode import enabled_in

    assert enabled_in({"git_mode": True}) is True
    for value in (False, None, "true", "yes", 1):
        assert enabled_in({"git_mode": value}) is False
    assert enabled_in({}) is False
    assert enabled_in(None) is False


def _repo(path):
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=path, check=True, capture_output=True)
    return path


def test_refusal_names_git_mode_when_it_is_not_enabled(tmp_path):
    from ract.git_mode import refusal

    _repo(tmp_path)
    error = refusal({}, tmp_path)
    assert error is not None and "git_mode: true" in error


def test_refusal_names_the_repository_outside_one(tmp_path):
    from ract.git_mode import refusal

    error = refusal({"git_mode": True}, tmp_path)
    assert error is not None and "top of a git repository" in error


def test_refusal_in_a_subfolder_of_a_repository(tmp_path):
    # A project inside a parent repository would commit (and branch) in the
    # parent; it is refused like a folder outside any repository.
    from ract.git_mode import refusal

    _repo(tmp_path)
    project = tmp_path / "sub"
    project.mkdir()
    error = refusal({"git_mode": True}, project)
    assert error is not None and "top of a git repository" in error


def test_refusal_says_a_quoted_or_numeric_value_is_not_true(tmp_path):
    from ract.git_mode import refusal

    _repo(tmp_path)
    for value in ("true", 1, "yes"):
        error = refusal({"git_mode": value}, tmp_path)
        assert error is not None
        assert "`git_mode` must be true (unquoted)" in error
    plain = refusal({"git_mode": False}, tmp_path)
    assert plain is not None and "git_mode: true" in plain
    assert "unquoted" not in plain


def test_refusal_when_git_does_not_answer(tmp_path, monkeypatch, capsys):
    import subprocess

    import ract.git_mode as mod

    seen = {}

    def slow(*args, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(cmd="git", timeout=30)

    monkeypatch.setattr(mod, "run_git", slow)
    error = mod.refusal({"git_mode": True}, tmp_path)
    assert seen.get("timeout") == 30
    assert error is not None and "did not answer within 30 s" in error
    assert "nothing was run" in error
    assert "git_mode" in capsys.readouterr().err


def test_refusal_when_git_cannot_be_started(tmp_path, monkeypatch, capsys):
    import ract.git_mode as mod

    def missing(*args, **kwargs):
        raise FileNotFoundError("no git here")

    monkeypatch.setattr(mod, "run_git", missing)
    error = mod.refusal({"git_mode": True}, tmp_path)
    assert error is not None and "git could not be started" in error
    assert "top of a git repository" not in error
    assert "git could not be started" in capsys.readouterr().err


def test_every_git_mode_refusal_is_exit_2_with_a_hint_naming_both_switches():
    from ract import config_errors
    from ract.session_turn import exit_code_for, hint_for

    for sentence in (
        config_errors.GIT_MODE_NOT_ENABLED,
        config_errors.GIT_MODE_NOT_TRUE,
        config_errors.GIT_MODE_NOT_TOP,
        config_errors.git_mode_unchecked("git could not be started"),
    ):
        assert exit_code_for(sentence) == 2, sentence
        hint = hint_for(sentence)
        assert "--mode git" in hint and "/set task git" in hint, hint


def test_a_failed_commit_has_its_own_hint():
    from ract.session_turn import hint_for

    hint = hint_for("Git commit failed: nothing to commit")
    assert "not committed" in hint and "by hand" in hint


def test_commit_calls_have_a_time_limit(tmp_path, monkeypatch):
    import ract.git_mode as mod

    seen = {}

    def fake_run_git(*args, **kwargs):
        seen.update(kwargs)
        from unittest.mock import MagicMock

        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(mod, "run_git", fake_run_git)
    GitMode(root=tmp_path)._run_git(["git", "status"])
    assert seen.get("timeout") == 30


def test_a_dry_run_or_question_in_git_mode_is_not_refused(tmp_path, monkeypatch):
    # They commit nothing, so the git-mode check does not apply to them.
    from ract import ract_runner

    (tmp_path / "ract.yaml").write_text(
        "project:\n  name: p\nmanager_provider: local\nproviders: {}\n",
        encoding="utf-8",
    )
    reached = []

    def ran(*args, **kwargs):
        reached.append(kwargs)
        return ract_runner.Rooted(
            value=None, assumption="a", confidence=0.0, provenance=[], error="stub"
        )

    monkeypatch.setattr(ract_runner, "_trusted_run", ran)
    for flag in ("dry_run", "ask"):
        result = ract_runner.run_ract(
            tmp_path / "ract.yaml", "do it", mode="git", **{flag: True}
        )
        assert result.error == "stub", result.error
    assert len(reached) == 2


def test_refusal_is_none_in_a_repository_with_git_mode(tmp_path):
    from ract.git_mode import refusal

    assert refusal({"git_mode": True}, _repo(tmp_path)) is None


def test_git_mode_refusals_are_configuration_exits_with_their_hint():
    from ract import config_errors
    from ract.session_turn import exit_code_for, hint_for

    assert exit_code_for(config_errors.GIT_MODE_NOT_ENABLED) == 2
    assert exit_code_for(config_errors.GIT_MODE_NOT_TOP) == 2
    assert "git_mode: true" in hint_for(config_errors.GIT_MODE_NOT_ENABLED)
    assert "git init" in hint_for(config_errors.GIT_MODE_NOT_TOP)


def test_run_ract_refuses_git_mode_before_its_trace(tmp_path, monkeypatch):
    from ract import ract_runner

    (tmp_path / "ract.yaml").write_text(
        "project:\n  name: p\nmanager_provider: local\nproviders: {}\n",
        encoding="utf-8",
    )
    _repo(tmp_path)

    def not_reached(*args, **kwargs):
        raise AssertionError("the run started")

    monkeypatch.setattr(ract_runner, "_trusted_run", not_reached)
    opens = ract_runner.trace_opens()
    result = ract_runner.run_ract(tmp_path / "ract.yaml", "do it", mode="git")
    assert not result.is_ok()
    assert "git_mode: true" in (result.error or "")
    assert ract_runner.trace_opens() == opens


def test_commit_files_runs_git_in_its_root(tmp_path, monkeypatch):
    import ract.git_mode as mod

    seen = {}

    def fake_run_git(*args, cwd=None, **kwargs):
        seen["cwd"] = cwd
        return subprocess_result()

    def subprocess_result():
        from unittest.mock import MagicMock

        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(mod, "run_git", fake_run_git)
    GitMode(root=tmp_path)._run_git(["git", "status"])
    assert seen["cwd"] == tmp_path


# RACT 0.1.1 - Trust and tooling
