"""`ract mcp import --from <file>`: one editor MCP file into ract.yaml.

The named file is hostile input: it is read capped, a link is refused, it
is parsed in a bounded child, and a name given twice is refused. Each entry
is mapped to the ``mcp_servers`` schema and checked by ``check_mcp_server``.
An entry with a literal secret is refused. Nothing is written without a
person at a terminal, a server that would be replaced must be named, and
the rest of ract.yaml keeps its bytes. A written server is untrusted until
``ract trust``, and without a permissions declaration it is not started.

The suite's conftest gives every test a temporary user state folder, so
the trust store written here is never the operator's.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
import yaml

BASE = (
    "# project config\nprovider:\n  name: fake   # a comment\n\nlimits:\n  steps: 5\n"
)

WITH_SERVER = (
    "# project config\n"
    "mcp_servers:   # the servers\n"
    "    docs:\n"
    '        command: "docs-server"\n'
    "        permissions:\n"
    "            executes: true\n"
    "    # keep this comment\n"
    "    zeta: {command: zeta-server, permissions: {executes: true}}\n"
    "\n"
    "limits:\n"
    "  steps: 5\n"
)

GITHUB_TOKEN = "ghp_" + "A1b2C3d4E5" * 4
OPENAI_KEY = "sk-" + "q7Wz" * 8


def _project(tmp_path: Path, text: str = BASE) -> Path:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "ract.yaml").write_bytes(text.encode("utf-8"))
    return project


def _editor_file(path: Path, document: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = document if isinstance(document, str) else json.dumps(document)
    path.write_text(text, encoding="utf-8")
    return path


class _Answers:
    """A stand-in for the terminal: scripted answers, prompts recorded."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str = "") -> str:
        self.prompts.append(prompt)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)


def _run(
    project: Path,
    source: Path,
    answers: _Answers,
    *,
    interactive: bool = True,
) -> tuple[int, str, str]:
    import io

    from ract.mcp_import import run_import

    out, err = io.StringIO(), io.StringIO()
    code = run_import(
        project / "ract.yaml",
        source,
        interactive=interactive,
        ask=answers,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue()


def _words(text: str) -> str:
    """*text* with its wrapping undone: one space between words."""
    return " ".join(text.split())


def _servers(project: Path) -> dict[str, Any]:
    data = yaml.safe_load((project / "ract.yaml").read_text(encoding="utf-8"))
    return dict(data.get("mcp_servers") or {})


def _stdio(command: str = "node", *args: str, **extra: Any) -> dict[str, Any]:
    return {"type": "stdio", "command": command, "args": list(args), **extra}


# ------------------------------------------------------------ each format


@pytest.mark.parametrize("target", ["claude", "cursor", "vscode"])
def test_each_editor_format_is_imported(tmp_path: Path, target: str) -> None:
    from ract.mcp_serve import config_block

    project = _project(tmp_path)
    file_name, document = config_block(target, project / "ract.yaml")
    source = _editor_file(project / file_name, document)
    before = (project / "ract.yaml").read_bytes()

    answers = _Answers("n", "y")
    code, out, err = _run(project, source, answers)

    assert code == 0, err
    entry = next(iter(next(iter(document.values())).values()))
    servers = _servers(project)
    assert list(servers) == ["ract"]
    assert servers["ract"]["command"] == entry["command"]
    assert servers["ract"]["args"] == entry["args"]
    assert servers["ract"].get("transport", "stdio") == "stdio"
    # Nothing that was there changed: the section is added after it.
    assert (project / "ract.yaml").read_bytes().startswith(before)
    assert "+" in out and "ract" in out
    assert len(answers.prompts) == 2


def test_a_file_with_neither_key_is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    source = _editor_file(project / "mcp.json", {"other": {}})
    before = (project / "ract.yaml").read_bytes()
    answers = _Answers()
    code, _out, err = _run(project, source, answers)
    assert code == 1
    assert "mcpServers" in err and "servers" in err
    assert (project / "ract.yaml").read_bytes() == before
    assert answers.prompts == []


def test_a_vscode_file_with_comments_is_refused_plainly(tmp_path: Path) -> None:
    project = _project(tmp_path)
    text = '{\n  // a comment\n  "servers": {}\n}\n'
    source = _editor_file(project / ".vscode" / "mcp.json", text)
    code, _out, err = _run(project, source, _Answers())
    assert code == 1
    assert "not read" in _words(err) and "JSON" in err


# ------------------------------------------------------------ secrets


@pytest.mark.parametrize(
    ("entry", "secret", "where"),
    [
        (_stdio("srv", env={"GITHUB_TOKEN": GITHUB_TOKEN}), GITHUB_TOKEN, "env"),
        (
            _stdio("srv", env={"API_KEY": "abcdef1234567890xyz"}),
            "abcdef1234567890xyz",
            "env",
        ),
        (_stdio("srv", "--api-key", OPENAI_KEY), OPENAI_KEY, "args"),
        (_stdio("srv", "--token=abc123def456ghi789"), "abc123def456ghi789", "args"),
        (
            {
                "type": "sse",
                "url": "https://mcp.example.test/sse",
                "headers": {"Authorization": "Bearer " + "x9" * 15},
            },
            "x9" * 15,
            "headers",
        ),
        (
            {
                "type": "sse",
                "url": "https://mcp.example.test/sse?token=abcdef1234567890",
            },
            "abcdef1234567890",
            "url",
        ),
    ],
)
def test_a_literal_secret_is_refused(
    tmp_path: Path, entry: dict[str, Any], secret: str, where: str
) -> None:
    project = _project(tmp_path)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"leaky": entry}})
    before = (project / "ract.yaml").read_bytes()
    answers = _Answers("y", "y")

    code, out, err = _run(project, source, answers)

    assert code == 1
    assert (project / "ract.yaml").read_bytes() == before
    shown = out + err
    assert secret not in shown
    assert "leaky" in shown and "secret" in shown and where in shown
    assert answers.prompts == []


