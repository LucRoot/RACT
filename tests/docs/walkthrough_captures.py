"""Write the captures the trace, walk-through and ship documents quote.

``python tests/docs/walkthrough_captures.py --write`` runs two real runs and the
ship verbs against the scripted fake model server, in a temporary project with
a temporary user state folder, and writes what each command printed to
``docs/ux/v07/captures/``. Nothing here touches the operator's own state folder
or reaches a host other than this machine.

The captures are made at 60 columns, piped (so no colour), with ``NO_COLOR``
unset. Machine paths and run ids are made generic: the temporary folder becomes
``<tmp>``, the first run's id becomes 32 ``a`` characters, the second run's
32 ``b`` characters, the repository digest 16 ``c`` characters and a kept
body's file name 64 ``d`` or ``e`` characters. Every other byte is as printed.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "ux" / "v07" / "captures"
COLUMNS = "60"
_IDENTITY = ["-c", "user.name=demo", "-c", "user.email=demo@example.invalid"]


class Session:
    """One temporary project and state folder; every command's output is kept."""

    def __init__(self, tmp: Path, base_url: str) -> None:
        sys.path.insert(0, str(ROOT))
        from tests.ux import run_baseline as rb

        self.tmp = tmp
        self.lines: list[str] = []
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("RACT_")
            and k not in {"NO_COLOR", "FORCE_COLOR"}
            and not k.endswith(("_KEY", "_TOKEN"))
        }
        for key, sub in (
            ("LOCALAPPDATA", "state"),
            ("XDG_STATE_HOME", "state"),
            ("APPDATA", "config"),
            ("XDG_CONFIG_HOME", "config"),
            ("HOME", "home"),
            ("USERPROFILE", "home"),
        ):
            (tmp / sub).mkdir(exist_ok=True)
            self.env[key] = str(tmp / sub)
        self.env["PYTHONPATH"] = str(ROOT / "src")
        self.env["COLUMNS"] = COLUMNS
        self.env["PYTHONIOENCODING"] = "utf-8"
        self.ws = rb._workspace(tmp, "project", git=True, files=rb.CALC_FILES)
        rb._configure(self.ws, base_url, "fake-coder")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "start")

    def git(self, *args: str) -> None:
        subprocess.run(
            ["git", *_IDENTITY, *args], cwd=self.ws, check=True, capture_output=True
        )

    @property
    def state(self) -> Path:
        return self.tmp / "state" / "ract"

    def runs(self) -> list[str]:
        folders = [p for p in (self.state / "runs").glob("*/*") if p.is_dir()]
        return [p.name for p in sorted(folders, key=lambda p: p.stat().st_ctime)]

    def ract(self, *args: str, shown: str | None = None) -> int:
        proc = subprocess.run(
            [sys.executable, "-m", "ract.cli", *args],
            cwd=self.ws,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            stdin=subprocess.DEVNULL,
        )
        self.lines.append(f"$ {shown or 'ract ' + ' '.join(_quote(a) for a in args)}")
        self.lines.extend(proc.stdout.rstrip("\n").split("\n") if proc.stdout else [])
        if proc.stderr.strip():
            self.lines.append("[stderr]")
            self.lines.extend(proc.stderr.rstrip("\n").split("\n"))
        self.lines.append(f"[exit {proc.returncode}]")
        self.lines.append("")
        return proc.returncode

    def listing(self, folder: Path, label: str, only: tuple[str, ...] = ("",)) -> None:
        self.lines.append(f"# {label}")
        for path in sorted(folder.rglob("*")):
            rel = path.relative_to(folder).as_posix()
            if not any(
                rel.startswith(prefix) or prefix.startswith(rel + "/")
                for prefix in only
            ):
                continue
            self.lines.append(f"{rel}/" if path.is_dir() else rel)
        self.lines.append("")

    def text(self, names: dict[str, str]) -> str:
        body = "\n".join(
            _join_wrapped_path([line.rstrip() for line in self.lines], str(self.tmp))
        )
        for real, generic in names.items():
            body = body.replace(real, generic)
        # Paths under the temporary folder, as either separator writes them.
        for form in (
            str(self.tmp).replace("\\", "\\\\"),
            str(self.tmp),
            self.tmp.as_posix(),
        ):
            body = body.replace(form, "<tmp>")
        return body


