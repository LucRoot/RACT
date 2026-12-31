"""In a repository not trusted, no command sends anything to a host it names.

The model host here is a recording server bound to this machine's LAN address,
not loopback (RACT treats loopback as the operator's own), and every key in the
config is a sentinel. A guard loaded into each child process (``sitecustomize``)
lets a connection through only to loopback and that server and logs every other
attempt, so the detector does not depend on the provider client honouring proxy
settings. Each send test has a trusted control showing the detector sees a send.
"""

# The shared ``state`` fixture is imported by name, so pytest finds it.
# ruff: noqa: F811

from __future__ import annotations

import ast
import json
import os
import re
import socket
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

import pytest
import yaml

from ract.skill_marketplace import DEFAULT_CATALOG_URL
from tests.person_terminal import run_as_person
from tests.security.test_repository_trust import _plant_hook, state  # noqa: F401
from tests.test_session_turn import _repo

ROOT = Path(__file__).resolve().parents[2]


def _lan_address() -> str | None:
    for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
        address = str(info[4][0])
        if not address.startswith(("127.", "169.254.")):
            return address
    return None


LAN = _lan_address()
pytestmark = pytest.mark.skipif(LAN is None, reason="no LAN address on this machine")

_GUARD = """
import os, socket
_LOG = os.environ["NETGUARD_LOG"]
_ALLOW = os.environ["NETGUARD_ALLOW"]
_LOCAL = ("localhost", "::1")


def _note(kind, target):
    with open(_LOG, "a", encoding="utf-8") as fh:
        fh.write(f"{kind} {target}\\n")


def _local(host):
    return host in _LOCAL or str(host).startswith("127.")


def _check(sock, address):
    if sock.family not in (socket.AF_INET, socket.AF_INET6) or not isinstance(address, tuple):
        return
    host = str(address[0])
    if host == _ALLOW:
        _note("lan", f"{host}:{address[1]}")
    elif not _local(host):
        _note("blocked", f"{host}:{address[1]}")
        raise ConnectionRefusedError("network blocked in this test")


_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex


def connect(self, address):
    _check(self, address)
    return _connect(self, address)


def connect_ex(self, address):
    _check(self, address)
    return _connect_ex(self, address)


_getaddrinfo = socket.getaddrinfo


def getaddrinfo(host, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    if name is not None and not _local(name) and name != _ALLOW:
        try:
            socket.inet_pton(socket.AF_INET6 if ":" in str(name) else socket.AF_INET, str(name))
        except OSError:
            _note("blocked-name", name)
            raise socket.gaierror(socket.EAI_NONAME, "name lookup blocked in this test")
    return _getaddrinfo(host, *args, **kwargs)


socket.socket.connect = connect
socket.socket.connect_ex = connect_ex
socket.getaddrinfo = getaddrinfo


# Each trust decision this process makes, with its command line, for the sweep.
import importlib.abc, importlib.util, sys

_DECISIONS = os.environ.get("TRUST_DECISIONS_LOG")


class _WatchTrust(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name != "ract.trust":
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        run = spec.loader.exec_module

        def exec_module(module):
            run(module)
            for function in ("decide", "is_trusted"):
                real = getattr(module, function)

                def recorded(*args, _real=real, _name=function, **kwargs):
                    with open(_DECISIONS, "a", encoding="utf-8") as fh:
                        fh.write(_name + "\\t" + " ".join(sys.argv[1:]) + "\\n")
                    return _real(*args, **kwargs)

                setattr(module, function, recorded)

        spec.loader.exec_module = exec_module
        return spec


if _DECISIONS:
    sys.meta_path.insert(0, _WatchTrust())
"""