def test_an_env_secret_suggests_a_reference(tmp_path: Path) -> None:
    project = _project(tmp_path)
    entry = _stdio("srv", env={"GITHUB_TOKEN": GITHUB_TOKEN})
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"gh": entry}})
    _code, out, err = _run(project, source, _Answers())
    assert "${GITHUB_TOKEN}" in _words(out + err)


def test_a_secret_entry_is_refused_and_the_others_are_written(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    source = _editor_file(
        project / ".mcp.json",
        {
            "mcpServers": {
                "leaky": _stdio("srv", "--api-key", OPENAI_KEY),
                "clean": _stdio("clean-server", "--stdio"),
            }
        },
    )
    code, out, err = _run(project, source, _Answers("n", "y"))
    assert code == 0, err
    assert list(_servers(project)) == ["clean"]
    assert OPENAI_KEY not in out + err


def test_an_env_reference_becomes_a_declared_name(tmp_path: Path) -> None:
    project = _project(tmp_path)
    entry = _stdio("srv", env={"GITHUB_TOKEN": "${GITHUB_TOKEN}"})
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"gh": entry}})
    code, _out, err = _run(project, source, _Answers("y", "y"))
    assert code == 0, err
    server = _servers(project)["gh"]
    assert "env" not in server
    assert server["permissions"] == {"executes": True, "env": ["GITHUB_TOKEN"]}


@pytest.mark.parametrize(
    ("entry", "words"),
    [
        (_stdio("srv", env={"T": "${input:token}"}), "does not expand"),
        (_stdio("srv", "${workspaceFolder}/x.js"), "does not expand"),
        ({"type": "http", "url": "https://mcp.example.test/mcp"}, "stdio or sse"),
        ({"url": "https://mcp.example.test/mcp"}, "sse"),
        (_stdio("srv", envFile=".env"), "envFile"),
        (_stdio("srv", env={"PYTHONPATH": "/x"}), "load code"),
    ],
)
def test_an_entry_ract_cannot_honour_is_refused(
    tmp_path: Path, entry: dict[str, Any], words: str
) -> None:
    project = _project(tmp_path)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"odd": entry}})
    before = (project / "ract.yaml").read_bytes()
    code, out, err = _run(project, source, _Answers("y", "y"))
    assert code == 1
    assert words in _words(out + err)
    assert (project / "ract.yaml").read_bytes() == before


