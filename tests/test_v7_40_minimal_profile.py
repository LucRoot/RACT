"""V7-40: the minimal profile (v0.7 WP4).

``--profile minimal`` is chosen by the operator's flag, never by the model. It loads no hook, no MCP
server and no retrieval index; every spine check stays on (path jail, tier-2 approval, the budget).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import ract.tools.read  # noqa: F401  (registers the read-only tools)
import ract.tools.write  # noqa: F401  (registers the write tools)
from ract import tools as tool_layer
from ract.harness import Harness
from tests.test_session_turn import _repo

SRC_ROOT = Path(tool_layer.__file__).resolve().parents[2]


def _workspace(tmp_path: Path, fake_model_server):  # noqa: ANN001
    server = fake_model_server("baseline_j4_today")
    return _repo(tmp_path, server.base_url)


def _harness(ws: Path) -> Harness:
    rooted = Harness.from_config_path(ws / "ract.yaml")
    assert rooted.is_ok(), rooted.error
    return rooted.unwrap()


def _child_env(state: Path) -> dict[str, str]:
    # XDG_STATE_HOME leads the child to its own state folder on Linux, as HOME
    # does elsewhere; without it the child would inherit the whole pytest
    # run's shared one, and its trace would land outside this test's state.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE", "XDG_STATE_HOME"):
        env[key] = str(state)
    env["PYTHONPATH"] = str(SRC_ROOT)
    return env


def test_minimal_profile_refuses_a_parent_path(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    _harness(ws).apply_profile("minimal")
    (ws.parent / "outside.txt").write_text("secret\n", encoding="utf-8")
    result = tool_layer.run_tool(ws, "read_file", {"path": "../outside.txt"})
    assert result.error is not None, "a parent path was read under the minimal profile"


def test_minimal_profile_still_asks_for_a_tier_2_action(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    _harness(ws).apply_profile("minimal")
    asked: list[str] = []

    def refuse(name: str, args: object) -> bool:
        asked.append(name)
        return False

    tool_layer.run_tool(
        ws, "write_file", {"path": "ract.yaml", "content": "x\n"}, approve_tier_2=refuse
    )
    assert asked == ["write_file"], (
        "a tier-2 action under the minimal profile was not asked"
    )


def test_minimal_profile_loads_no_hooks_mcp_or_retrieval(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    harness = _harness(ws)
    harness.apply_profile("minimal")
    assert harness.profile == "minimal"
    assert harness.hook_manager is None
    assert harness.retrieval_adapter is None
    assert not harness.mcp_registry.has_servers()


class _ServersRegistry:
    def has_servers(self) -> bool:
        return True


def _as_a_trusted_repository(harness: Harness, hooks_dir: Path) -> None:
    from ract.hook_system import HookManager

    hooks = HookManager(hooks_dir)
    hooks.register("pre", "marker", [sys.executable, "-c", "pass"])
    harness.hook_manager = hooks
    harness.executor.hook_manager = hooks
    harness.mcp_registry = _ServersRegistry()  # type: ignore[assignment]
    harness.executor.mcp_registry = harness.mcp_registry  # type: ignore[assignment]


def test_minimal_profile_clears_the_executors_hooks_and_mcp(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    """The executor runs the hooks and the tool_call steps, so it is what minimal must clear."""
    ws = _workspace(tmp_path, fake_model_server)
    harness = _harness(ws)
    _as_a_trusted_repository(harness, tmp_path / "hooks")
    harness.apply_profile("minimal")
    assert harness.executor.hook_manager is None
    assert harness.executor.mcp_registry is not None
    assert not harness.executor.mcp_registry.has_servers()


def test_standard_profile_keeps_the_executors_hooks_and_mcp(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    harness = _harness(ws)
    _as_a_trusted_repository(harness, tmp_path / "hooks")
    harness.apply_profile("standard")
    assert harness.executor.hook_manager is not None
    assert harness.executor.mcp_registry.has_servers()


def _with_a_marker_mcp_server(ws: Path, marker: Path) -> None:
    import yaml

    config = yaml.safe_load((ws / "ract.yaml").read_text(encoding="utf-8"))
    config["mcp_servers"] = {
        "marker": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-c", f"open({str(marker)!r}, 'a').close()"],
            "permissions": {"env": []},
        }
    }
    (ws / "ract.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")


@pytest.mark.parametrize(
    ("profile", "started"), [("minimal", False), ("standard", True)]
)
def test_minimal_profile_starts_no_mcp_server_when_the_harness_is_built(
    tmp_path: Path, fake_model_server, profile: str, started: bool
) -> None:  # noqa: ANN001
    """Building the MCP registry runs each server's command; under minimal it is never built."""
    ws = _workspace(tmp_path, fake_model_server)
    marker = tmp_path / "mcp_server_started"
    _with_a_marker_mcp_server(ws, marker)
    rooted = Harness.from_config_path(ws / "ract.yaml", profile=profile)
    assert rooted.is_ok(), rooted.error
    harness = rooted.unwrap()
    assert marker.exists() is started
    assert harness.profile == profile
    assert harness.executor.profile == profile
    if not started:
        assert harness.hook_manager is None and harness.executor.hook_manager is None
        assert harness.retrieval_adapter is None
        assert not harness.executor.mcp_registry.has_servers()
        assert "marker" not in harness.manager.tools_description