def _join_wrapped_path(lines: list[str], tmp: str) -> list[str]:
    """A screen that wrapped the temporary folder's path over several lines gets it on one.

    The path is then made generic like any other; the lines after it keep
    their own breaks.
    """
    out: list[str] = []
    i = 0
    while i < len(lines):
        stripped = lines[i].lstrip()
        if stripped and tmp.startswith(stripped) and stripped != tmp:
            indent = lines[i][: len(lines[i]) - len(stripped)]
            joined, j = stripped, i + 1
            while j < len(lines) and len(joined) < len(tmp):
                joined += lines[j].lstrip()
                j += 1
            if joined.startswith(tmp):
                out.append(indent + joined)
                i = j
                continue
        out.append(lines[i])
        i += 1
    return out


def _quote(word: str) -> str:
    return f'"{word}"' if " " in word else word


def _names(session: Session, runs: list[str]) -> dict[str, str]:
    names = {}
    for real, letter in zip(runs, "ab"):
        names[real] = letter * 32
    for folder in (session.state / "runs").glob("*"):
        if folder.is_dir():
            names[folder.name] = "c" * 16
    letters = iter("de")
    for body in sorted((session.state / "prompts").glob("*/*.json")):
        names[body.stem] = next(letters, "f") * 64
    return names


def _header(what: str) -> list[str]:
    today = _dt.date.today().isoformat()
    return [
        f"# Captured: {what}; fake server, no real model; {COLUMNS} columns, piped.",
        "# Driver: python tests/docs/walkthrough_captures.py --write",
        "# Generic: the temporary folder is <tmp>; run ids are a... and b...;",
        f"# the repository digest is c...; kept body names d... and e...; date {today}.",
        "# A temporary path the screen wrapped is joined on one line, then made generic.",
        "",
    ]


def trace_walkthrough(tmp: Path) -> str:
    from tests.fixtures.fake_model_server import FakeModelServer

    with FakeModelServer(TWO_RUNS) as server:
        s = Session(tmp, server.base_url)
        s.ract("run", "fix add", "--yolo")
        s.git("add", "-A")
        s.git("commit", "-q", "-m", "first run")
        s.ract("run", "fix add", "--yolo", "--keep-prompts")
        a, b = s.runs()[:2]
        repo = next(p.name for p in (s.state / "runs").iterdir() if p.is_dir())
        s.listing(
            s.state,
            "the trace files under the state folder <tmp>/state/ract",
            only=("runs/", "prompts/", f"keys/{repo}/trace"),
        )
        s.ract("verify", "--run", a)
        s.ract("trace", "inspect", b)
        s.ract("trace", "inspect", b, "--model-view", "1")
        s.ract("trace", "inspect", a, "--model-view", "1")
        s.ract("eval", "compare", a, b)
        s.ract("trace", "verify", b)
        s.listing(
            s.state / "runs",
            "the runs folder after ract verify --run and ract trace verify",
        )
        names = _names(s, [a, b])
        bodies = sorted((s.state / "prompts" / b).glob("*.json"))
        step_body = _step_request_body(b, bodies)
        data = step_body.read_bytes()
        at = data.index(b"return a - b")
        step_body.write_bytes(data[:at] + b"R" + data[at + 1 :])
        s.lines.append("# one byte of the kept body of step 1's request changed")
        s.lines.append("")
        s.ract("trace", "inspect", b, "--model-view", "1")
        s.ract("trace", "verify", b)
        s.ract("verify", "--run", b)
        s.ract("eval", "compare", a, b)
        s.ract("doctor", "--json")
        return (
            "\n".join(_header("two runs, then inspect, compare and verify"))
            + s.text(names)
            + "\n"
        )


def _step_request_body(run: str, bodies: list[Path]) -> Path:
    """The kept body of step 1's request: the one that is not the plan request.

    The plan request names the task; the step's request carries the file.
    """
    for body in bodies:
        data = body.read_bytes()
        if b"fix add" not in data and b"return a - b" in data:
            return body
    raise SystemExit(f"no kept body of run {run} is step 1's request")


# The scenario the walk-through starts: the fix-add plan and the corrected file, twice.
TWO_RUNS = "walkthrough_two_runs"


SHIP_MANIFEST = """gates:
  - id: hidden-text
    phase: static
    kind: builtin
    blocking: true
  - id: lockfile
    phase: dependencies
    kind: builtin
    blocking: false
  - id: secrets
    phase: secrets
    kind: builtin
    blocking: true
  - id: tests
    phase: test
    kind: command
    blocking: true
    command: ["python", "-c", "print('ok')"]
"""