def test_hidden_characters_are_refused_and_shown_escaped(tmp_path: Path) -> None:
    project = _project(tmp_path)
    entry = _stdio("srv", "safe‮exe.gnp")
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"odd": entry}})
    code, out, err = _run(project, source, _Answers("y", "y"))
    assert code == 1
    assert "‮" not in out + err
    assert "invisible" in out + err


# ------------------------------------------------------------ headless


def test_headless_is_refused_with_a_plain_reason(tmp_path: Path) -> None:
    project = _project(tmp_path)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"a": _stdio()}})
    before = (project / "ract.yaml").read_bytes()
    answers = _Answers("y", "y")

    code, out, err = _run(project, source, answers, interactive=False)

    assert code == 1
    assert answers.prompts == []
    assert (project / "ract.yaml").read_bytes() == before
    assert "terminal" in err and "nothing written" in _words(err)
    assert "a" in out  # the diff is still shown


def test_the_cli_refuses_without_a_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.cli import _mcp_command

    project = _project(tmp_path)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"a": _stdio()}})
    before = (project / "ract.yaml").read_bytes()
    code = _mcp_command(
        ["import", "--from", str(source), "--config", str(project / "ract.yaml")]
    )
    _out, err = capsys.readouterr()
    assert code == 1
    assert "terminal" in err
    assert (project / "ract.yaml").read_bytes() == before


def test_the_cli_needs_from(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from ract.cli import _mcp_command

    project = _project(tmp_path)
    assert _mcp_command(["import", "--config", str(project / "ract.yaml")]) == 2
    assert "--from" in capsys.readouterr().err
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"a": _stdio()}})
    argv = ["import", "--from", str(source), "--config", str(project / "ract.yaml")]
    assert _mcp_command([*argv, "--json"]) == 2
    assert "--json" in capsys.readouterr().err


def test_only_the_named_file_and_the_config_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import mcp_import

    project = _project(tmp_path)
    _editor_file(project / ".mcp.json", {"mcpServers": {"x": _stdio()}})
    _editor_file(project / ".cursor" / "mcp.json", {"mcpServers": {"y": _stdio()}})
    named = _editor_file(tmp_path / "chosen.json", {"servers": {"a": _stdio()}})
    read: list[str] = []
    real = mcp_import.read_untrusted

    def recording(path: Any, **kwargs: Any) -> Any:
        read.append(os.path.normcase(os.path.abspath(path)))
        return real(path, **kwargs)

    monkeypatch.setattr(mcp_import, "read_untrusted", recording)
    _run(project, named, _Answers(), interactive=False)
    assert set(read) == {
        os.path.normcase(os.path.abspath(named)),
        os.path.normcase(os.path.abspath(project / "ract.yaml")),
    }


# ------------------------------------------------------------ hostile file


