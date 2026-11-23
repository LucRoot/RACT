"""V7-R01: deny-wins layered precedence for tier-3 commands.

Layers, highest first: the user's configuration (deny rules, a tier-3 switch,
a mode ceiling), the project's signed policy, the session's approvals. A deny
beats an allow in every layer whatever order the rules are written in, a
project allow never lifts a user deny, and the trace names the layer and the
rule that decided. The user file is hostile input and fails closed.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from ract.policy.layers import (
    UserRules,
    cap_mode,
    load_user_rules,
    parse_user_rules,
    user_config_file,
)
from ract.policy.matcher import classify

PATH = os.path.dirname(sys.executable)
ARGV = ["python", "--version"]


@dataclass
class Allow:
    id: str
    argv: list[str]
    env_extra: list[str] = field(default_factory=list)


@dataclass
class Deny:
    argv: list[str]


@dataclass
class Commands:
    allow: list[Allow] = field(default_factory=list)
    deny: list[Deny] = field(default_factory=list)


@dataclass
class Policy:
    commands: Commands


def _classify(tmp_path: Path, policy: Any, user: UserRules | None = None):
    return classify(ARGV, policy, tmp_path, path_env=PATH, user=user or UserRules())


def test_an_allow_alone_matches_in_the_project_layer(tmp_path: Path) -> None:
    match = _classify(
        tmp_path, Policy(Commands(allow=[Allow("py", ["python", "--version"])]))
    )
    assert match.outcome == "matches" and match.layer == "project"


@pytest.mark.parametrize("deny_first", [True, False])
@pytest.mark.parametrize(
    "deny_argv", [["python"], ["python", "--version"], ["python", "--version"]]
)
def test_deny_beats_allow_in_every_order(
    tmp_path: Path, deny_first: bool, deny_argv: list[str]
) -> None:
    allow = Allow("py", ["python", "--version"])
    deny = Deny(deny_argv)
    commands = Commands(allow=[allow], deny=[deny])
    if deny_first:
        commands = Commands(deny=[deny], allow=[allow])
    match = _classify(tmp_path, Policy(commands))
    assert match.outcome == "refused"
    assert match.layer == "project" and "(project layer)" in match.reason


@pytest.mark.parametrize("project_allows", [True, False])
def test_a_project_rule_cannot_loosen_a_user_deny(
    tmp_path: Path, project_allows: bool
) -> None:
    user = parse_user_rules({"commands": {"deny": [["python", "--version"]]}})
    policy = Policy(Commands(allow=[Allow("py", ["python"])] if project_allows else []))
    match = _classify(tmp_path, policy, user)
    assert match.outcome == "refused"
    assert match.layer == "user"
    assert match.rule_id == "python --version"
    assert "(user layer)" in match.reason


def test_a_user_deny_matches_on_the_normalised_program_name(tmp_path: Path) -> None:
    """``Python.EXE`` is ``python``: matching is on the normalised argv."""
    user = parse_user_rules({"commands": {"deny": [["PYTHON.exe"]]}})
    match = _classify(tmp_path, Policy(Commands(allow=[Allow("py", ["python"])])), user)
    assert match.outcome == "refused" and match.layer == "user"


def test_tier3_disabled_in_the_user_layer_refuses_every_command(tmp_path: Path) -> None:
    user = parse_user_rules({"tier3": "disabled"})
    match = _classify(tmp_path, Policy(Commands(allow=[Allow("py", ["python"])])), user)
    assert match.outcome == "refused" and match.layer == "user"
    assert "tier3: disabled" in match.reason


def test_the_user_mode_ceiling_only_tightens() -> None:
    assert cap_mode("allowlist", parse_user_rules({"max_mode": "ask"})) == "ask"
    assert cap_mode("ask", parse_user_rules({"max_mode": "allowlist"})) == "ask"
    assert cap_mode("allowlist", parse_user_rules({})) == "allowlist"


@pytest.mark.parametrize(
    "data",
    [
        [],
        "text",
        {"commands": {"allow": [["python"]]}},
        {"commands": {"deny": "python"}},
        {"commands": {"deny": [["python", 3]]}},
        {"commands": {"deny": [["py\x1bthon"]]}},
        {"tier3": "off"},
        {"max_mode": "unrestricted"},
        {"something_else": 1},
    ],
)
def test_a_user_file_of_the_wrong_shape_fails_closed(tmp_path: Path, data: Any) -> None:
    user = parse_user_rules(data, "config.yaml")
    assert user.refusal and "tier 3 is refused" in user.refusal
    match = _classify(tmp_path, Policy(Commands(allow=[Allow("py", ["python"])])), user)
    assert match.outcome == "refused" and match.layer == "user"


def test_the_user_file_is_read_from_the_user_config_folder(tmp_path: Path) -> None:
    path = user_config_file(tmp_path)
    path.write_text(
        "commands:\n  deny:\n    - [git, push]\nmax_mode: ask\n", encoding="utf-8"
    )
    user = load_user_rules(tmp_path)
    assert (
        user.deny == (("git", "push"),) and user.max_mode == "ask" and not user.refusal
    )


def test_an_oversized_or_alias_bomb_user_file_fails_closed(tmp_path: Path) -> None:
    path = user_config_file(tmp_path)
    path.write_bytes(b"commands:\n  deny:\n" + b"    - [x]\n" * 20_000)
    assert load_user_rules(tmp_path).refusal
    bomb = "a: &a [x, x, x, x, x, x, x, x, x]\n" + "".join(
        f"{chr(98 + i)}: &{chr(98 + i)} [*{chr(97 + i)}, *{chr(97 + i)}, *{chr(97 + i)}]\n"
        for i in range(8)
    )
    path.write_text(bomb, encoding="utf-8")
    assert load_user_rules(tmp_path).refusal


def test_the_operator_key_pin_is_allowed_beside_the_rules() -> None:
    user = parse_user_rules({"operator_key": {"key_id": "k", "public_key": "x"}})
    assert not user.refusal


def test_the_decision_event_names_the_rule_and_tier_that_decided(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.tools import ToolRefused
    from ract.tools import tests_tool

    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "ract.trace.sink.emit", lambda kind, payload, **kw: seen.append((kind, payload))
    )
    user = parse_user_rules({"commands": {"deny": [["python", "--version"]]}})
    monkeypatch.setattr("ract.policy.matcher.load_user_rules", lambda: user)

    class Ctx:
        grant = type(
            "G", (), {"policy": Policy(Commands(allow=[Allow("py", ["python"])]))}
        )()
        model_written: frozenset[str] = frozenset()
        project = tmp_path

    with pytest.raises(ToolRefused):
        tests_tool.run_under_rule(
            tmp_path,
            Ctx(),
            Allow("py", ["python"]),
            ARGV,
            "check",
            kind="test",
            refused_hint="",
            notes=[],
        )
    decided = [p for k, p in seen if k == "policy.decided"]
    assert len(decided) == 1
    assert decided[0]["verdict"] == "deny"
    assert decided[0]["layer"] == "user"
    assert decided[0]["rule"] == "python --version"
    assert len(decided[0]["argv_digest"]) == 64
    assert "argv" not in decided[0]