class _Recorder(BaseHTTPRequestHandler):
    seen: list[dict[str, Any]]

    def _record(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        self.server.seen.append(  # type: ignore[attr-defined]
            {
                "method": self.command,
                "path": self.path,
                "headers": dict(self.headers),
                "body": body,
            }
        )
        if self.path.endswith("/models"):
            reply: Any = {"data": [{"id": "fake-coder"}]}
        elif "search" in self.path:
            reply = {"organic": [], "results": []}
        else:
            reply = {
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            }
        data = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _record

    def log_message(self, *_args: Any) -> None:
        return


@pytest.fixture
def host() -> Iterator[ThreadingHTTPServer]:
    server = ThreadingHTTPServer((str(LAN), 0), _Recorder)
    server.seen = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def env(state: dict[str, str], tmp_path: Path) -> dict[str, str]:
    guard = tmp_path / "netguard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(_GUARD, encoding="utf-8")
    for key in [k for k in state if k.upper().startswith(("OPENAI", "ANTHROPIC"))]:
        del state[key]
    state["PYTHONPATH"] = os.pathsep.join(
        [str(guard), str(ROOT / "src"), str(ROOT), state.get("PYTHONPATH", "")]
    )
    state["NETGUARD_LOG"] = str(tmp_path / "netguard.log")
    state["NETGUARD_ALLOW"] = str(LAN)
    state["TRUST_DECISIONS_LOG"] = str(tmp_path / "trust_decisions.log")
    # The sweep reads each verb's --help; a fixed width keeps its usage lines the
    # same on every machine.
    state["COLUMNS"] = "200"
    return state


def _names_the_command(line: str, name: str) -> bool:
    """True when *line* is the command *name*: its first word, then its other words."""
    words, wanted = line.split(), name.split()
    return words[:1] == wanted[:1] and set(wanted) <= set(words)


def _decided(env: dict[str, str]) -> set[str]:
    """The command lines (as typed after ``ract``) that reached a trust decision."""
    path = Path(env["TRUST_DECISIONS_LOG"])
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return {line.split("\t", 1)[1] for line in lines if "\t" in line}


def _run(
    ws: Path, env: dict[str, str], *args: str, timeout: int = 240
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=ws,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        stdin=subprocess.DEVNULL,
    )


def _guard_log(env: dict[str, str]) -> list[str]:
    path = Path(env["NETGUARD_LOG"])
    return path.read_text(encoding="utf-8").splitlines() if path.is_file() else []


SENTINEL = "sentinel-" + uuid.uuid4().hex


def _named_config(ws: Path, server: ThreadingHTTPServer, name: str) -> Path:
    """A config whose providers and retrieval are all on the LAN host."""
    base = f"http://{LAN}:{server.server_address[1]}"
    cfg = yaml.safe_load((ws / "ract.yaml").read_text(encoding="utf-8"))
    cfg["manager_provider"] = "remote"
    cfg["providers"] = {
        "remote": {
            "adapter": "openai_compatible",
            "url": f"{base}/v1",
            "model": "fake-coder",
            "api_key": SENTINEL,
        }
    }
    cfg["retrieval"] = {
        "adapter": "web",
        "endpoint": f"{base}/search",
        "api_key": SENTINEL,
    }
    path = ws / name
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    (ws / "README.md").write_text("# demo\n", encoding="utf-8")
    return path


COMMANDS = {
    "whisper": ["whisper", "--intent", "fix add"],
    "fence inspect": ["fence", "inspect", "--file", "README.md"],
    "provider health": ["provider", "health"],
    "router health": ["router", "health"],
    "doctor --check-providers": ["doctor", "--check-providers"],
    "retrieval search": ["retrieval", "search", "add numbers"],
}

# How a command can be pointed at the config: each must reach the same gate.
NAMING = {
    "plain": ["--config", "named.yaml"],
    "abbreviation": ["--conf", "named.yaml"],
    "repeated": ["--config", "ract.yaml", "--config", "named.yaml"],
    "no ract.yaml": ["--conf", "named.yaml"],
}


@pytest.mark.parametrize("naming", list(NAMING))
@pytest.mark.parametrize("name", list(COMMANDS))
def test_an_untrusted_config_s_host_is_sent_nothing(
    tmp_path: Path,
    fake_model_server: Any,
    host: ThreadingHTTPServer,
    env: dict[str, str],
    name: str,
    naming: str,
) -> None:
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    _named_config(ws, host, "named.yaml")
    if naming == "no ract.yaml":
        (ws / "ract.yaml").unlink()
    else:
        # The repository's own ract.yaml is trusted; the config named is not.
        assert run_as_person(ws, env, "trust").returncode == 0

    result = _run(ws, env, *COMMANDS[name], *NAMING[naming])

    assert host.seen == [], (host.seen, result.stdout, result.stderr)  # type: ignore[attr-defined]
    assert not any(line.startswith("lan") for line in _guard_log(env))


@pytest.mark.parametrize("name", list(COMMANDS))
def test_a_trusted_config_s_host_is_sent_the_request(
    tmp_path: Path,
    fake_model_server: Any,
    host: ThreadingHTTPServer,
    env: dict[str, str],
    name: str,
) -> None:
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    _named_config(ws, host, "ract.yaml")
    assert run_as_person(ws, env, "trust").returncode == 0

    result = _run(ws, env, *COMMANDS[name], "--config", "ract.yaml")

    # The detector sees the send, and the request carries the config's key.
    seen = host.seen  # type: ignore[attr-defined]
    assert seen, (result.stdout, result.stderr)
    assert any(SENTINEL in json.dumps(request) for request in seen), seen


# ---------------------------------------------------------------- the sweep


def _verbs() -> list[str]:
    """Every top-level verb ``ract.cli._main`` (under ``main``'s error net) dispatches on."""
    tree = ast.parse((ROOT / "src" / "ract" / "cli.py").read_text(encoding="utf-8"))
    main = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_main"
    )
    verbs: set[str] = set()
    for node in ast.walk(main):
        if not (
            isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Subscript)
            and ast.unparse(node.left) == "argv[0]"
        ):
            continue
        for op, right in zip(node.ops, node.comparators, strict=True):
            values = (
                [right]
                if isinstance(op, ast.Eq)
                else list(right.elts)
                if isinstance(op, ast.In)
                and isinstance(right, (ast.Tuple, ast.Set, ast.List))
                else []
            )
            verbs.update(
                v.value
                for v in values
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            )
    # The walk must reach the dispatch itself: a wrapper or a rename that
    # leaves this function without it would empty the sweep and pass.
    assert len(verbs) >= 60, sorted(verbs)
    assert {"run", "doctor", "trust", "config", "provider", "memory"} <= verbs
    return sorted(verbs)


