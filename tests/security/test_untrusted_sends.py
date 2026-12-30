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
from typing import Any

import pytest
import yaml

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
    return state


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
    """Every top-level verb ``ract.cli.main`` dispatches on."""
    tree = ast.parse((ROOT / "src" / "ract" / "cli.py").read_text(encoding="utf-8"))
    main = next(
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "main"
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


def _strip_optional(usage: str) -> str:
    previous = None
    while previous != usage:
        previous = usage
        usage = re.sub(r"\[[^\[\]]*\]", " ", usage)
    return usage


def _optional_positionals(prog_words: int, help_text: str) -> list[str]:
    """Values for the optional positionals (``[query]``) a usage line names."""
    usage = " ".join(_usage(help_text).split()[1 + prog_words :])
    names = re.findall(r"\[([a-z][a-z_]*)\]", usage)
    return ["README.md" if "file" in n or "path" in n else "x" for n in names]


def _switches(help_text: str) -> list[str]:
    """The optional on/off flags (``[--check-providers]``) a usage line names."""
    return sorted(set(re.findall(r"\[(--[a-z][a-z0-9-]*)\]", _usage(help_text))))


def _filled(prog_words: int, help_text: str) -> list[str]:
    """Values for the required arguments a usage line names."""
    words = _strip_optional(_usage(help_text)).split()[1 + prog_words :]
    args: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        if (
            word.startswith("--")
            and index + 1 < len(words)
            and words[index + 1].isupper()
        ):
            value = (
                "README.md"
                if "FILE" in words[index + 1] or "PATH" in words[index + 1]
                else "x"
            )
            args += [word, value]
            index += 2
            continue
        if word.startswith("{") or word.startswith("-") or word in {"...", "|"}:
            index += 1
            continue
        args.append(
            "README.md" if "file" in word.lower() or "path" in word.lower() else "x"
        )
        index += 1
    if "--config" in help_text and "--config" not in args:
        args += ["--config", "ract.yaml"]
    return args


def _choices(help_text: str) -> list[str]:
    """The subcommands: braces in the usage, or the list under an ACTION metavar."""
    match = re.search(r"\{([a-z0-9_,-]+)\}", _usage(help_text))
    if match:
        return match.group(1).split(",")
    names: list[str] = []
    in_positionals = False
    for line in help_text.splitlines():
        if line.strip().lower().startswith("positional arguments"):
            in_positionals = True
            continue
        if in_positionals and line and not line.startswith(" "):
            break
        listed = re.match(r"^ {4}([a-z][a-z0-9-]*)(\s{2,}\S|$)", line)
        if in_positionals and listed:
            names.append(listed.group(1))
    return names


def _invocations(
    ws: Path, env: dict[str, str], pool: ThreadPoolExecutor
) -> list[list[str]]:
    def help_of(*words: str) -> str:
        result = _run(ws, env, *words, "--help", timeout=120)
        return result.stdout + result.stderr

    verbs = [v for v in _verbs() if v not in _NOT_SWEPT]
    helps = dict(zip(verbs, pool.map(help_of, verbs), strict=True))
    shapes: list[list[str]] = []
    pairs = [(v, c) for v in verbs for c in _choices(helps[v])]
    sub_helps = dict(
        zip(pairs, pool.map(lambda pair: help_of(*pair), pairs), strict=True)
    )

    def with_switches(words: list[str], prog_words: int, text: str) -> None:
        base = [
            *words,
            *_filled(prog_words, text),
            *_optional_positionals(prog_words, text),
        ]
        shapes.append(base)
        # Each optional flag once, so a path behind a flag (--check-providers) runs.
        shapes.extend(
            [*base, switch] for switch in _switches(text) if switch != "--help"
        )

    for verb in verbs:
        shapes.append([verb])
        if not _choices(helps[verb]):
            with_switches([verb], 2, helps[verb])
    for (verb, choice), text in sub_helps.items():
        with_switches([verb, choice], 3, text)
    return shapes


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
                return shape, f"exit {result.returncode}"
            except subprocess.TimeoutExpired:
                return shape, "timed out"

        outcomes = list(pool.map(one, shapes))

    ran = sorted(p.name for p in markers.iterdir())
    seen = [f"{r['method']} {r['path']}" for r in host.seen]  # type: ignore[attr-defined]
    log = _guard_log(env)
    assert ran == [] and seen == [] and log == [], {
        "markers": ran,
        "host saw": seen,
        "guard": log,
        "outcomes": outcomes,
    }
