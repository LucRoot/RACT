"""The extension manifest: repository extensions declare what they need (V7-18).

A governed extension (a hook, an MCP server, a verifier adapter, a playbook,
a role) that comes from a repository may carry a ``permissions`` object:
files read, files written, network hosts, environment names passed, and
whether it executes anything. The trust prompt shows the declaration next
to the command text and the declaration is part of the trust digest (for
hooks the whole file is hashed, for the others the declaration is in the
item text). RACT enforces what it controls: the environment passed to the
extension is cut to the declared names. What a subprocess is not confined
from is said plainly: on a platform with no enforcing sandbox backend the
report says ``declared, not enforced``, never ``enforced``.

An extension that declares nothing shows as ``undeclared (refused)``: a
policy hook without a declaration is refused, and a refused policy hook
denies (fail closed). An observer hook that declares nothing keeps the
standing behaviour: it cannot deny, ask or approve anything anyway, and
it receives the standing scrubbed environment, so refusing it would add
no safety.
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


def test_an_observer_hook_that_declares_nothing_keeps_the_standing_behaviour(
    tmp_path: Path,
) -> None:
    """An observer without a declaration still runs: it has no authority anyway."""
    root = _repo(tmp_path, {"name": "watch", "command": ["python", "-c", "print(1)"]})
    manager = HookManager(base_dir=root / ".ract" / "hooks")
    results = manager.run_hooks("pre", {})
    assert results[0]["returncode"] == 0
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
            "permissions": {"env": ["RACT_TEST_DECLARED"]},
        },
    )
    monkeypatch.setenv("RACT_TEST_DECLARED", "yes")
    monkeypatch.setenv("RACT_TEST_SECRET_OTHER", "no")
    manager = HookManager(base_dir=root / ".ract" / "hooks")
    env_box: dict = {}
    real_spawn = "ract.executor.process_group"

    import ract.hook_system as hook_system

    original = hook_system._run_bounded

    def spy(command, env, *a, **kw):
        env_box.update(env)
        return original(command, env, *a, **kw)

    monkeypatch.setattr(hook_system, "_run_bounded", spy)
    manager.run_hooks("pre", {})
    assert env_box["RACT_TEST_DECLARED"] == "yes"
    assert "RACT_TEST_SECRET_OTHER" not in env_box


def test_a_hook_with_no_declaration_gets_the_standing_environment(
    tmp_path: Path, monkeypatch
) -> None:
    root = _repo(tmp_path, {"name": "watch", "command": ["python", "-c", "print(1)"]})
    monkeypatch.delenv("RACT_TEST_DECLARED", raising=False)
    manager = HookManager(base_dir=root / ".ract" / "hooks")
    env_box: dict = {}
    import ract.hook_system as hook_system

    original = hook_system._run_bounded

    def spy(command, env, *a, **kw):
        env_box.update(env)
        return original(command, env, *a, **kw)

    monkeypatch.setattr(hook_system, "_run_bounded", spy)
    manager.run_hooks("pre", {})
    assert "RACT_TEST_DECLARED" not in env_box


# ------------------------------------------------------------------ doctor


def test_doctor_never_reports_enforced_without_an_enforcing_backend(
    tmp_path: Path, monkeypatch
) -> None:
    """On a platform with no enforcing backend the report says not enforced."""
    root = _repo(
        tmp_path,
        {
            "name": "gate",
            "command": ["python", "-c", "print(1)"],
            "permissions": {"env": ["A"]},
        },
    )
    from ract import extension_manifest

    monkeypatch.setattr(
        extension_manifest, "enforcing_backend", lambda **kw: (None, "no backend here")
    )
    states = extension_manifest.extension_states(root)
    gate = next(s for s in states if s["name"] == "pre_gate")
    assert gate["state"] == "declared, not enforced (no backend here)"
    assert "and enforced" not in gate["state"]


def test_doctor_reports_the_enforcing_backend_name_when_one_exists(
    tmp_path: Path, monkeypatch
) -> None:
    root = _repo(
        tmp_path,
        {
            "name": "gate",
            "command": ["python", "-c", "print(1)"],
            "permissions": {"env": ["A"]},
        },
    )
    from ract import extension_manifest

    monkeypatch.setattr(
        extension_manifest,
        "enforcing_backend",
        lambda **kw: (type("B", (), {"name": "testbackend"}), ""),
    )
    states = extension_manifest.extension_states(root)
    gate = next(s for s in states if s["name"] == "pre_gate")
    assert gate["state"] == "declared and enforced by testbackend"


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