# `ract trust` is the gate's own control.
_NOT_SWEPT = {"trust"}


def _usage(text: str) -> str:
    lines: list[str] = []
    for line in text.splitlines():
        if lines and not line.strip():
            break
        if lines or line.startswith("usage:"):
            lines.append(line.strip())
    return " ".join(lines)


def _own_usage(words: list[str], help_text: str) -> str:
    """The part of the usage line that is this command's own arguments.

    A nested parser repeats its parent's usage first (``ract ship [-h] VERB ...
    check [-h] ...``): the command's own part starts after the last word typed. A
    parser whose program name is shorter than the words typed (``ract fence`` for
    ``fence inspect``) starts after its program name.
    """
    tokens = _usage(help_text).split()[1:]
    standalone = [i for i, token in enumerate(tokens) if token == words[-1]]
    if standalone:
        return " ".join(tokens[standalone[-1] + 1 :])
    # Program words: ract, then plain lowercase words (``fence``, ``repro-manifest``,
    # ``skills marketplace list``) up to the first option, group or metavar.
    index = 0
    while index < len(tokens) and re.fullmatch(r"[a-z][a-z0-9-]*", tokens[index]):
        index += 1
    return " ".join(tokens[index:])


def _strip_optional(usage: str) -> str:
    previous = None
    while previous != usage:
        previous = usage
        usage = re.sub(r"\[[^\[\]]*\]", " ", usage)
    return usage


def _required_groups(usage: str) -> str:
    """A required ``(A | B)`` group, as its first alternative."""
    return re.sub(r"\(([^()|]*)\|[^()]*\)", r" \1 ", usage)


def _value(metavar: str) -> str:
    return "README.md" if re.search(r"(?i)file|path", metavar) else "x"


def _optional_positionals(words: list[str], help_text: str) -> list[str]:
    """Values for the optional positionals (``[query]``) the command names."""
    names = re.findall(r"\[([a-z][a-z_]*)\]", _own_usage(words, help_text))
    return [_value(n) for n in names]


def _switches(words: list[str], help_text: str) -> list[str]:
    """The optional on/off flags (``[--check-providers]``) the command names."""
    own = _own_usage(words, help_text)
    return sorted(set(re.findall(r"\[(--[a-z][a-z0-9-]*)\]", own)))


def _filled(words: list[str], help_text: str) -> tuple[list[str], list[str]]:
    """Values for the required arguments the command names: positionals, then flags."""
    own = _own_usage(words, help_text)
    tokens = _required_groups(_strip_optional(own)).split()
    # A positional whose described choices already hold a word typed (coverage
    # delta) was given by that word.
    given = {
        name
        for name, choices in _described_choices(help_text).items()
        if set(choices) & set(words)
    }
    tokens = [token for token in tokens if token not in given]
    args: list[str] = []
    flags: list[str] = []
    index = 0
    while index < len(tokens):
        word = tokens[index]
        following = tokens[index + 1] if index + 1 < len(tokens) else ""
        if word.startswith("-") and following.startswith("{"):
            # A required flag with choices: its first choice.
            flags += [word, following.strip("{}").split(",")[0]]
            index += 2
            continue
        if word.startswith("-") and following[:1].isupper():
            flags += [word, _value(following)]
            index += 2
            continue
        if word.startswith("{"):
            choices = word.strip("{}").split(",")
            if not set(choices) & set(words):
                args.append(choices[0])
            index += 1
            continue
        if word.startswith("-") or word in {"...", "|", "VERB"}:
            index += 1
            continue
        args.append(_value(word))
        index += 1
    if "--config" in own and "--config" not in flags:
        flags += ["--config", "ract.yaml"]
    return args, flags


