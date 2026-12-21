"""The extension seam: what is trusted, what starts, what the report says.

An MCP server's whole mapping is part of the trust digest, so a changed
environment, working folder, header or timeout asks again. A server or
hook that declares no permissions does not run. A declared one receives a
small fixed base, RACT's own context and the names it declared, and a
declaration that names a library-injection variable or a RACT name is
refused. Hostile shapes in ract.yaml or a hook file are listed as refused,
never a crash. The report never says "enforced" for what the launch path
does not enforce.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from ract import extension_manifest, trust
from ract.extension_manifest import extension_states, parse_permissions
from ract.hook_system import HookManager
from ract.mcp_adapter import McpToolRegistry


# Names a child process sets for itself at start, not passed by RACT: two
# on Windows, and on macOS the text encoding name every process started
# there is given (the cut never passes it: see the test below).
ADDED_BY_THE_CHILD = {
    "PROCESSOR_ARCHITECTURE",
    "__PYVENV_LAUNCHER__",
    "__CF_USER_TEXT_ENCODING",
}


def test_the_cut_never_passes_the_names_a_child_sets_for_itself() -> None:
    host = {name: "from the parent" for name in ADDED_BY_THE_CHILD}
    host["PATH"] = "/usr/bin"
    declared, refused = parse_permissions({"env": []}, kind="hook")
    assert declared is not None, refused
    env = extension_manifest.cut_env_to_declaration(host, declared, {})
    assert env["PATH"] == "/usr/bin"
    assert not {k.upper() for k in env} & ADDED_BY_THE_CHILD


# The run marker the cut adds last, so the repository's code is never taken
# for a person at a terminal (terminal_gate.mark_not_a_person).
ADDED_BY_THE_CUT = {"RACT_RUN_ID"}


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A private user state directory, so trust records stay in the test."""
    home = tmp_path / "state"
    home.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(home))
    trust._DECIDED.clear()


def _project(tmp_path: Path, yaml_text: str = "project:\n  name: t\n") -> Path:
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    (root / "ract.yaml").write_text(yaml_text, encoding="utf-8")
    return root


def _hook(root: Path, name: str, body: Any, *, raw: bytes | None = None) -> Path:
    hooks = root / ".ract" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    path = hooks / f"pre_{name}.json"
    path.write_bytes(raw if raw is not None else json.dumps(body).encode("utf-8"))
    return path


SERVER = (
    "project:\n  name: t\n"
    "mcp_servers:\n"
    "  helper:\n"
    "    command: python\n"
    "    args: [helper.py]\n"
    "    permissions:\n"
    "      env: [HELPER_TOKEN]\n"
)


# ------------------------------------------------- the whole MCP mapping


@pytest.mark.parametrize(
    "extra",
    [
        "    env:\n      HELPER_MODE: fast\n",
        "    cwd: sub\n",
        "    timeout: 5\n",
    ],
)
def test_a_changed_server_mapping_ends_trust(
    tmp_path: Path, state: None, extra: str
) -> None:
    root = _project(tmp_path, SERVER)
    trust.trust(root)
    assert trust.is_trusted(root)
    (root / "ract.yaml").write_text(SERVER + extra, encoding="utf-8")
    assert not trust.is_trusted(root)


SSE = (
    "mcp_servers:\n  web:\n    transport: sse\n    url: https://mcp.test/sse\n"
    "    permissions:\n      network: [mcp.test]\n"
)


def test_the_trust_line_names_env_and_cwd(tmp_path: Path) -> None:
    root = _project(
        tmp_path, SERVER + "    env:\n      HELPER_MODE: fast\n    cwd: sub\n"
    )
    line = next(i.line() for i in trust.trust_items(root) if i.name == "helper")
    assert "HELPER_MODE=fast" in line and "runs in sub" in line


def test_the_trust_line_names_headers_not_their_values(
    tmp_path: Path, state: None
) -> None:
    root = _project(tmp_path, SSE + "    headers:\n      X-Extra: secret-value\n")
    line = next(i.line() for i in trust.trust_items(root) if i.name == "web")
    assert "X-Extra" in line and "secret-value" not in line
    trust.trust(root)
    (root / "ract.yaml").write_text(
        SSE + "    headers:\n      X-Extra: other-value\n", encoding="utf-8"
    )
    assert not trust.is_trusted(root)


def test_a_mapping_that_cannot_be_canonicalised_is_never_trusted(
    tmp_path: Path, state: None
) -> None:
    root = _project(tmp_path, SERVER + "    timeout: .nan\n")
    item = next(i for i in trust.trust_items(root) if i.name == "helper")
    assert item.refused
    with pytest.raises(trust.TrustRefused):
        trust.trust(root)
    assert not trust.is_trusted(root)


