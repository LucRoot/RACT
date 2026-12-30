"""A YAML file that does not parse never prints or keeps the broken line's key.

PyYAML's error text quotes the offending line, and its problem quotes what the
parser read there: an alias name (``*<key>``), a tag (``!<key>``), a tag
handle. A tagged value its converter refuses (``!!int <key>``) raises the
converter's own error, with the value. Each broken line below is one the
redaction does not mask, so these tests check what each place prints and
keeps, not what the redaction hides: stdout, stderr, and every file left under
the project and the profile (``.ract/loop_report.json`` among them).
"""

from __future__ import annotations

import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SENTINEL = "SENTINELKEYyamlecho7c1e9"
SHAPES = {
    "open quote and a note": f'api_key: "{SENTINEL}  # note',
    "alias": f"api_key: *{SENTINEL}",
    "tag": f"api_key: !{SENTINEL}",
    "tag handle": f"api_key: !{SENTINEL}!rest x",
    "merge alias": f"<<: *{SENTINEL}",
    "int tag": f"api_key: !!int {SENTINEL}",
    "tab indent": f"\tapi_key: {SENTINEL}",
    "open flow mapping": f"x: {{api_key: {SENTINEL}",
}


def _config(shape: str) -> str:
    # A tab cannot indent, so that line keeps its own (a tab) in place of four spaces.
    line = SHAPES[shape] if shape == "tab indent" else f"    {SHAPES[shape]}"
    return (
        "project:\n  name: demo\n"
        "manager_provider: m\n"
        "providers:\n  m:\n    adapter: openai_compatible\n"
        "    base_url: http://127.0.0.1:9/v1\n"
        f"{line}\n"
        "    model: x\n"
    )


def _file(shape: str) -> str:
    return f"name: x\n{SHAPES[shape]}\nmore: y\n"


@pytest.fixture(params=sorted(SHAPES))
def shape(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def ws(tmp_path: Path, shape: str) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    (folder / "README.md").write_text("# demo\n", encoding="utf-8")
    (folder / "ract.yaml").write_text(_config(shape), encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=d", "-c", "user.email=d@example.invalid"]
        + ["commit", "-q", "-m", "c"],
        cwd=folder,
        check=True,
        capture_output=True,
    )
    return folder


def _ract(ws: Path, *args: str) -> subprocess.CompletedProcess[str]:
    profile = ws.parent / "profile"
    for name in ("local", "roaming", "home", "tmp"):
        (profile / name).mkdir(parents=True, exist_ok=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("OPENAI", "ANTHROPIC", "PYTHONPATH"))
    }
    env.update(
        PYTHONPATH=os.pathsep.join([str(ROOT / "src"), str(ROOT)]),
        PYTHONDONTWRITEBYTECODE="1",
        LOCALAPPDATA=str(profile / "local"),
        APPDATA=str(profile / "roaming"),
        HOME=str(profile / "home"),
        USERPROFILE=str(profile / "home"),
        TEMP=str(profile / "tmp"),
        TMP=str(profile / "tmp"),
        HTTP_PROXY="http://127.0.0.1:9",
        HTTPS_PROXY="http://127.0.0.1:9",
        NO_PROXY="127.0.0.1,localhost",
        NO_COLOR="1",
    )
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=ws,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
        stdin=subprocess.DEVNULL,
    )


def _files_holding_the_key(root: Path) -> list[str]:
    return [
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file()
        and path.name != "ract.yaml"
        and ".git" not in path.parts
        and SENTINEL.encode() in path.read_bytes()
    ]


# Each command that printed the key from a broken config, or kept it.
COMMANDS = {
    "headless": ["-p", "x"],
    "run": ["run", "x"],
    "loop": ["run", "--loop", "--yolo", "--max-iterations", "1", "x"],
    "doctor": ["doctor"],
    "doctor providers": ["doctor", "--check-providers"],
    "config validate": ["config", "validate"],
    "provider health": ["provider", "health"],
    "router health": ["router", "health"],
    "mcp list": ["mcp", "list"],
    "fence inspect": ["fence", "inspect", "--file", "README.md"],
    "retrieval search": ["retrieval", "search", "x"],
    "audit": ["audit"],
    "infer": ["infer", "x"],
    "coverage status": ["coverage", "status"],
    "config diff": ["config", "diff", "--baseline", "ract.yaml"],
}