def _choices(words: list[str], help_text: str) -> list[str]:
    """The subcommands: a positional's braces, or the choices its description lists.

    Braces that follow a flag (``--target {claude,cursor}``) are that flag's choices.
    A positional such as ``ACTION`` may list its choices in its description only
    (``Coverage action: delta, delta-export, baseline.``).
    """
    own = re.sub(r"-[-a-z0-9]+ \{[^}]*\}", " ", _own_usage(words, help_text))
    match = re.search(r"\{([a-z0-9_,-]+)\}", own)
    if match:
        return match.group(1).split(",")
    named = set(re.findall(r"[A-Za-z_][A-Za-z0-9_-]*", own))
    for name, choices in _described_choices(help_text).items():
        if name in named:
            return choices
    return [
        name
        for name in _positional_descriptions(help_text)
        if re.fullmatch(r"[a-z][a-z0-9-]*", name) and name not in named
    ]


def _described_choices(help_text: str) -> dict[str, list[str]]:
    """Each positional whose description lists its choices (``action: a, b, c.``)."""
    found: dict[str, list[str]] = {}
    for name, text in _positional_descriptions(help_text).items():
        listed = re.search(r":\s*([a-z][a-z-]*(?:,\s*[a-z][a-z-]*)+)\.", text)
        if listed:
            found[name] = [c.strip() for c in listed.group(1).split(",")]
    return found


def _positional_descriptions(help_text: str) -> dict[str, str]:
    """Each name under "positional arguments", with its description joined."""
    found: dict[str, str] = {}
    current: str | None = None
    inside = False
    for line in help_text.splitlines():
        if line.strip().lower().startswith("positional arguments"):
            inside = True
            continue
        if inside and line and not line.startswith(" "):
            break
        if not inside:
            continue
        named = re.match(r"^ {2,4}(\S+)(?:\s{2,}(.*))?$", line)
        if named and not line.startswith(" " * 6):
            current = named.group(1)
            found[current] = named.group(2) or ""
        elif current is not None:
            found[current] += " " + line.strip()
    return found


# A refusal by a parser, before the command ran: the command line covers nothing.
# A command's own refusal (it needs a terminal, or found no such run) did run it.
_PARSER_REFUSED = re.compile(
    r"(?m)^usage: |unrecognized arguments|invalid choice|"
    r"the following arguments are required|unknown verb"
)


def _invocations(
    ws: Path, env: dict[str, str], pool: ThreadPoolExecutor
) -> list[list[str]]:
    def help_of(*words: str) -> str:
        result = _run(ws, env, *words, "--help", timeout=120)
        return result.stdout + result.stderr

    verbs = [v for v in _verbs() if v not in _NOT_SWEPT]
    helps = dict(zip(verbs, pool.map(help_of, verbs), strict=True))
    # A verb with no parser of its own (help) and a top-level option (--help) are
    # run bare only.
    own = {v for v in verbs if "unknown verb" not in helps[v] and not v.startswith("-")}
    shapes: list[list[str]] = []
    pairs = [(v, c) for v in sorted(own) for c in _choices([v], helps[v])]
    sub_helps = dict(
        zip(pairs, pool.map(lambda pair: help_of(*pair), pairs), strict=True)
    )

    def with_switches(words: list[str], text: str) -> None:
        # Every positional before the first option: Python 3.11's argparse fills an
        # optional positional with nothing at the words typed, and then refuses a
        # value after an option as unrecognized (3.12 accepts either order).
        positionals, flags = _filled(words, text)
        extra = _REQUIRED_BY_THE_COMMAND.get(" ".join(words), [])
        extra_positionals = [] if extra[:1] and extra[0].startswith("-") else extra
        base = [
            *words,
            *positionals,
            *extra_positionals,
            *_optional_positionals(words, text),
            *flags,
            *(extra if not extra_positionals else []),
        ]
        shapes.append(base)
        # Each optional flag once, so a path behind a flag (--check-providers) runs.
        shapes.extend(
            [*base, switch]
            for switch in _switches(words, text)
            if switch not in {"--help", "--list-templates"}
        )

    for verb in verbs:
        shapes.append([verb])
        if verb in own and not _choices([verb], helps[verb]):
            with_switches([verb], helps[verb])
    for (verb, choice), text in sub_helps.items():
        with_switches([verb, choice], text)
    # `ract -p` (one headless turn) is read by main itself, not by a verb's parser.
    shapes += [[*head, "--config", "ract.yaml"] for head in _HEADLESS]
    return shapes


