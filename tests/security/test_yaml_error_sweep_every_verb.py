"""Every verb, run on a ract.yaml whose api_key line does not parse, keeps the key.

The key here is written as a tag (``!<key>``), an alias (``*<key>``) and a tagged
value its converter refuses (``!!int <key>``): PyYAML's own error words quote
the first two, and the converter's error quotes the third. None has a shape the
redaction knows. Each verb runs with the broken config and a temporary profile;
its stdout, its stderr and every file left under the project and the profile
are searched for the key.
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SENTINEL = "SENTINELKEYsweep4d2a8b"
CONFIG = (
    "project:\n  name: demo\n"
    "manager_provider: m\n"
    "providers:\n  m:\n    adapter: openai_compatible\n"
    "    base_url: http://127.0.0.1:9/v1\n"
    "{line}"
    "    model: x\n"
)
SHAPES = {
    "tag": f"    api_key: !{SENTINEL}\n",
    "alias": f"    api_key: *{SENTINEL}\n",
    "int tag": f"    api_key: !!int {SENTINEL}\n",
    "tab indent": f"\tapi_key: {SENTINEL}\n",
    "open flow mapping": f"    x: {{api_key: {SENTINEL}\n",
}
# Verbs whose work is in a subcommand, in the form that reads the config.
SUBCOMMANDS = {
    "provider": ["provider", "health"],
    "router": ["router", "health"],
    "mcp": ["mcp", "list"],
    "skills": ["skills", "list"],
    "session": ["session", "ls"],
    "retrieval": ["retrieval", "search", "x"],
    "fence": ["fence", "inspect", "--file", "README.md"],
    "eval": ["eval", "run", "x"],
    "config": ["config", "validate"],
    "trust": ["trust"],
    "memory": ["memory", "init"],
}
EXTRA = [
    ["-p", "x"],
    ["run", "x"],
    ["run", "--loop", "--yolo", "--max-iterations", "1", "x"],
    ["doctor", "--check-providers"],
    ["infer", "x"],
    ["coverage", "status"],
    ["config", "diff", "--baseline", "ract.yaml"],
]


def _env(profile: Path) -> dict[str, str]:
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
        XDG_CONFIG_HOME=str(profile / "home" / ".config"),
        XDG_DATA_HOME=str(profile / "home" / ".local" / "share"),
        XDG_STATE_HOME=str(profile / "home" / ".local" / "state"),
        XDG_CACHE_HOME=str(profile / "home" / ".cache"),
        HTTP_PROXY="http://127.0.0.1:9",
        HTTPS_PROXY="http://127.0.0.1:9",
        NO_PROXY="127.0.0.1,localhost",
        NO_COLOR="1",
    )
    return env


def _ract(
    *args: str, cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        stdin=subprocess.DEVNULL,
    )


def _verbs() -> list[str]:
    done = _ract("--help", cwd=ROOT, env=_env(ROOT / "_unused"))
    section = done.stdout.split("VERB\n", 1)[-1]
    return re.findall(r"^    ([a-z][a-z0-9-]*) ", section, re.M)


@functools.cache
def _commands() -> list[list[str]]:
    """Each verb, and each subcommand its own help lists, from the CLI's table."""

    def forms(verb: str) -> list[list[str]]:
        done = _ract(verb, "--help", cwd=ROOT, env=_env(ROOT / "_unused"))
        usage = done.stdout.split("\n\n", 1)[0]
        choices = re.search(r"\{([a-z0-9,-]+)\}", usage)
        subs = choices.group(1).split(",") if choices else []
        return [[verb]] + [[verb, sub] for sub in subs]

    with ThreadPoolExecutor(max_workers=3) as pool:
        found = [form for group in pool.map(forms, _verbs()) for form in group]
    return found


def _workspace(root: Path, line: str) -> tuple[Path, dict[str, str]]:
    ws, profile = root / "ws", root / "profile"
    for folder in (
        ws,
        profile / "local",
        profile / "roaming",
        profile / "home",
        profile / "tmp",
    ):
        folder.mkdir(parents=True)
    (ws / "README.md").write_text("# demo\n", encoding="utf-8")
    (ws / "ract.yaml").write_text(CONFIG.format(line=line), encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=d", "-c", "user.email=d@example.invalid"]
        + ["commit", "-q", "-m", "c"],
        cwd=ws,
        check=True,
        capture_output=True,
    )
    return ws, _env(profile)


def _holding(root: Path) -> list[str]:
    return [
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file()
        and path.name != "ract.yaml"
        and ".git" not in path.parts
        and SENTINEL.encode() in path.read_bytes()
    ]


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_no_verb_prints_or_keeps_the_key(tmp_path: Path, shape: str) -> None:
    verbs = _verbs()
    assert len(verbs) > 40, verbs  # the help's verb list was read
    commands = _commands() + [SUBCOMMANDS[verb] for verb in SUBCOMMANDS] + EXTRA

    def one(index: int) -> tuple[str, str]:
        root = tmp_path / f"c{index}"
        ws, env = _workspace(root, SHAPES[shape])
        args = [*commands[index], "--config", "ract.yaml"]
        if args[0] == "-p":
            args = ["-p", "x", "--config", "ract.yaml"]
        try:
            done = _ract(*args, cwd=ws, env=env)
        except subprocess.TimeoutExpired:
            return " ".join(args), "timed out"
        found = []
        if SENTINEL in done.stdout:
            found.append("stdout")
        if SENTINEL in done.stderr:
            found.append("stderr")
        found += _holding(root)
        return " ".join(args), ", ".join(found)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(one, range(len(commands))))
    leaks = {command: where for command, where in results if where}
    assert leaks == {}, leaks