@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_a_broken_config_line_is_never_printed_or_kept(ws: Path, name: str) -> None:
    result = _ract(ws, *COMMANDS[name], "--config", "ract.yaml")

    out = result.stdout + result.stderr
    assert SENTINEL not in out, out
    assert "Traceback" not in out, out
    assert _files_holding_the_key(ws.parent) == []


def _no_key(text: str) -> None:
    assert SENTINEL not in text, text
    assert "line " in text or "not readable (" in text, text


def test_unlock_names_the_place_in_the_user_config(
    tmp_path: Path, shape: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.policy import unlock

    (tmp_path / "config.yaml").write_text(_file(shape), encoding="utf-8")
    unlock.window_minutes("confined", tmp_path)
    _no_key(capsys.readouterr().err)
    unlock.window_note(tmp_path)
    _no_key(capsys.readouterr().err)


def test_setup_names_the_place_in_ract_yaml(
    tmp_path: Path, shape: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.setup.wizard import _write_step_tools

    path = tmp_path / "ract.yaml"
    path.write_text(_file(shape), encoding="utf-8")
    assert _write_step_tools(path) is False
    _no_key(capsys.readouterr().out)


def _raised(call: Any) -> str:
    with pytest.raises(Exception) as caught:  # noqa: PT011 -- each loader's own error
        call()
    # The printed traceback, with any chained error, holds no key either.
    chain = "".join(traceback.format_exception(caught.value))
    assert SENTINEL not in chain, chain
    return str(caught.value)


@pytest.mark.parametrize(
    "loader", ["policy", "playbook", "role", "budget defaults", "memory playbook"]
)
def test_each_loader_names_the_place_not_the_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: str, shape: str
) -> None:
    from ract.memory import budget_registry
    from ract.memory import playbooks as memory_playbooks
    from ract.playbooks.loader import parse_playbook
    from ract.policy.grant import parse_policy
    from ract.roles.loader import parse_role

    text = _file(shape)
    defaults = tmp_path / "budgets.yaml"
    defaults.write_text(text, encoding="utf-8")
    (tmp_path / "broken.yaml").write_text(text, encoding="utf-8")
    monkeypatch.setattr(memory_playbooks, "PLAYBOOKS_DIR", tmp_path)
    calls = {
        "policy": lambda: parse_policy(text),
        "playbook": lambda: parse_playbook(text, name="p"),
        "role": lambda: parse_role(text, name="r"),
        "budget defaults": lambda: budget_registry.load_defaults(defaults),
        "memory playbook": lambda: memory_playbooks.load_playbook("broken"),
    }

    _no_key(_raised(calls[loader]))


def test_the_problem_is_a_fixed_sentence(shape: str) -> None:
    import yaml

    from ract.config_errors import load_yaml, yaml_problem

    with pytest.raises(yaml.YAMLError) as caught:
        load_yaml(_file(shape))
    words = yaml_problem(caught.value)
    assert SENTINEL not in words
    assert words.startswith("line "), words


def test_a_tag_conversion_error_is_still_a_value_error() -> None:
    from ract.config_errors import load_yaml

    with pytest.raises(ValueError):  # noqa: PT011 -- the places that catch ValueError
        load_yaml(f"a: !!int {SENTINEL}")
    assert load_yaml("a: !!int 7") == {"a": 7}


def test_the_loop_report_keeps_no_key_in_its_text(tmp_path: Path) -> None:
    import json

    from ract.loop_controller import LoopController, LoopIteration, LoopResult

    controller = LoopController.__new__(LoopController)
    controller.project_dir = tmp_path
    controller.test_command = ["-m", "pytest"]
    controller._tax_notes, controller._run_notes = [], []
    key = "sk-" + "fakeLOOPREPORT" + "0" * 20
    iteration = LoopIteration(
        index=1,
        intent="x",
        report=None,
        test_returncode=None,
        test_summary="",
        test_output="",
        quality_score=0.0,
        reflection=f"failed: {key}",
        decision="stop",
        error=f"preflight: api_key: {key}",
    )
    result = LoopResult(
        iterations=[iteration],
        final_decision="stop",
        summary=f"stopped: {key}",
        handshake_milestones=[],
    )

    path = controller.write_report(result)

    text = path.read_text(encoding="utf-8")
    assert key not in text
    assert json.loads(text)["iterations"][0]["error"].startswith("preflight: ")


def test_an_open_quote_is_named_where_it_began() -> None:
    import yaml

    from ract.config_errors import load_yaml, yaml_problem

    with pytest.raises(yaml.YAMLError) as caught:
        load_yaml(f'name: x\napi_key: "{SENTINEL}\nmore: y\n')
    words = yaml_problem(caught.value)
    assert "(it began at line 2, column 10)" in words, words
    assert SENTINEL not in words


def test_the_cli_names_a_yaml_error_no_command_caught(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract import cli
    from ract.config_errors import load_yaml

    def fails(argv: list[str] | None) -> int:
        try:
            load_yaml(f"a: *{SENTINEL}")
        except Exception as exc:
            raise RuntimeError("wrapped") from exc
        return 0

    monkeypatch.setattr(cli, "_main", fails)
    assert cli.main(["status"]) == 2
    out = capsys.readouterr()
    assert SENTINEL not in out.out + out.err
    assert "a YAML file could not be read: line 1, column 4" in out.err


def test_the_cli_lets_other_errors_through(monkeypatch: pytest.MonkeyPatch) -> None:
    from ract import cli

    def fails(argv: list[str] | None) -> int:
        raise KeyError("not a YAML error")

    monkeypatch.setattr(cli, "_main", fails)
    with pytest.raises(KeyError):
        cli.main(["status"])


def test_the_bounded_parse_child_imports_no_ract() -> None:
    # The child runs alone with -I: it must parse with the loader beside it,
    # never an installed RACT, and name a problem in the same fixed words.
    import subprocess
    import sys

    import ract.bounded_parse as bounded
    from ract.bounded_parse import Unparsed, parse

    assert parse("yaml-config", "a: 1\n") == {"a": 1}
    with pytest.raises(Unparsed) as caught:
        parse("yaml-config", f"a: !{SENTINEL} x\n")
    assert SENTINEL not in caught.value.reason
    assert "line 1, column 4" in caught.value.reason
    probe = (
        "import runpy, sys; sys.argv = ['x', 'yaml-config']; sys.stdin = open(0); "
        f"runpy.run_path({bounded.__file__!r}, run_name='__main__')"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-X", "importtime", "-c", probe],
        input="a: 1\n",
        capture_output=True,
        text=True,
        timeout=60,
    )
    imported = [line.rsplit("|", 1)[-1].strip() for line in done.stderr.splitlines()]
    assert not [name for name in imported if name == "ract" or name.startswith("ract.")]


@pytest.mark.parametrize("shape", sorted(SHAPES))
@pytest.mark.parametrize("helper", ["openapi spec", "capability manifest", "answers"])
def test_each_yaml_helper_names_the_place_on_its_own(
    tmp_path: Path, shape: str, helper: str
) -> None:
    import traceback

    from ract.openapi_spec_parser import load_spec
    from ract.security.manifest import load_manifest_from_yaml
    from ract.setup.wizard import Answers

    text = f"a:\n  b: 1\n{SHAPES[shape]}"
    spec = tmp_path / "spec.yaml"
    spec.write_text(text, encoding="utf-8")
    call = {
        "openapi spec": lambda: load_spec(spec),
        "capability manifest": lambda: load_manifest_from_yaml(text),
        "answers": lambda: Answers.from_yaml(text),
    }[helper]
    with pytest.raises(Exception) as caught:
        call()
    shown = "".join(traceback.format_exception(caught.value))
    assert SENTINEL not in shown, shown
    assert "could not be read" in str(caught.value)


def test_a_duplicate_anchor_has_its_own_sentence() -> None:
    import yaml

    from ract.config_errors import load_yaml, yaml_problem

    with pytest.raises(yaml.YAMLError) as caught:
        load_yaml("a: &x 1\nb: &x 2\n")
    assert "an anchor given twice" in yaml_problem(caught.value)


def test_setup_names_the_path_when_the_file_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.setup import wizard

    target = tmp_path / "ract.yaml"
    target.write_text("a: 1\n", encoding="utf-8")

    def refused(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(Path, "read_text", refused)
    assert wizard._write_step_tools(target) is False
    out = capsys.readouterr().out
    assert str(target) in out and "not readable (PermissionError)" in out


@pytest.mark.parametrize("whole", [False, True])
def test_a_config_number_names_the_field_never_the_value(whole: bool) -> None:
    from ract.config_errors import ConfigValueError, config_number

    for value in (
        SENTINEL,
        [SENTINEL],
        {"a": SENTINEL},
        True,
        "1e999999" if whole else None,
    ):
        with pytest.raises(ConfigValueError) as caught:
            config_number(value, "limits.max_cost", whole=whole)
        assert SENTINEL not in str(caught.value)
        assert "'limits.max_cost'" in str(caught.value)
        assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert config_number("3", "x", whole=whole) == 3
    assert config_number(2.5, "x") == 2.5


def test_the_cli_names_a_config_value_error_no_command_caught(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract import cli
    from ract.config_errors import config_number

    def fails(argv: list[str] | None) -> int:
        try:
            config_number(SENTINEL, "dead_code_auction.min_age_days", whole=True)
        except ValueError as exc:
            raise RuntimeError("wrapped") from exc
        return 0

    monkeypatch.setattr(cli, "_main", fails)
    assert cli.main(["audit"]) == 2
    out = capsys.readouterr()
    assert SENTINEL not in out.out + out.err
    assert "'dead_code_auction.min_age_days' must be a whole number" in out.err


@pytest.mark.parametrize("tag", ["!!bool", "!!timestamp", "!!float", "!!int"])
def test_every_tag_conversion_failure_is_a_marked_error(tag: str) -> None:
    import traceback

    import yaml

    from ract.config_errors import load_yaml, yaml_problem

    with pytest.raises(yaml.YAMLError) as caught:
        load_yaml(f"a:\n  api_key: {tag} {SENTINEL}\n")
    assert SENTINEL not in "".join(traceback.format_exception(caught.value))
    assert SENTINEL.lower() not in "".join(traceback.format_exception(caught.value))
    assert yaml_problem(caught.value).startswith("line 2, column 12:")


@pytest.mark.parametrize(
    "text, kind",
    [
        ("a: 1\n---\nb: 2\n", "more than one document"),
        ("a: & x\n", "with no name after its sign"),
        ('a: "\\xZZ"\n', "a bad escape in a double-quoted value"),
        ("%YAML 9.9\n---\na: 1\n", "a %YAML directive of a version"),
    ],
)
def test_more_problems_have_their_own_sentence(text: str, kind: str) -> None:
    import yaml

    from ract.config_errors import load_yaml, yaml_problem

    with pytest.raises(yaml.YAMLError) as caught:
        load_yaml(text)
    assert kind in yaml_problem(caught.value)


def test_a_parse_refusal_reaches_the_run_in_fixed_words(tmp_path: Path) -> None:
    # The bounded parse's reason is already RACT's words: shown as it is.
    from ract import harness

    config = tmp_path / "ract.yaml"
    config.write_text(f"a: [1, 2\napi_key: {SENTINEL}\n", encoding="utf-8")
    error = harness._load_config(config).error or ""
    assert error.startswith("Failed to parse config: line "), error
    assert "a list in brackets that is not closed" in error
    assert "not readable (str)" not in error and SENTINEL not in error
