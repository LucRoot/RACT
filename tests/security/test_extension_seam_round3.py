"""Anchors that share settings load; trust is kept per config file.

An ordinary YAML anchor (``&x`` used again as ``*x``) loads for the run and
for trust alike; only a file whose aliases would expand far past what its
text could hold is refused, quickly. Trusting ``ci.yaml`` keeps the trust
of the root's ``ract.yaml``, and ``ract doctor --extensions --config``
reports the extensions of the config it is given.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from ract import trust
from ract.extension_manifest import extension_states, parse_permissions


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "state"
    home.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(home))
    trust._DECIDED.clear()


SERVER = (
    "mcp_servers:\n"
    "  probe:\n"
    f"    command: {sys.executable!r}\n"
    "    args: [-c, '1']\n"
    "    permissions:\n"
    "      env: []\n"
)

ANCHORED = (
    "project:\n  name: t\n"
    "shared: &limits {wall_clock_minutes: 5}\n"
    "limits: *limits\n" + SERVER
)

ALIAS_BOMB = (
    'a: &a ["x","x","x","x","x","x","x","x","x"]\n'
    "b: &b [*a,*a,*a,*a,*a,*a,*a,*a,*a]\n"
    "c: &c [*b,*b,*b,*b,*b,*b,*b,*b,*b]\n"
    "d: &d [*c,*c,*c,*c,*c,*c,*c,*c,*c]\n"
    "e: &e [*d,*d,*d,*d,*d,*d,*d,*d,*d]\n"
    "f: &f [*e,*e,*e,*e,*e,*e,*e,*e,*e]\n"
    "g: &g [*f,*f,*f,*f,*f,*f,*f,*f,*f]\n"
)


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    return root


def test_an_ordinary_anchor_loads_for_the_run_and_for_trust(
    tmp_path: Path, state: None
) -> None:
    from ract.harness import _load_config

    root = _root(tmp_path)
    config = root / "ract.yaml"
    config.write_text(ANCHORED, encoding="utf-8")
    loaded = _load_config(config)
    assert loaded.is_ok(), loaded.error
    assert loaded.unwrap()["limits"] == {"wall_clock_minutes": 5}
    data, refusal = trust.load_repository_config(root)
    assert refusal is None and data["limits"] == {"wall_clock_minutes": 5}
    trust.trust(root)
    assert trust.is_trusted(root)


def test_an_alias_bomb_is_still_refused_quickly(tmp_path: Path) -> None:
    from ract.harness import _load_config

    root = _root(tmp_path)
    config = root / "ract.yaml"
    config.write_text(ALIAS_BOMB, encoding="utf-8")
    started = time.monotonic()
    loaded = _load_config(config)
    assert not loaded.is_ok()
    data, refusal = trust.load_repository_config(root)
    assert data == {} and refusal and "aliases are not followed" in refusal
    assert time.monotonic() - started < 12


def test_a_recursive_alias_is_refused(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "ract.yaml").write_text("a: &a [1, *a]\n", encoding="utf-8")
    data, refusal = trust.load_repository_config(root)
    assert data == {} and refusal


def test_trusting_two_configs_keeps_both(tmp_path: Path, state: None) -> None:
    root = _root(tmp_path)
    (root / "ract.yaml").write_text(SERVER, encoding="utf-8")
    ci = root / "ci.yaml"
    ci.write_text(SERVER.replace("'1'", "'2'"), encoding="utf-8")
    trust.trust(root)
    trust.trust(root, config_path=ci)
    assert trust.is_trusted(root)
    assert trust.is_trusted(root, config_path=ci)
    assert trust.untrust(root, config_path=ci)
    assert trust.is_trusted(root)
    assert not trust.is_trusted(root, config_path=ci)


def test_doctor_reports_the_config_it_is_given(tmp_path: Path, capsys) -> None:
    from ract.cli import _doctor_extensions

    root = _root(tmp_path)
    ci = root / "ci.yaml"
    ci.write_text(SERVER, encoding="utf-8")
    assert [s["name"] for s in extension_states(root, config_path=ci)] == ["probe"]
    assert _doctor_extensions(ci, json_output=False) == 0
    assert "mcp probe" in capsys.readouterr().out


def test_the_hint_names_the_config_file(tmp_path: Path, state: None, capsys) -> None:
    root = _root(tmp_path)
    ci = root / "ci.yaml"
    ci.write_text(SERVER, encoding="utf-8")
    assert trust.decide(root, interactive=False, config_path=ci) is False
    assert "ract trust --config ci.yaml" in capsys.readouterr().err


@pytest.mark.parametrize(
    "name", ["GIT_CONFIG", "NODE_REPL_EXTERNAL_MODULE", "PROMPT_COMMAND"]
)
def test_more_names_are_refused(name: str) -> None:
    permissions, refusal = parse_permissions({"env": [name]}, kind="hook")
    assert permissions is None and refusal


def test_env_values_are_redacted_and_said_to_be_as_written(
    tmp_path: Path,
) -> None:
    from ract import redaction

    root = _root(tmp_path)
    secret = "known-secret-" + "Z" * 20
    (root / "ract.yaml").write_text(
        SERVER + f"    env:\n      MODE: fast\n      OTHER: {secret}\n",
        encoding="utf-8",
    )
    redaction.register_known(secret)
    try:
        line = next(i.line() for i in trust.trust_items(root) if i.name == "probe")
    finally:
        redaction.clear_known()
    assert "MODE=fast" in line and secret not in line
    assert "as written in the repository's config" in line