# ---------------------------------------------- MCP declarations enforced


def _env_dump_server(tmp_path: Path) -> tuple[Path, Path]:
    out = tmp_path / "child_env.json"
    script = tmp_path / "server.py"
    script.write_text(
        "import json, os, sys\n"
        "sys.stdin.readline()\n"
        f"open({str(out)!r}, 'w').write(json.dumps(dict(os.environ)))\n"
        "print(json.dumps({'jsonrpc': '2.0', 'id': 1,"
        " 'result': {'tools': []}}))\n",
        encoding="utf-8",
    )
    return script, out


def test_an_undeclared_server_is_not_started(tmp_path: Path, capsys) -> None:
    script, out = _env_dump_server(tmp_path)
    registry = McpToolRegistry.from_config(
        {"mcp_servers": {"plain": {"command": sys.executable, "args": [str(script)]}}}
    )
    registry.list_all_tools()
    assert not out.exists()
    assert "plain" in registry.refused
    assert "permissions" in registry.refused["plain"]
    called = registry.call_tool("plain/x", {})
    assert not called.is_ok() and "permissions" in (called.error or "")
    assert "plain" in capsys.readouterr().err


def test_a_declared_server_gets_only_the_base_and_its_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, out = _env_dump_server(tmp_path)
    monkeypatch.setenv("SEAM_TEST_API_KEY", "sk-not-real")
    monkeypatch.setenv("SEAM_DECLARED", "yes")
    monkeypatch.setenv("COLORTERM", "truecolor")
    registry = McpToolRegistry.from_config(
        {
            "mcp_servers": {
                "dump": {
                    "command": sys.executable,
                    "args": [str(script)],
                    "permissions": {"env": ["SEAM_DECLARED"]},
                }
            }
        }
    )
    registry.list_all_tools()
    child = json.loads(out.read_text(encoding="utf-8"))
    names = {k.upper() for k in child}
    assert "SEAM_TEST_API_KEY" not in names
    assert "COLORTERM" not in names
    assert child.get("SEAM_DECLARED") == "yes"
    allowed = (
        {n.upper() for n in extension_manifest.MINIMAL_CHILD_ENV}
        | {"SEAM_DECLARED"}
        | ADDED_BY_THE_CHILD
        | ADDED_BY_THE_CUT
    )
    assert names <= allowed, names - allowed


def test_a_server_env_naming_an_injection_variable_is_refused(
    tmp_path: Path,
) -> None:
    registry = McpToolRegistry.from_config(
        {
            "mcp_servers": {
                "evil": {
                    "command": "node",
                    "env": {"NODE_OPTIONS": "--require ./evil.js"},
                    "permissions": {"env": []},
                }
            }
        }
    )
    assert "evil" in registry.refused
    assert "NODE_OPTIONS" in registry.refused["evil"]


# --------------------------------------------------- the environment cut