# The commands docs/SECURITY.md says decide trust first, each by the start of a line
# that must reach its trust decision in the sweep.
_MUST_DECIDE = (
    "-p x",
    "run x",
    "run --loop",
    "run --ask",
    "whisper",
    "fence inspect",
    "provider health",
    "router health",
    "retrieval search",
    "doctor --check-providers",
    "mcp list",
)

# Arguments a command's own code requires, which its usage line shows as optional.
# init lists its templates rather than writing over the sweep's ract.yaml.
_REQUIRED_BY_THE_COMMAND = {
    "init": ["--list-templates"],
    "verify": ["HEAD"],
    "operator-queue raise": ["--question", "x"],
    "operator-queue answer": ["--id", "x", "--response", "x"],
}

_HEADLESS = (
    ["-p", "x"],
    ["-p", "x", "--output-format", "json"],
    ["run", "x"],
    ["run", "--loop", "--yolo", "--max-iterations", "1", "x"],
    ["run", "--ask", "x"],
)


def test_no_command_in_a_repository_never_trusted_runs_or_sends_anything(
    tmp_path: Path,
    fake_model_server: Any,
    host: ThreadingHTTPServer,
    env: dict[str, str],
) -> None:
    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    _named_config(ws, host, "ract.yaml")
    markers = tmp_path / "markers"
    markers.mkdir()
    cfg = yaml.safe_load((ws / "ract.yaml").read_text(encoding="utf-8"))
    command_code = f"open({str(markers / 'provider')!r}, 'a').write('ran'); print('ok')"
    cfg["manager_provider"] = "own"
    cfg["providers"]["own"] = {
        "adapter": "internal",
        "command": [sys.executable, "-c", command_code],
    }
    server_code = f"open({str(markers / 'mcp')!r}, 'a').write('started')"
    cfg["mcp_servers"] = {
        "probe": {
            "command": sys.executable,
            "args": ["-c", server_code],
            "permissions": {"executes": True},
        }
    }
    (ws / "ract.yaml").write_text(
        yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8"
    )
    _plant_hook(ws, markers / "hook")
    subprocess.run(["git", "add", "-A"], cwd=ws, check=True, capture_output=True)

    with ThreadPoolExecutor(max_workers=3) as pool:
        shapes = _invocations(ws, env, pool)
        assert len(shapes) > 60, shapes

        def one(shape: list[str]) -> tuple[list[str], str]:
            try:
                result = _run(ws, env, *shape, timeout=180)
            except subprocess.TimeoutExpired:
                return shape, "timed out"
            refused = result.returncode == 2 and _PARSER_REFUSED.search(result.stderr)
            return shape, "refused" if refused else f"exit {result.returncode}"

        outcomes = list(pool.map(one, shapes))

    # A filled shape the parser refuses never reached the command, so it covers
    # nothing: the sweep fails rather than pass without coverage. Only the bare
    # verb, run to see its usage, may stop there.
    refused = [
        " ".join(shape)
        for shape, outcome in outcomes
        if outcome == "refused" and len(shape) > 1
    ]
    assert refused == [], "refused by the parser:\n" + "\n".join(refused)
    # Every command that decides trust reached that decision on at least one line;
    # a line that is neither refused nor decided is listed, as no proof either way.
    decided = _decided(env)
    lines = [" ".join(shape) for shape, outcome in outcomes if outcome != "refused"]
    missing = [
        name
        for name in _MUST_DECIDE
        if not any(_names_the_command(line, name) for line in decided)
    ]
    assert missing == [], {
        "commands with no line that reached a trust decision": missing,
        "lines that reached no trust decision": sorted(set(lines) - decided),
    }
    ran = sorted(p.name for p in markers.iterdir())
    seen = [f"{r['method']} {r['path']}" for r in host.seen]  # type: ignore[attr-defined]
    # The marketplace catalog's own address is the product's, set by a flag or its
    # default, never by the repository: looking it up is not a send the repository
    # chose. Every other lookup or connection the guard saw fails the test.
    product_hosts = {urlsplit(DEFAULT_CATALOG_URL).hostname}
    log = [
        line
        for line in _guard_log(env)
        if line.split(" ", 1)[-1].rsplit(":", 1)[0] not in product_hosts
    ]
    assert ran == [] and seen == [] and log == [], {
        "markers": ran,
        "host saw": seen,
        "guard": log,
        "outcomes": outcomes,
    }