def _link_folder(link: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_a_link_out_of_the_project_is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    outside = tmp_path / "outside"
    _editor_file(outside / "mcp.json", {"servers": {"a": _stdio()}})
    _link_folder(project / ".vscode", outside)
    before = (project / "ract.yaml").read_bytes()
    code, _out, err = _run(project, project / ".vscode" / "mcp.json", _Answers())
    assert code == 1
    assert "link" in err
    assert (project / "ract.yaml").read_bytes() == before


def test_a_file_link_is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    real = _editor_file(project / "real.json", {"mcpServers": {"a": _stdio()}})
    link = project / ".mcp.json"
    try:
        os.symlink(real, link)
    except OSError as exc:
        pytest.skip(f"this account cannot make a file link: {exc}")
    code, _out, err = _run(project, link, _Answers())
    assert code == 1
    assert "link" in err


def test_an_oversized_file_is_refused(tmp_path: Path) -> None:
    from ract.mcp_import import MAX_IMPORT_BYTES

    project = _project(tmp_path)
    padding = "x" * MAX_IMPORT_BYTES
    source = _editor_file(
        project / ".mcp.json",
        {"mcpServers": {"a": _stdio("node", padding)}},
    )
    before = (project / "ract.yaml").read_bytes()
    code, _out, err = _run(project, source, _Answers())
    assert code == 1
    assert "larger than" in _words(err)
    assert (project / "ract.yaml").read_bytes() == before


def test_a_missing_file_and_bad_bytes_are_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    code, _out, err = _run(project, project / "nothing.json", _Answers())
    assert code == 1 and "not read" in _words(err)
    bad = project / "bad.json"
    bad.write_bytes(b'{"mcpServers": {"a": {"command": "\xff"}}}')
    code, _out, err = _run(project, bad, _Answers())
    assert code == 1 and "UTF-8" in err


def test_a_name_given_twice_in_the_file_is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    text = '{"mcpServers": {"a": {"command": "one"}, "a": {"command": "two"}}}'
    source = _editor_file(project / ".mcp.json", text)
    before = (project / "ract.yaml").read_bytes()
    answers = _Answers("y", "y")
    code, _out, err = _run(project, source, answers)
    assert code == 1
    assert "twice" in err
    assert answers.prompts == []
    assert (project / "ract.yaml").read_bytes() == before


def test_a_name_that_is_not_plain_is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path)
    source = _editor_file(
        project / ".mcp.json", {"mcpServers": {"bad name\n": _stdio()}}
    )
    code, out, err = _run(project, source, _Answers("y", "y"))
    assert code == 1
    assert "plain name" in out + err
    assert "\n" not in [line for line in out.splitlines() if "bad name" in line][0]


# ------------------------------------------------------------ replace


def test_replacing_a_server_needs_its_name_typed(tmp_path: Path) -> None:
    project = _project(tmp_path, WITH_SERVER)
    source = _editor_file(
        project / ".mcp.json", {"mcpServers": {"docs": _stdio("new-docs")}}
    )
    before = (project / "ract.yaml").read_bytes()

    # "y" is not the name: the existing server is kept and nothing else is new.
    answers = _Answers("y", "y", "y")
    code, out, _err = _run(project, source, answers)
    assert code == 1
    assert (project / "ract.yaml").read_bytes() == before
    assert "docs" in answers.prompts[0]
    assert "replace" in out

    answers = _Answers("docs", "n", "y")
    code, _out, err = _run(project, source, answers)
    assert code == 0, err
    servers = _servers(project)
    assert servers["docs"]["command"] == "new-docs"
    assert "permissions" not in servers["docs"]
    assert servers["zeta"] == {
        "command": "zeta-server",
        "permissions": {"executes": True},
    }
    text = (project / "ract.yaml").read_text(encoding="utf-8")
    for line in (
        "# project config\n",
        "mcp_servers:   # the servers\n",
        "    # keep this comment\n",
        "    zeta: {command: zeta-server, permissions: {executes: true}}\n",
        "\nlimits:\n  steps: 5\n",
    ):
        assert line in text
    assert "docs-server" not in text


def test_a_new_server_goes_into_the_existing_section(tmp_path: Path) -> None:
    project = _project(tmp_path, WITH_SERVER.replace("\n", "\r\n"))
    source = _editor_file(
        project / ".mcp.json", {"mcpServers": {"extra": _stdio("x", "-v")}}
    )
    before = (project / "ract.yaml").read_bytes()
    code, _out, err = _run(project, source, _Answers("n", "y"))
    assert code == 0, err
    after = (project / "ract.yaml").read_bytes()
    assert b"\n" not in after.replace(b"\r\n", b"")
    cut = before.index(b"\r\n\r\nlimits:")
    assert after.startswith(before[:cut])
    assert after.endswith(before[cut:])
    assert set(_servers(project)) == {"docs", "zeta", "extra"}