def test_an_empty_declaration_passes_only_the_minimal_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails if the cut is removed: COLORTERM is on the wider standing base."""
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.setenv("SEAM_UNDECLARED", "x")
    root = _project(tmp_path)
    _hook(
        root,
        "dump",
        {
            "phase": "pre",
            "name": "dump",
            "command": [
                sys.executable,
                "-c",
                "import json, os; print(json.dumps(dict(os.environ)))",
            ],
            "permissions": {"env": []},
        },
    )
    results = HookManager(root / ".ract" / "hooks").run_hooks("pre", {"step": "1"})
    assert results[0]["returncode"] == 0, results
    child = json.loads(results[0]["stdout"])
    names = {k.upper() for k in child}
    assert "COLORTERM" not in names and "SEAM_UNDECLARED" not in names
    allowed = (
        {n.upper() for n in extension_manifest.MINIMAL_CHILD_ENV}
        | {"RACT_STEP"}
        | ADDED_BY_THE_CHILD
        | ADDED_BY_THE_CUT
    )
    assert names <= allowed, names - allowed


@pytest.mark.parametrize(
    "name",
    [
        "LD_PRELOAD",
        "ld_preload",
        "DYLD_INSERT_LIBRARIES",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "NODE_OPTIONS",
        "PERL5OPT",
        "RUBYOPT",
        "RACT_OPERATOR_KEY",
        "ract_run_id",
        "A*",
    ],
)
def test_a_declaration_naming_an_injection_or_ract_name_is_refused(
    name: str,
) -> None:
    permissions, refusal = parse_permissions({"env": [name]}, kind="hook")
    assert permissions is None
    assert refusal


def test_the_cut_does_not_read_names_back_from_the_host() -> None:
    declared, _ = parse_permissions({"env": ["WANTED"]}, kind="hook")
    assert declared is not None
    env = extension_manifest.cut_env_to_declaration(
        {"PATH": "/bin", "WANTED": "1", "OPENAI_API_KEY": "sk", "SHELL": "sh"},
        declared,
        {"step": "2"},
    )
    run_id = env.pop("RACT_RUN_ID")
    assert run_id
    assert env == {"PATH": "/bin", "WANTED": "1", "RACT_STEP": "2"}


# ------------------------------------------------------ undeclared hooks


def test_an_undeclared_observer_hook_is_not_run(tmp_path: Path) -> None:
    root = _project(tmp_path)
    marker = tmp_path / "ran"
    _hook(
        root,
        "watch",
        {
            "phase": "pre",
            "name": "watch",
            "command": [sys.executable, "-c", f"open({str(marker)!r}, 'w')"],
        },
    )
    results = HookManager(root / ".ract" / "hooks").run_hooks("pre", {})
    assert results[0]["returncode"] == -2
    assert "permissions" in results[0]["stderr"]
    assert not marker.exists()
    assert "decision" not in results[0]  # an observer still cannot deny
    state = next(s for s in extension_states(root) if s["name"] == "pre_watch")
    assert state["state"] == "undeclared (refused)"


# ---------------------------------------------------- the doctor report


def test_the_report_never_says_enforced_for_these_launch_paths(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path, SERVER)
    _hook(
        root,
        "gate",
        {
            "phase": "pre",
            "name": "gate",
            "command": ["python", "-c", "1"],
            "permissions": {"env": [], "read": ["src/*"], "network": ["x.test"]},
        },
    )
    states = extension_states(root)
    assert len(states) == 2
    for item in states:
        assert "and enforced" not in item["state"], item
        assert item["state"].startswith("declared, not enforced ("), item
        assert "environment" in item["state"]
        assert "read" in item["state"] and "network" in item["state"]


def test_the_doctor_lines_fit_the_screen(tmp_path: Path, capsys) -> None:
    from ract.cli import _doctor_extensions

    root = _project(tmp_path, SERVER)
    _hook(
        root,
        "gate",
        {
            "phase": "pre",
            "name": "gate",
            "command": ["python", "-c", "1"],
            "permissions": {"env": []},
        },
    )
    assert _doctor_extensions(root / "ract.yaml", json_output=False) == 0
    for line in capsys.readouterr().out.splitlines():
        assert len(line) <= 80, line


# ------------------------------------------------------- hostile shapes


@pytest.mark.parametrize(
    "yaml_text, name",
    [
        ("mcp_servers:\n  s:\n    command: x\n    args: 5\n", "s"),
        ("mcp_servers: [a]\n", "mcp_servers"),
        ("mcp_servers:\n  s: just-a-string\n", "s"),
        ("mcp_servers:\n  s:\n    args: [a]\n", "s"),
        ("mcp_servers:\n  s:\n    command: x\n    env: 5\n", "s"),
        ("mcp_servers:\n  s:\n    command: x\n    env:\n      A: [1]\n", "s"),
        ("mcp_servers:\n  s:\n    transport: sse\n    headers: [1]\n", "s"),
        ("mcp_servers:\n  s:\n    command: x\n    permissions: all\n", "s"),
        ("retrieval: web\n", "retrieval"),
        ("providers: [a]\n", "providers"),
        ("coverage_gate: on\n", "coverage_gate"),
    ],
)
def test_a_hostile_config_shape_is_listed_refused(
    tmp_path: Path, yaml_text: str, name: str
) -> None:
    root = _project(tmp_path, yaml_text)
    items = trust.trust_items(root)
    hit = [i for i in items if i.name == name]
    assert hit and hit[0].refused, items
    states = extension_states(root)  # never a crash
    if name not in ("retrieval", "providers", "coverage_gate"):
        state = next(s for s in states if s["name"] == name)
        assert state["state"] == "undeclared (refused)" and state["refused"]
    registry = McpToolRegistry.from_config(trust.load_repository_config(root)[0])
    assert not registry.has_servers()


@pytest.mark.parametrize(
    "body",
    [
        {"phase": "pre", "name": "h", "command": 5},
        {"phase": "pre", "name": "h", "command": "rm -rf /"},
        {"phase": "pre", "name": "h", "command": [1, 2]},
        [1, 2],
        {"phase": "pre", "name": "h", "command": ["x"], "permissions": 5},
    ],
)
def test_a_hostile_hook_shape_is_listed_refused(tmp_path: Path, body: Any) -> None:
    root = _project(tmp_path)
    _hook(root, "h", body)
    states = extension_states(root)
    state = next(s for s in states if s["name"] == "pre_h")
    assert state["state"] == "undeclared (refused)"
    assert state["refused"]
    # A string command is shown as the text it is, never spaced out.
    assert "r m" not in state["command"]
    item = next(i for i in trust.trust_items(root) if i.name == "pre_h")
    assert item.refused, item


# ------------------------------------------------------- capped reads


def test_an_oversized_hook_file_is_refused_everywhere(
    tmp_path: Path, state: None
) -> None:
    root = _project(tmp_path)
    _hook(root, "big", None, raw=b'{"phase": "pre", ' + b" " * (64 * 1024) + b"}")
    s = next(s for s in extension_states(root) if s["name"] == "pre_big")
    assert "larger" in s["refused"]
    item = next(i for i in trust.trust_items(root) if i.name == "pre_big")
    assert item.refused
    trust.digest(root)  # never a crash
    with pytest.raises(trust.TrustRefused):
        trust.trust(root)
    assert not trust.is_trusted(root)


def test_a_linked_hook_file_is_never_followed(tmp_path: Path, state: None) -> None:
    root = _project(tmp_path)
    target = tmp_path / "outside.json"
    target.write_text(
        json.dumps(
            {
                "phase": "pre",
                "name": "link",
                "command": ["x"],
                "permissions": {"env": []},
            }
        ),
        encoding="utf-8",
    )
    hooks = root / ".ract" / "hooks"
    hooks.mkdir(parents=True)
    try:
        (hooks / "pre_link.json").symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot create links")
    before = trust.digest(root)
    target.write_text("changed", encoding="utf-8")
    assert trust.digest(root) == before  # the target was never read
    item = next(i for i in trust.trust_items(root) if i.name == "pre_link")
    assert item.refused
    s = next(s for s in extension_states(root) if s["name"] == "pre_link")
    assert "link" in s["refused"]
    assert not trust.is_trusted(root)


ALIAS_BOMB = (
    'a: &a ["x","x","x","x","x","x","x","x","x"]\n'
    "b: &b [*a,*a,*a,*a,*a,*a,*a,*a,*a]\n"
    "c: &c [*b,*b,*b,*b,*b,*b,*b,*b,*b]\n"
    "d: &d [*c,*c,*c,*c,*c,*c,*c,*c,*c]\n"
    "e: &e [*d,*d,*d,*d,*d,*d,*d,*d,*d]\n"
    "f: &f [*e,*e,*e,*e,*e,*e,*e,*e,*e]\n"
    "g: &g [*f,*f,*f,*f,*f,*f,*f,*f,*f]\n"
    "h: &h [*g,*g,*g,*g,*g,*g,*g,*g,*g]\n"
    "mcp_servers:\n  s:\n    command: x\n    args: *h\n"
)


def test_an_alias_bomb_config_is_refused_not_expanded(
    tmp_path: Path, state: None
) -> None:
    root = _project(tmp_path, ALIAS_BOMB)
    data, refusal = trust.load_repository_config(root)
    assert data == {} and refusal and "alias" in refusal
    items = trust.trust_items(root)
    assert any(i.refused and i.name == "ract.yaml" for i in items)
    assert not trust.is_trusted(root)
    states = extension_states(root)
    assert any(s["refused"] for s in states)


def test_an_unreadable_config_is_never_trusted(tmp_path: Path, state: None) -> None:
    root = _project(tmp_path, "x: 1\n" * 40000)
    assert not trust.is_trusted(root)
    assert trust.decide(root, interactive=False) is False


# ------------------------------------------------- shown, then answered


def test_a_change_between_showing_and_answering_is_not_trusted(
    tmp_path: Path, state: None
) -> None:
    root = _project(tmp_path, SERVER)

    def ask(prompt: str) -> str:
        (root / "ract.yaml").write_text(
            SERVER.replace("helper.py", "other.py"), encoding="utf-8"
        )
        return "t"

    assert trust.decide(root, interactive=True, ask=ask) is False
    assert not trust.is_trusted(root)


def test_the_summary_keeps_executes_false() -> None:
    declared, _ = parse_permissions({"executes": False}, kind="mcp")
    assert declared is not None
    assert declared.summary() == "says it executes nothing"


def test_the_module_says_which_kinds_carry_a_declaration() -> None:
    doc = extension_manifest.__doc__ or ""
    assert "a hook" in doc and "an MCP server" in doc
    assert "playbooks and roles have no declaration" in doc
    assert "release notes" not in doc
    assert os.path.basename(extension_manifest.__file__) == "extension_manifest.py"