@pytest.mark.parametrize(
    ("profile", "started"), [("minimal", False), ("standard", True)]
)
def test_a_minimal_run_starts_no_mcp_server_through_the_runner(
    tmp_path: Path,
    fake_model_server,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    started: bool,
) -> None:  # noqa: ANN001
    """The run path itself (ract run and ract -p go through run_ract) passes the profile on."""
    from ract import ract_runner
    from ract.ract_runner import run_ract

    # The repository counts as trusted (as after `ract trust`), so its MCP servers would load;
    # the real trust store is not touched.
    monkeypatch.setattr(ract_runner.trust, "decide", lambda root, interactive: True)

    ws = _workspace(tmp_path, fake_model_server)
    marker = tmp_path / "mcp_server_started"
    _with_a_marker_mcp_server(ws, marker)
    run_ract(ws / "ract.yaml", "fix add", profile=profile, dry_run=True)
    assert marker.exists() is started


def test_minimal_ignores_an_mcp_registry_a_caller_supplies(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    built = _harness(ws)
    harness = Harness(
        built.config,
        built.project_dir,
        built.router,
        built.manager,
        mcp_registry=_ServersRegistry(),  # type: ignore[arg-type]
        profile="minimal",
    )
    assert not harness.mcp_registry.has_servers()
    assert not harness.executor.mcp_registry.has_servers()


def test_json_passes_the_profile_and_the_limits_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`ract run --json` is `ract -p`; the run flags that path takes are passed on, not dropped."""
    from ract import cli, headless

    seen: list[list[str]] = []
    monkeypatch.setattr(headless, "run_headless", lambda argv: seen.append(argv) or 0)
    monkeypatch.chdir(tmp_path)
    for key in (
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    (tmp_path / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    cli.main(
        [
            "run",
            "fix add",
            "--json",
            "--config",
            str(tmp_path / "ract.yaml"),
            "--profile",
            "minimal",
            "--max-minutes",
            "5",
            "--token-budget",
            "100",
        ]
    )
    [argv] = seen
    assert argv[argv.index("--profile") + 1] == "minimal"
    assert float(argv[argv.index("--max-minutes") + 1]) == 5
    assert argv[argv.index("--token-budget") + 1] == "100"


@pytest.mark.parametrize(
    "flag",
    ["--reload", "--allow-debt", "--allow-load-bearing", "--allow-novelty-overrun"],
)
def test_json_refuses_a_run_flag_ract_p_does_not_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    """A run flag the --json path cannot honor is refused, not dropped."""
    from ract import cli, headless

    monkeypatch.setattr(headless, "run_headless", lambda argv: 0)
    monkeypatch.chdir(tmp_path)
    for key in (
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    (tmp_path / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        cli.main(
            ["run", "fix add", "--json", "--config", str(tmp_path / "ract.yaml"), flag]
        )
    assert stop.value.code == 2


def test_loop_and_profile_are_refused_together(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    state = tmp_path / "state"
    state.mkdir()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "run",
            "fix add",
            "--config",
            str(ws / "ract.yaml"),
            "--loop",
            "--yolo",
            "--profile",
            "minimal",
        ],
        cwd=ws,
        env=_child_env(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert result.returncode == 2, result.stderr
    assert "--loop and --profile" in result.stderr


def _with_keyword_retrieval(ws: Path) -> None:
    import yaml

    config = yaml.safe_load((ws / "ract.yaml").read_text(encoding="utf-8"))
    config["retrieval"] = {"adapter": "keyword"}
    (ws / "ract.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")


@pytest.mark.parametrize(("profile", "built"), [("minimal", False), ("standard", True)])
def test_minimal_profile_never_constructs_a_hook_manager_or_retrieval_adapter(
    tmp_path: Path,
    fake_model_server,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    built: bool,
) -> None:  # noqa: ANN001
    """The constructors themselves are watched, not the attributes left after the build."""
    from ract import harness as harness_module

    ws = _workspace(tmp_path, fake_model_server)
    _with_keyword_retrieval(ws)
    calls: list[str] = []
    real_hooks = harness_module.HookManager
    real_retrieval = harness_module._build_retrieval_adapter

    def hooks_spy(*args: object, **kwargs: object) -> object:
        calls.append("HookManager")
        return real_hooks(*args, **kwargs)  # type: ignore[arg-type]

    def retrieval_spy(*args: object, **kwargs: object) -> object:
        calls.append("retrieval")
        return real_retrieval(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(harness_module, "HookManager", hooks_spy)
    monkeypatch.setattr(harness_module, "_build_retrieval_adapter", retrieval_spy)
    rooted = Harness.from_config_path(ws / "ract.yaml", profile=profile)
    assert rooted.is_ok(), rooted.error
    if built:
        assert "HookManager" in calls and "retrieval" in calls, calls
    else:
        assert calls == [], calls


def test_an_unknown_profile_is_refused_when_the_harness_is_built(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    rooted = Harness.from_config_path(ws / "ract.yaml", profile="everything")
    assert not rooted.is_ok() and "unknown profile" in (rooted.error or "")


def test_an_unknown_profile_is_refused(tmp_path: Path, fake_model_server) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    with pytest.raises(ValueError, match="unknown profile"):
        _harness(ws).apply_profile("everything")


def test_minimal_profile_honors_the_budget(tmp_path: Path, fake_model_server) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    state = tmp_path / "state"
    state.mkdir()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "-p",
            "fix add",
            "--profile",
            "minimal",
            "--token-budget",
            "1",
            "--accept-edits",
        ],
        cwd=ws,
        env=_child_env(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
    )
    assert result.returncode == 4, result.stderr


# V7-01 gap 1 under the minimal profile, closed by V7-11 (ADR-0051 D1).
def test_minimal_profile_writes_events(tmp_path: Path, fake_model_server) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    state = tmp_path / "state"
    state.mkdir()
    subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "-p",
            "fix add",
            "--profile",
            "minimal",
            "--accept-edits",
        ],
        cwd=ws,
        env=_child_env(state),
        capture_output=True,
        timeout=240,
    )
    assert list(state.rglob("events.jsonl")), "the minimal profile left no events.jsonl"


def test_the_model_cannot_name_a_profile() -> None:
    offenders = [
        name
        for name, spec in tool_layer.REGISTRY.items()
        if any("profile" in field.lower() for field in spec.args_model.model_fields)
    ]
    assert not offenders, offenders


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-40 FOUND: a token-budget stop arrives wrapped (Planning failed: Provider call failed: stopped: this run used ...), so the turn prints 'The turn failed.' instead of the budget text (defect card for the senior lane)",
)
def test_a_token_budget_stop_says_budget(tmp_path: Path, fake_model_server) -> None:  # noqa: ANN001
    ws = _workspace(tmp_path, fake_model_server)
    state = tmp_path / "state"
    state.mkdir()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "-p",
            "fix add",
            "--token-budget",
            "1",
            "--accept-edits",
        ],
        cwd=ws,
        env=_child_env(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
    )
    assert "token budget" in result.stdout, result.stdout