def test_a_section_that_cannot_be_edited_in_place_is_refused(
    tmp_path: Path,
) -> None:
    text = "mcp_servers: {docs: {command: d, permissions: {}}}\nlimits: {steps: 5}\n"
    project = _project(tmp_path, text)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"new": _stdio()}})
    code, _out, err = _run(project, source, _Answers("n", "y"))
    assert code == 1
    assert "reformat" in err
    assert (project / "ract.yaml").read_text(encoding="utf-8") == text


def test_a_config_with_a_key_given_twice_is_not_edited(tmp_path: Path) -> None:
    text = BASE + "limits:\n  steps: 9\n"
    project = _project(tmp_path, text)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"new": _stdio()}})
    code, _out, err = _run(project, source, _Answers("n", "y"))
    assert code == 1
    assert "twice" in err
    assert (project / "ract.yaml").read_text(encoding="utf-8") == text


def test_declining_the_write_writes_nothing(tmp_path: Path) -> None:
    project = _project(tmp_path)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"a": _stdio()}})
    before = (project / "ract.yaml").read_bytes()
    code, _out, err = _run(project, source, _Answers("y", "n"))
    assert code == 0
    assert "nothing written" in _words(err)
    assert (project / "ract.yaml").read_bytes() == before


def test_a_change_after_the_diff_is_not_overwritten(tmp_path: Path) -> None:
    project = _project(tmp_path)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"a": _stdio()}})
    config = project / "ract.yaml"

    class _Edits(_Answers):
        def __call__(self, prompt: str = "") -> str:
            if len(self.prompts) == 1:
                config.write_text(BASE + "extra: 1\n", encoding="utf-8")
            return super().__call__(prompt)

    code, _out, err = _run(project, source, _Edits("n", "y"))
    assert code == 1
    assert "changed" in err
    assert config.read_text(encoding="utf-8") == BASE + "extra: 1\n"


# ------------------------------------------------------------ after the write


def test_the_written_file_parses_and_the_server_is_untrusted(
    tmp_path: Path,
) -> None:
    from ract import trust
    from ract.extension_manifest import UNDECLARED, extension_states

    project = _project(tmp_path, WITH_SERVER)
    trust.trust(project)
    assert trust.is_trusted(project)
    source = _editor_file(
        project / ".cursor" / "mcp.json",
        {"mcpServers": {"bare": _stdio("bare-server")}},
    )

    code, _out, err = _run(project, source, _Answers("n", "y"))

    assert code == 0, err
    config, refusal = trust.load_repository_config(project)
    assert refusal is None
    assert config["mcp_servers"]["bare"]["command"] == "bare-server"
    assert not trust.is_trusted(project)
    items = {i.name: i for i in trust.trust_items(project) if i.kind == "mcp"}
    assert "bare" in items and not items["bare"].refused
    states = {s["name"]: s for s in extension_states(project)}
    assert states["bare"]["state"] == UNDECLARED
    assert "not started" in states["bare"]["refused"]
    words = _words(err)
    assert "ract trust" in words and "untrusted" in words
    assert "no permissions" in words


def test_a_confirmed_declaration_is_minimal_and_checked(tmp_path: Path) -> None:
    from ract.extension_manifest import check_mcp_server

    project = _project(tmp_path)
    source = _editor_file(
        project / ".mcp.json",
        {
            "mcpServers": {
                "local": _stdio("srv"),
                "remote": {"type": "sse", "url": "https://mcp.example.test/sse"},
            }
        },
    )
    code, _out, err = _run(project, source, _Answers("y", "y"))
    assert code == 0, err
    servers = _servers(project)
    assert servers["local"]["permissions"] == {"executes": True}
    assert servers["remote"]["transport"] == "sse"
    assert servers["remote"]["permissions"] == {"network": ["mcp.example.test"]}
    for raw in servers.values():
        spec, why = check_mcp_server(raw)
        assert why is None and spec is not None and spec.permissions is not None


