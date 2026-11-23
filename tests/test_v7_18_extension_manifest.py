"""The extension manifest: repository extensions declare what they need (V7-18).

Two kinds of repository extension carry a declaration today: a hook and an
MCP server. Verifier adapters, playbooks and roles have none yet. The
``permissions`` object names files read, files written, network hosts,
environment names passed, and whether it executes anything. The trust
prompt shows the declaration next to the command text and the declaration
is part of the trust digest (for hooks the whole file is hashed, for MCP
servers the whole mapping). RACT enforces the environment: the extension
receives a minimal base, RACT's context and the declared names. Read,
write and network are not confined, so the report says ``declared, not
enforced`` and never ``enforced``.

An extension that declares nothing shows as ``undeclared (refused)`` and
is not run: a policy hook without a declaration denies (fail closed), and
an observer hook without one is not run either.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from ract.extension_manifest import parse_permissions
from ract.hook_system import HookManager


def _write_hook(
    root: Path,
    name: str,
    command: list[str],
    *,
    can_block: bool = False,
    permissions: dict | None = None,
    phase: str = "pre",
) -> None:
    hooks = root / ".ract" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    hook: dict = {"phase": phase, "name": name, "command": command}
    if can_block:
        hook["can_block"] = True
    if permissions is not None:
        hook["permissions"] = permissions
    (hooks / f"{phase}_{name}.json").write_text(
        json.dumps(hook), encoding="utf-8", newline="\n"
    )


def _repo(tmp_path: Path, hook: dict | None = None) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    if hook is not None:
        _write_hook(root, hook.pop("name"), hook.pop("command"), **hook)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return root


# ---------------------------------------------------------------- the schema


def test_a_declaration_with_an_unknown_key_is_refused() -> None:
    permissions, refusal = parse_permissions({"nope": []}, kind="hook")
    assert permissions is None and "nope" in (refusal or "")


def test_a_declaration_with_too_many_or_too_long_entries_is_refused() -> None:
    long_name = "x" * 300
    permissions, refusal = parse_permissions({"env": [long_name]}, kind="hook")
    assert permissions is None and "declared name that is too long" in (refusal or "")
    permissions, refusal = parse_permissions(
        {"env": [str(i) for i in range(17)]}, kind="hook"
    )
    assert permissions is None and "too many" in (refusal or "")


def test_a_declaration_that_is_not_an_object_is_refused() -> None:
    permissions, refusal = parse_permissions("all of it", kind="hook")
    assert permissions is None and refusal


# ------------------------------------------------------- undeclared at trust


def test_undeclared_permission_is_refused_at_trust(tmp_path: Path) -> None:
    """A policy hook that declares no permissions is refused, and refused denies."""
    root = _repo(
        tmp_path,
        {"name": "gate", "command": ["python", "-c", "print(1)"], "can_block": True},
    )
    manager = HookManager(base_dir=root / ".ract" / "hooks")
    results = manager.run_hooks("pre", {})
    assert results[0]["returncode"] == -2
    assert "permissions" in results[0]["stderr"]
    assert results[0]["decision"] == "deny"

    from ract import trust

    items = {i.name: i.detail for i in trust.trust_items(root)}
    assert "no permissions declared" in items["pre_gate"]


def test_an_observer_hook_that_declares_nothing_is_not_run(
    tmp_path: Path,
) -> None:
    """An observer without a declaration is refused too, and cannot deny."""
    root = _repo(tmp_path, {"name": "watch", "command": ["python", "-c", "print(1)"]})
    manager = HookManager(base_dir=root / ".ract" / "hooks")
    results = manager.run_hooks("pre", {})
    assert results[0]["returncode"] == -2
    assert "permissions" in results[0]["stderr"]
    assert "decision" not in results[0]


def test_a_changed_declaration_is_part_of_the_trust_digest(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "name": "gate",
            "command": ["python", "-c", "print(1)"],
            "can_block": True,
            "permissions": {"env": ["A"]},
        },
    )
    from ract import trust

    before = trust.digest(root)
    _write_hook(
        root,
        "gate",
        ["python", "-c", "print(1)"],
        can_block=True,
        permissions={"env": ["A", "B"]},
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    assert trust.digest(root) != before


# ------------------------------------------------------------ enforcement


def test_environment_is_cut_to_declared_names(tmp_path: Path, monkeypatch) -> None:
    """A declared hook receives the declared names and nothing else of the host."""
    root = _repo(
        tmp_path,
        {
            "name": "needs",
            "command": ["python", "-c", "print(1)"],
            "permissions": {"env": ["SEAM_TEST_DECLARED"]},
        },
    )
    monkeypatch.setenv("SEAM_TEST_DECLARED", "yes")
    monkeypatch.setenv("SEAM_TEST_SECRET_OTHER", "no")
    manager = HookManager(base_dir=root / ".ract" / "hooks")
    env_box: dict = {}

    import ract.hook_system as hook_system

    original = hook_system._run_bounded

    def spy(command, env, *a, **kw):
        env_box.update(env)
        return original(command, env, *a, **kw)

    monkeypatch.setattr(hook_system, "_run_bounded", spy)
    manager.run_hooks("pre", {})
    assert env_box["SEAM_TEST_DECLARED"] == "yes"
    assert "SEAM_TEST_SECRET_OTHER" not in env_box


def test_a_hook_with_no_declaration_gets_no_environment_at_all(
    tmp_path: Path, monkeypatch
) -> None:
    """It is not started, so it receives nothing."""
    root = _repo(tmp_path, {"name": "watch", "command": ["python", "-c", "print(1)"]})
    manager = HookManager(base_dir=root / ".ract" / "hooks")
    started: list = []
    import ract.hook_system as hook_system

    monkeypatch.setattr(hook_system, "_run_bounded", lambda *a, **kw: started.append(a))
    manager.run_hooks("pre", {})
    assert started == []


# ------------------------------------------------------------------ doctor


def test_doctor_never_reports_enforced_for_a_hook(tmp_path: Path) -> None:
    """A hook is not started in a sandbox: the state says what is enforced."""
    root = _repo(
        tmp_path,
        {
            "name": "gate",
            "command": ["python", "-c", "print(1)"],
            "permissions": {"env": ["A"]},
        },
    )
    from ract import extension_manifest

    states = extension_manifest.extension_states(root)
    gate = next(s for s in states if s["name"] == "pre_gate")
    assert gate["state"].startswith("declared, not enforced (")
    assert "environment" in gate["state"]
    assert "and enforced" not in gate["state"]


def test_doctor_reports_undeclared_for_a_hook_without_a_declaration(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"name": "watch", "command": ["python", "-c", "print(1)"]})
    from ract import extension_manifest

    states = extension_manifest.extension_states(root)
    watch = next(s for s in states if s["name"] == "pre_watch")
    assert watch["state"].startswith("undeclared")


# ------------------------------------------------------------------- mcp


def test_an_mcp_declaration_is_shown_in_the_trust_item(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "ract.yaml").write_text(
        "project:\n  name: t\n"
        "mcp_servers:\n  helper:\n    command: python\n"
        "    args: [helper.py]\n"
        "    permissions:\n      env: [HELPER_TOKEN]\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    from ract import trust

    items = {i.name: i.detail for i in trust.trust_items(root)}
    assert "HELPER_TOKEN" in items["helper"]


@pytest.mark.parametrize(
    "raw, ok",
    [
        ({"env": ["A"], "executes": True}, True),
        ({"read": ["docs/*.md"], "write": []}, True),
        ({"network": ["localhost:8080"]}, True),
        ({"env": "A"}, False),
        ({"executes": "yes"}, False),
        ({"read": [1]}, False),
    ],
)
def test_declaration_shapes(raw: dict, ok: bool) -> None:
    permissions, refusal = parse_permissions(raw, kind="mcp")
    assert (permissions is not None) is ok
