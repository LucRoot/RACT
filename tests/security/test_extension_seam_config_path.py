"""Trust follows the config a run actually loads, and every loader is bounded.

`ract mcp list` and `ract mcp invoke` start nothing in a repository that is
not trusted. Trust items, the digest and the config read follow the config
path a run is given (`--config ci.yaml`), not only the root's ract.yaml. A
config that trust refuses is refused on every path, `--trust-project`
included, and the harness reads its config through the same bounded,
alias-refusing parse. A hook or allowlist RACT cannot read is refused.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from ract import trust
from ract.extension_manifest import parse_permissions


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "state"
    home.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(home))
    trust._DECIDED.clear()


def _server_yaml(marker: Path, *, env: str = "[]") -> str:
    code = f"open({str(marker)!r}, 'a').write('ran')"
    return (
        "project:\n  name: t\n"
        "mcp_servers:\n"
        "  probe:\n"
        f"    command: {json.dumps(sys.executable)}\n"
        f"    args: [-c, {json.dumps(code)}]\n"
        "    permissions:\n"
        f"      env: {env}\n"
    )


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    return root


ALIAS_BOMB = (
    'a: &a ["x","x","x","x","x","x","x","x","x"]\n'
    "b: &b [*a,*a,*a,*a,*a,*a,*a,*a,*a]\n"
    "c: &c [*b,*b,*b,*b,*b,*b,*b,*b,*b]\n"
    "d: &d [*c,*c,*c,*c,*c,*c,*c,*c,*c]\n"
    "e: &e [*d,*d,*d,*d,*d,*d,*d,*d,*d]\n"
    "f: &f [*e,*e,*e,*e,*e,*e,*e,*e,*e]\n"
)


# ------------------------------------------------- ract mcp is trust-gated


@pytest.mark.parametrize("action", [["list"], ["invoke", "--tool", "probe/x"]])
def test_ract_mcp_starts_nothing_in_an_untrusted_repository(
    tmp_path: Path, state: None, capsys, action: list[str]
) -> None:
    from ract.cli import _mcp_command

    root = _root(tmp_path)
    marker = tmp_path / "started"
    config = root / "ract.yaml"
    config.write_text(_server_yaml(marker, env="[OPENAI_API_KEY]"), encoding="utf-8")
    code = _mcp_command([*action, "--config", str(config)])
    assert code != 0
    assert not marker.exists()
    assert "not trusted" in capsys.readouterr().err


def test_ract_mcp_starts_a_trusted_repositorys_server(
    tmp_path: Path, state: None
) -> None:
    from ract.cli import _mcp_command

    root = _root(tmp_path)
    marker = tmp_path / "started"
    config = root / "ract.yaml"
    config.write_text(_server_yaml(marker), encoding="utf-8")
    trust.trust(root, config_path=config)
    _mcp_command(["list", "--config", str(config)])
    assert marker.exists()


def test_ract_mcp_refuses_an_oversized_config_in_words(
    tmp_path: Path, state: None, capsys
) -> None:
    from ract.cli import _mcp_command

    root = _root(tmp_path)
    config = root / "ract.yaml"
    config.write_text("x: 1\n" * 40000, encoding="utf-8")
    assert _mcp_command(["list", "--config", str(config)]) != 0
    assert "larger than" in capsys.readouterr().err


# ----------------------------------------------- trust follows --config


def test_trust_items_follow_the_config_path(tmp_path: Path, state: None) -> None:
    root = _root(tmp_path)
    ci = root / "ci.yaml"
    ci.write_text(_server_yaml(tmp_path / "m"), encoding="utf-8")
    assert trust.trust_items(root) == []
    names = [i.name for i in trust.trust_items(root, config_path=ci)]
    assert names == ["probe"]
    assert trust.decide(root, config_path=ci, interactive=False) is False
    assert trust.load_repository_config(root, config_path=ci)[0]["mcp_servers"]


def test_trusting_one_config_does_not_trust_another(
    tmp_path: Path, state: None
) -> None:
    root = _root(tmp_path)
    (root / "ract.yaml").write_text(_server_yaml(tmp_path / "m"), encoding="utf-8")
    ci = root / "ci.yaml"
    ci.write_text(_server_yaml(tmp_path / "m"), encoding="utf-8")
    trust.trust(root)
    assert trust.is_trusted(root)
    assert not trust.is_trusted(root, config_path=ci)


def test_the_run_path_decides_on_the_config_it_was_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import ract_runner

    root = _root(tmp_path)
    ci = root / "ci.yaml"
    ci.write_text("project:\n  name: t\n", encoding="utf-8")
    seen: list[dict[str, Any]] = []

    def decide(root_arg: Any, **kwargs: Any) -> bool:
        seen.append(kwargs)
        return False

    monkeypatch.setattr(ract_runner.trust, "decide", decide)
    monkeypatch.setattr(ract_runner, "_run_ract", lambda *a, **kw: "ran")
    assert ract_runner._trusted_run(ci, "do it") == "ran"
    assert seen and Path(seen[0]["config_path"]) == ci


def test_headless_decides_on_the_config_it_was_given(
    tmp_path: Path, state: None
) -> None:
    from ract import headless

    root = _root(tmp_path)
    ci = root / "ci.yaml"
    ci.write_text(_server_yaml(tmp_path / "m"), encoding="utf-8")
    trusted, _why = headless.repository_trusted(ci, bare=False, trust_project=False)
    assert trusted is False


def test_trust_project_does_not_override_a_refused_config(
    tmp_path: Path, state: None
) -> None:
    from ract import headless

    root = _root(tmp_path)
    config = root / "ract.yaml"
    config.write_text(
        ALIAS_BOMB + "mcp_servers:\n  s:\n    command: x\n", encoding="utf-8"
    )
    trusted, why = headless.repository_trusted(config, bare=False, trust_project=True)
    assert trusted is False
    assert "alias" in why


def test_the_harness_reads_its_config_bounded(tmp_path: Path) -> None:
    from ract.harness import _load_config

    root = _root(tmp_path)
    config = root / "ract.yaml"
    config.write_text(ALIAS_BOMB, encoding="utf-8")
    assert not _load_config(config).is_ok()
    config.write_text("x: 1\n" * 40000, encoding="utf-8")
    assert not _load_config(config).is_ok()
    config.write_text("project:\n  name: t\n  bad: [\n", encoding="utf-8")
    loaded = _load_config(config)
    assert not loaded.is_ok() and "line" in (loaded.error or "")
    config.write_text("project:\n  name: t\n", encoding="utf-8")
    assert _load_config(config).unwrap()["project"]["name"] == "t"


# ------------------------------------------- unreadable items are refused


def _hook(root: Path, body: Any) -> None:
    hooks = root / ".ract" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "pre_h.json").write_text(json.dumps(body), encoding="utf-8")


@pytest.mark.parametrize(
    "body",
    [
        [1],
        {"phase": "pre", "name": "h", "command": ["x"], "permissions": 5},
        {
            "phase": "pre",
            "name": "h",
            "command": ["x"],
            "permissions": {"env": ["LD_PRELOAD"]},
        },
    ],
)
def test_an_unreadable_hook_is_a_refused_item(
    tmp_path: Path, state: None, body: Any
) -> None:
    root = _root(tmp_path)
    _hook(root, body)
    item = next(i for i in trust.trust_items(root) if i.kind == "hook")
    assert item.refused
    with pytest.raises(trust.TrustRefused):
        trust.trust(root)


def test_an_unreadable_allowlist_is_a_refused_item(tmp_path: Path, state: None) -> None:
    root = _root(tmp_path)
    (root / ".ract").mkdir()
    (root / ".ract" / "sandbox_env.allowlist").write_bytes(b"\x00" * 10)
    item = next(i for i in trust.trust_items(root) if i.kind == "env")
    assert item.refused


# ------------------------------------------------- env values and names


def test_the_trust_line_shows_server_env_values(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "ract.yaml").write_text(
        _server_yaml(tmp_path / "m") + "    env:\n      HELPER_MODE: fast\n",
        encoding="utf-8",
    )
    line = next(i.line() for i in trust.trust_items(root) if i.name == "probe")
    assert "HELPER_MODE=fast" in line


@pytest.mark.parametrize(
    "name",
    [
        "PYTHONPYCACHEPREFIX",
        "GCONV_PATH",
        "XDG_CONFIG_HOME",
        "GIT_TEMPLATE_DIR",
        "GIT_PAGER",
        "GIT_EDITOR",
        "NPM_CONFIG_NODE_OPTIONS",
        "ELECTRON_RUN_AS_NODE",
        "path",
        "Path",
        "PATH",
        "systemroot",
    ],
)
def test_more_names_are_refused(name: str) -> None:
    permissions, refusal = parse_permissions({"env": [name]}, kind="hook")
    assert permissions is None and refusal


# ------------------------------------------------------- server shapes


def test_an_sse_query_string_is_not_shown(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "ract.yaml").write_text(
        "mcp_servers:\n  web:\n    transport: sse\n"
        "    url: https://mcp.test/sse?key=secret-value\n"
        "    permissions:\n      network: [mcp.test]\n",
        encoding="utf-8",
    )
    from ract.extension_manifest import extension_states

    line = next(i.line() for i in trust.trust_items(root) if i.name == "web")
    assert "secret-value" not in line and "mcp.test/sse" in line
    state = next(s for s in extension_states(root) if s["name"] == "web")
    assert "secret-value" not in state["command"]


@pytest.mark.parametrize(
    "extra", ["    url: https://x.test\n", "    headers:\n      A: b\n"]
)
def test_a_stdio_server_with_url_or_headers_is_refused(
    tmp_path: Path, extra: str
) -> None:
    root = _root(tmp_path)
    (root / "ract.yaml").write_text(
        _server_yaml(tmp_path / "m") + extra, encoding="utf-8"
    )
    item = next(i for i in trust.trust_items(root) if i.name == "probe")
    assert item.refused