def test_prose_fits_forty_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "40")
    project = _project(tmp_path)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"a": _stdio()}})
    _code, _out, err = _run(project, source, _Answers(), interactive=False)
    assert err
    for line in err.splitlines():
        assert len(line) <= 40, line


# ------------------------------------------------------------ second reading

SSE = "https://h.example/sse"
PLAIN_SECRETS: dict[str, dict[str, Any]] = {
    "pgpassword_long": _stdio("x", env={"PGPASSWORD": "Sup3rS3cretValue99"}),
    "db_password_short": _stdio("x", env={"DB_PASSWORD": "hunter2pw"}),
    "api_key_dollar": _stdio("x", env={"API_KEY": "$ecretValue1234567"}),
    "api_key_space": _stdio("x", env={"API_KEY": "abcd efgh ijkl mnop 1234"}),
    "api_key_example": _stdio("x", env={"API_KEY": "example-9f8e7d6c5b4a39281706"}),
    "hdr_authorization_token": {
        "type": "sse",
        "url": SSE,
        "headers": {"Authorization": "Token 9f8e7d6c5b4a39281706aa"},
    },
    "hdr_bearer_short": {
        "type": "sse",
        "url": SSE,
        "headers": {"authorization": "Bearer abc123def456"},
    },
    "hdr_proxy_authorization": {
        "type": "sse",
        "url": SSE,
        "headers": {"Proxy-Authorization": "Basic dXNlcg=="},
    },
    "hdr_xapikey_short": {
        "type": "sse",
        "url": SSE,
        "headers": {"X-API-KEY": "abc123def4"},
    },
    "hdr_cookie": {
        "type": "sse",
        "url": SSE,
        "headers": {"Cookie": "session=9f8e7d6c5b4a39281706aa"},
    },
    "url_userinfo": {"type": "sse", "url": "https://user:pass@h.example/sse"},
    "url_user_only": {
        "type": "sse",
        "url": "https://9f8e7d6c5b4a39281706aa@h.example/sse",
    },
    "url_query_sig": {
        "type": "sse",
        "url": "https://h.example/sse?sig=9f8e7d6c5b4a39281706aa",
    },
    "url_query_apikey_short": {
        "type": "sse",
        "url": "https://h.example/sse?api_key=abc123",
    },
    "args_split": _stdio("x", "--api-key", "9f8e7d6c5b4a39281706aa"),
    "args_short_opt": _stdio("x", "-p", "Sup3rS3cretValue99"),
    "args_pass_short": _stdio("x", "--password", "hunter2"),
    "args_pass_equals": _stdio("x", "--password=hunter2"),
    "args_userinfo_noscheme": _stdio("x", "--dsn", "user:Sup3rS3cret@db:5432"),
    "args_header_split": _stdio(
        "x", "--header", "Authorization", "Token 9f8e7d6c5b4a39281706aa"
    ),
    "args_header_joined": _stdio(
        "x", "--header", "Authorization: Token 9f8e7d6c5b4a39281706aa"
    ),
    "args_concat": _stdio("x", "--token=9f8e7d6c5b", "4a39281706aa"),
    "args_split_token": _stdio("x", "ghp_A1b2C3d4E5A1b2C3", "d4E5A1b2C3d4E5A1b2C3"),
    "args_secret_after_positional": _stdio("x", "serve", "--token", "abcdefghijklmnop"),
    "args_token_dashvalue": _stdio("x", "--token", "-9f8e7d6c5b4a39281706aa"),
    "cwd": _stdio("x", cwd="C:/u/ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaa"),
}


@pytest.mark.parametrize("case", sorted(PLAIN_SECRETS))
def test_a_plain_credential_is_refused_by_name_or_pattern(case: str) -> None:
    from ract.mcp_import import map_entry

    entry = map_entry("s", PLAIN_SECRETS[case])
    assert entry.mapping is None, case
    assert "secret" in entry.reason
    for value in ("Sup3r", "hunter2", "9f8e7d6c5b", "abc123", "ghp_"):
        assert value not in entry.reason