COVERAGE_GATE = """  - id: coverage
    phase: test
    kind: builtin
    blocking: true
"""
COVERAGE_CONFIG = """
coverage_gate:
  enabled: true
  command: ["python", "-c", "print('covered')"]
"""


def ship_walkthrough(tmp: Path) -> str:
    from tests.fixtures.fake_model_server import FakeModelServer

    with FakeModelServer("baseline_j4_today") as server:
        s = Session(tmp, server.base_url)
        (s.ws / "ract.ship.yaml").write_text(SHIP_MANIFEST, encoding="utf-8")
        s.git("add", "-A")
        s.git("commit", "-q", "-m", "add the ship manifest")
        s.lines.extend(
            ["# ract.ship.yaml", *SHIP_MANIFEST.rstrip("\n").split("\n"), ""]
        )
        s.ract("ship", "check")
        s.ract("ship", "check", "--trust-project")
        s.ract("ship", "check", "--trust-project", "--allow-commands")
        s.env["RACT_NO_NETWORK"] = "1"
        s.ract(
            "ship",
            "check",
            "--trust-project",
            "--allow-commands",
            shown="RACT_NO_NETWORK=1 ract ship check --trust-project --allow-commands",
        )
        del s.env["RACT_NO_NETWORK"]
        # A secret-shaped line, put together here so no scanner reads it in this file.
        value = "sk-" + "abcdefghij" * 3 + "0123456789"
        (s.ws / "src" / "settings.py").write_text(
            f'API_KEY = "{value}"\n', encoding="utf-8"
        )
        s.git("add", "-A")
        s.git("commit", "-q", "-m", "add settings")
        s.lines.extend(["# src/settings.py now holds a secret-shaped line", ""])
        s.ract("ship", "check", "--trust-project", "--allow-commands")
        s.ract("ship", "report", "--trust-project", "--allow-commands")
        s.ract("ship", "approve", "--reason", "read the report")
        s.ract("ship", "verify")
        s.git("rm", "-q", "src/settings.py")
        s.git("commit", "-q", "-m", "remove settings")
        s.lines.extend(["# src/settings.py removed and the change committed", ""])
        s.ract("ship", "report", "--trust-project", "--allow-commands")
        s.ract("ship", "approve", "--reason", "read the report")
        s.ract("ship", "verify")
        s.ract("ship", "verify", "--require-approval")
        # The strict sandbox setting: a coverage gate joins, then the user
        # configuration turns sandbox.strict on, then is written so it cannot be used.
        with (s.ws / "ract.yaml").open("a", encoding="utf-8") as handle:
            handle.write(COVERAGE_CONFIG)
        (s.ws / "ract.ship.yaml").write_text(
            SHIP_MANIFEST + COVERAGE_GATE, encoding="utf-8"
        )
        s.git("add", "-A")
        s.git("commit", "-q", "-m", "add a coverage gate")
        s.lines.extend(
            [
                "# ract.yaml gains a coverage_gate; ract.ship.yaml gains:",
                *COVERAGE_GATE.rstrip("\n").split("\n"),
                "",
            ]
        )
        user_config = s.tmp / "config" / "ract" / "config.yaml"
        user_config.parent.mkdir(parents=True, exist_ok=True)
        user_config.write_text("sandbox:\n  strict: true\n", encoding="utf-8")
        s.lines.extend(["# the user configuration sets sandbox.strict: true", ""])
        s.ract("ship", "check", "--trust-project", "--allow-commands")
        user_config.write_text("sandbox:\n  strict: maybe\n", encoding="utf-8")
        s.lines.extend(["# the user configuration now says strict: maybe", ""])
        s.ract("ship", "check", "--trust-project", "--allow-commands")
        user_config.unlink()
        text = s.text({})
        if value in text:
            raise SystemExit("the secret-shaped value reached a capture")
        return "\n".join(_header("the ship verbs on one project")) + text + "\n"


def main(argv: list[str]) -> int:
    if argv != ["--write"]:
        print("usage: python tests/docs/walkthrough_captures.py --write")
        return 2
    sys.path.insert(0, str(ROOT))
    OUT.mkdir(parents=True, exist_ok=True)
    for name, build in (
        ("trace_walkthrough.txt", trace_walkthrough),
        ("ship_walkthrough.txt", ship_walkthrough),
    ):
        with tempfile.TemporaryDirectory(prefix="ract-walk-") as tmp:
            text = build(Path(tmp).resolve())
        text = re.sub(r"[ \t]+\n", "\n", text)
        (OUT / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {OUT / name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