def test_an_env_secret_by_name_says_to_use_a_reference() -> None:
    from ract.mcp_import import map_entry

    entry = map_entry("s", PLAIN_SECRETS["pgpassword_long"])
    assert "${PGPASSWORD}" in entry.reason


@pytest.mark.parametrize(
    "entry",
    [
        _stdio("x", "--port", "8080", env={"LOG_LEVEL": "debug"}),
        {"type": "sse", "url": SSE, "headers": {"Accept": "text/event-stream"}},
        _stdio("x", env={"GITHUB_TOKEN": "${GITHUB_TOKEN}"}),
    ],
)
def test_ordinary_values_still_import(entry: dict[str, Any]) -> None:
    from ract.mcp_import import map_entry

    assert map_entry("s", entry).mapping is not None


def test_the_diff_redacts_secrets_already_in_ract_yaml(tmp_path: Path) -> None:
    text = (
        "mcp_servers:\n"
        "  docs:\n"
        "    command: docs\n"
        "    env:\n"
        f"      OPENAI_API_KEY: {OPENAI_KEY}\n"
        "    permissions: {executes: true}\n"
    )
    project = _project(tmp_path, text)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"docs": _stdio()}})
    code, out, err = _run(project, source, _Answers(), interactive=False)
    assert code == 1
    assert "OPENAI_API_KEY" in out
    assert OPENAI_KEY not in out + err
    assert "[redacted]" in out


def test_a_server_name_with_a_trailing_newline_is_refused() -> None:
    from ract.extension_manifest import read_mcp_servers
    from ract.mcp_import import map_entry

    assert map_entry("evil\n", {"command": "x"}).mapping is None
    rows = read_mcp_servers(
        {"mcp_servers": {"evil\n": {"command": "x", "permissions": {}}}}
    )
    assert rows[0][2] is None and "plain name" in str(rows[0][3])
    assert "\n" not in rows[0][0]


def test_env_and_declared_names_with_a_trailing_newline_are_refused() -> None:
    from ract.extension_manifest import env_name_refusal, parse_permissions

    assert env_name_refusal("TOKEN_NAME\n") is not None
    declared, why = parse_permissions({"read": ["src\n"]}, kind="server")
    assert declared is None and why


def test_a_project_reached_through_a_link_cannot_let_a_file_escape(
    tmp_path: Path,
) -> None:
    real = tmp_path / "realproj"
    real.mkdir()
    (real / "ract.yaml").write_text(BASE, encoding="utf-8")
    outside = tmp_path / "outside"
    _editor_file(outside / "mcp.json", {"mcpServers": {"z": _stdio()}})
    via = tmp_path / "jproj"
    _link_folder(via, real)
    _link_folder(real / ".vscode", outside)
    code, _out, err = _run(via, via / ".vscode" / "mcp.json", _Answers("n", "y"))
    assert code == 1
    assert "link" in err
    assert (real / "ract.yaml").read_text(encoding="utf-8") == BASE


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("mcp-local", None),
        ("file:///C:/x", None),
        ("https:///sse", None),
        ("ftp://h.example/sse", None),
        ("http://[::1]:9/sse", "::1"),
        ("HTTPS://Evil.Example:443/sse", "evil.example"),
    ],
)
def test_an_sse_address_must_be_http_or_https_with_a_host(
    url: str, host: str | None
) -> None:
    from ract.mcp_import import map_entry

    entry = map_entry("s", {"type": "sse", "url": url})
    if host is None:
        assert entry.mapping is None
        assert "http" in entry.reason
    else:
        assert entry.mapping is not None
        assert entry.declaration == {"network": [host]}


def test_the_final_text_is_shown_before_the_write_question(tmp_path: Path) -> None:
    import io

    from ract.mcp_import import run_import

    project = _project(tmp_path)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"a": _stdio()}})
    out, err = io.StringIO(), io.StringIO()
    seen: dict[str, str] = {}
    answers = iter(["y", "y"])

    def ask(prompt: str = "") -> str:
        if "Write" in prompt:
            seen["out"] = out.getvalue()
        return next(answers)

    code = run_import(
        project / "ract.yaml",
        source,
        interactive=True,
        ask=ask,
        out=out,
        err=err,
    )
    assert code == 0
    written = (project / "ract.yaml").read_text(encoding="utf-8")
    new = written[len(BASE) :]
    shown = seen["out"]
    final = shown[shown.rindex("permissions:") - 200 :]
    for line in new.splitlines():
        if line.strip():
            assert line in final, line


def test_the_untrusted_note_names_what_runs_them(tmp_path: Path) -> None:
    project = _project(tmp_path)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"a": _stdio()}})
    code, _out, err = _run(project, source, _Answers("y", "y"))
    assert code == 0
    words = _words(err)
    assert "--trust-project" in words and "asks" in words


# ------------------------------------------------------------ third reading


def test_the_diff_masks_an_existing_value_by_its_name(tmp_path: Path) -> None:
    text = (
        "mcp_servers:\n"
        "  a:\n"
        "    command: old\n"
        "    env:\n"
        '      PGPASSWORD: "Sup3rS3cretValue99"\n'
        "      Cookie: plainvalue\n"
        "      LOG_LEVEL: debug\n"
    )
    project = _project(tmp_path, text)
    source = _editor_file(project / ".mcp.json", {"mcpServers": {"a": _stdio()}})
    _code, out, err = _run(project, source, _Answers(), interactive=False)
    assert "PGPASSWORD" in out and "Cookie" in out
    assert "Sup3rS3cretValue99" not in out + err
    assert "plainvalue" not in out + err
    assert "debug" in out


@pytest.mark.parametrize(
    "entry",
    [
        _stdio("mysql", "-pHunter2Secretx"),
        _stdio("x", "-HAuthorization: Token abcdefghij"),
        _stdio("x", "-HCookie: abcdefghij"),
        {
            "type": "sse",
            "url": SSE,
            "headers": {"\u0410uthorization": "Token abcdefghij"},
        },
        {"type": "sse", "url": SSE + "#access_token=abcdefghij"},
        _stdio("x", env={"PGOPTS": "password=hunter2"}),
        _stdio("x", env={"DATABASE_DSN": "host=db user=u password=hunter2"}),
        _stdio("x", "Server=db;User Id=u;Password=hunter2;"),
        {
            "type": "sse",
            "url": SSE,
            "headers": {"X-Client": "id=7; session=hunter2"},
        },
    ],
)
def test_the_slips_of_the_second_reading_are_refused(entry: dict[str, Any]) -> None:
    from ract.mcp_import import map_entry

    refused = map_entry("s", entry)
    assert refused.mapping is None
    assert "hunter2" not in refused.reason.lower()
    assert "abcdefghij" not in refused.reason


@pytest.mark.parametrize(
    "entry",
    [
        _stdio("x", env={"TOKENIZERS_PARALLELISM": "false"}),
        _stdio("x", env={"GIT_AUTHOR_NAME": "Lu"}),
        _stdio("x", env={"SESSION_DIR": "/tmp/s"}),
        _stdio("x", "--key-file", "/home/u/k.pem"),
        _stdio("docker", "run", "-p", "8080:80", "img"),
        _stdio("x", "-p8080"),
    ],
)
def test_names_that_only_mention_a_secret_word_import(entry: dict[str, Any]) -> None:
    from ract.mcp_import import map_entry

    assert map_entry("s", entry).mapping is not None


@pytest.mark.parametrize(
    "name", ["PGPASSWORD", "DB_PASSWORD", "API_KEY", "AUTH_TOKEN", "SESSION_SECRET"]
)
def test_the_name_rule_still_refuses_credential_names(name: str) -> None:
    from ract.mcp_import import map_entry, secret_name

    assert secret_name(name)
    assert map_entry("s", _stdio("x", env={name: "plainvalue"})).mapping is None
