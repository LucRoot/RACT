"""Write the captures the trace, walk-through and ship documents quote.

``python tests/docs/walkthrough_captures.py --write`` runs two real runs and the
ship verbs against the scripted fake model server, in a temporary project with
a temporary user state folder, and writes what each command printed to
``docs/ux/v07/captures/``. Nothing here touches the operator's own state folder
or reaches a host other than this machine.

The captures are made with ``COLUMNS=60`` in the environment, piped (so no
colour), with ``NO_COLOR`` unset. git's author and committer dates are pinned,
so the commits are the same on every run. What still differs from run to run,
or names this machine, is made generic (see :data:`GENERIC`); every other byte
is as printed. ``tests/docs/test_walkthrough_captures_fresh.py`` makes them
again into a temporary folder and compares.
"""

from __future__ import annotations

import json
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
_DATE = "2026-01-01T00:00:00+00:00"
_GIT_DATES = {"GIT_AUTHOR_DATE": _DATE, "GIT_COMMITTER_DATE": _DATE}
# The scenario the walk-through starts: the fix-add plan and the corrected file, twice.
TWO_RUNS = "walkthrough_two_runs"

# What is made generic, in the words of each capture's header.
GENERIC = {
    "trace": (
        "# Generic: the temporary folder is <tmp>. Run ids are a... and b...",
        "# (their session names run-20260101T000000Z-aaaaaa and -bbbbbb), the",
        "# repository digest c..., kept body names d... and e..., kept reply",
        "# names p... and q...; request and prefix digests are x...; token",
        "# counts, byte counts and wall times are n.",
    ),
    "ship": (
        "# Generic: the temporary folder is <tmp>, and a path of it the screen",
        "# wrapped is joined on one line first; commit hashes, report and",
        "# manifest digests, and the repository key, time and digest in a",
        "# report file's name are x....",
    ),
}


def _x(match: re.Match[str]) -> str:
    if len(set(match.group(2))) == 1:
        # Already generic (a run id of all a or all b).
        return match.group(0)
    return match.group(1) + "x" * len(match.group(2)) + match.group(3)


# (pattern, replacement): each keeps the line's width.
_HEX_RULES = (
    (r"(commit: )([0-9a-f]{12})( \(HEAD\))", _x),
    (r"(commit: HEAD \()([0-9a-f]{12})(\))", _x),
    (r"(report )([0-9a-f]{12})()", _x),
    (r"(manifest hash: )([0-9a-f]{12})()", _x),
    (r"(request digest: )([0-9a-f]{12})()", _x),
    (r"(digest )([0-9a-f]{12})()", _x),
    (r"^(  )([0-9a-f]{32})()$", _x),
    # The report file a ship report names: the repository key, the time and
    # the digest's first characters in its name.
    (r"(ship[\\/])([0-9a-f]{16})([\\/])", _x),
    (r"(report-)(\d{8}T\d{6}\+0000)(-)", _x),
    (r"(report-x{20}-)([0-9a-f]{8})(\.json)", _x),
)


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
        # A commit a run or a step makes is the same on every run too.
        self.env.update(_GIT_DATES)
        self.ws = rb._workspace(tmp, "project", git=False, files=rb.CALC_FILES)
        self.git("init", "-q")
        rb._configure(self.ws, base_url, "fake-coder")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "start")

    def git(self, *args: str) -> None:
        subprocess.run(
            ["git", *_IDENTITY, *args],
            cwd=self.ws,
            check=True,
            capture_output=True,
            env={**os.environ, **_GIT_DATES},
        )

    @property
    def state(self) -> Path:
        return self.tmp / "state" / "ract"

    def runs(self) -> list[str]:
        folders = [p for p in (self.state / "runs").glob("*/*") if p.is_dir()]
        return [p.name for p in sorted(folders, key=lambda p: p.stat().st_ctime)]

    def ract(self, *args: str, keep=None) -> int:  # noqa: ANN001
        """Run ``ract *args`` in the project; *keep* may cut stdout down first."""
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
        out = keep(proc.stdout) if keep is not None else proc.stdout
        self.lines.append("$ ract " + " ".join(_quote(a) for a in args))
        self.lines.extend(out.rstrip("\n").split("\n") if out else [])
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
            # Marked, so text() sorts the listing after the names are made generic.
            self.lines.append(_LISTED + (f"{rel}/" if path.is_dir() else rel))
        self.lines.append("")

    def text(self, names: dict[str, str]) -> str:
        lines = _join_wrapped_path(
            [line.rstrip() for line in self.lines], str(self.tmp)
        )
        body = "\n".join(lines)
        for real, generic in names.items():
            body = body.replace(real, generic)
        # Paths under the temporary folder, as either separator writes them.
        for form in (
            str(self.tmp).replace("\\", "\\\\"),
            str(self.tmp),
            self.tmp.as_posix(),
        ):
            body = body.replace(form, "<tmp>")
        body = join_path_folds(body)
        return normalise(_sort_listings(body))


_LISTED = "\x00"


def join_path_folds(text: str) -> str:
    """Each <tmp> path on one line and on one separator, the rest as it is.

    Where the screen folds a long path depends on the real temporary
    folder's length. A line that is a <tmp> path ending in a separator is
    joined with the line after it (only that line's leading indent is
    dropped). Inside <tmp> paths every backslash, a doubled JSON-escaped one
    too, is a slash, so the text is the same on every platform.
    """
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"^([ \t]*<tmp>\S*[\\/])\n[ \t]*(?=\S)", r"\1", text, flags=re.M)
    return re.sub(
        r"<tmp>[^\s\"'<>]*",
        lambda m: m.group(0).replace("\\\\", "/").replace("\\", "/"),
        text,
    )


def _sort_listings(body: str) -> str:
    """Each run of listing lines in name order, the marker removed."""
    out: list[str] = []
    run: list[str] = []
    for line in body.split("\n"):
        if line.startswith(_LISTED):
            run.append(line[len(_LISTED) :])
            continue
        out.extend(sorted(run))
        run = []
        out.append(line)
    out.extend(sorted(run))
    return "\n".join(out)


def normalise(text: str) -> str:
    """The digests, hashes and counts that differ from run to run, made generic."""
    for pattern, replace in _HEX_RULES:
        text = re.sub(pattern, replace, text, flags=re.M)
    # Token and byte counts move with the prompt's length (the temporary path).
    text = re.sub(r"\b\d[\d,]* (in|out)\b", r"n \1", text)
    text = re.sub(r"(body: kept, )[\d,]+( bytes)", r"\1n\2", text)
    # The compare table's token and wall-time rows.
    out, heading = [], ""
    for line in text.split("\n"):
        if not line.startswith(" "):
            heading = line
        elif heading in ("tokens in", "tokens out", "wall time"):
            line = re.sub(r"^(  \S+: )[\d,.]+( s)?$", r"\1n\2", line)
        out.append(line)
    return "\n".join(out)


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
    kept = sorted((session.state / "prompts").glob("*/*.json"))
    bodies = [p for p in kept if not p.name.endswith(".reply.json")]
    replies = [p for p in kept if p.name.endswith(".reply.json")]
    for body in bodies:
        names[body.stem] = ("d" if b"fix add" in body.read_bytes() else "e") * 64
    for reply in replies:
        # The plan's reply holds the plan's steps; the other is step 1's reply.
        event_id = reply.name[: -len(".reply.json")]
        names[event_id] = ("p" if b"steps" in reply.read_bytes() else "q") * 32
    # The session names a run prints (run-<time>-<suffix>), in run order.
    shown = re.findall(r"^run id: (run-\S+)$", "\n".join(session.lines), re.M)
    for real, letter in zip(dict.fromkeys(shown), "ab"):
        names[real] = f"run-20260101T000000Z-{letter * 6}"
    return names


def _header(what: str, kind: str) -> list[str]:
    return [
        f"# Captured: {what}; fake server, no real model; COLUMNS={COLUMNS}, piped.",
        "# Driver: python tests/docs/walkthrough_captures.py --write",
        *GENERIC[kind],
        "",
    ]


def _trace_storage_only(stdout: str) -> str:
    """``ract doctor --json`` cut down to its trace_storage check."""
    try:
        checks = json.loads(stdout)["checks"]
    except (ValueError, KeyError, TypeError):
        return stdout
    row = [c for c in checks if c.get("check") == "trace_storage"]
    return json.dumps(row, indent=2) + "\n"


def _task_line(body: Path) -> str:
    """The ``Task:`` line of a kept request body, as the body holds it."""
    record = json.loads(body.read_text(encoding="utf-8"))
    request = json.loads(record["body"])
    for message in request.get("messages", []):
        content = message.get("content")
        if isinstance(content, str):
            for line in content.splitlines():
                if line.startswith("Task: "):
                    return line
    raise SystemExit(f"no Task: line in {body.name}")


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
        bodies = sorted(
            p
            for p in (s.state / "prompts" / b).glob("*.json")
            if not p.name.endswith(".reply.json")
        )
        step_body = _step_request_body(b, bodies)
        s.lines.append(
            "# the kept body of run b...'s step 1 request is the one without"
        )
        s.lines.append("# the plan request's text; it holds this line:")
        s.lines.append(_task_line(step_body))
        data = step_body.read_bytes()
        at = data.index(b"return a - b")
        step_body.write_bytes(data[:at] + b"R" + data[at + 1 :])
        s.lines.append("# one byte of that body changed")
        s.lines.append("")
        s.ract("trace", "inspect", b, "--model-view", "1")
        s.ract("trace", "verify", b)
        s.ract("verify", "--run", b)
        s.ract("eval", "compare", a, b)
        s.lines.append("# only the trace_storage check of the output is kept")
        s.ract("doctor", "--json", keep=_trace_storage_only)
        return (
            "\n".join(_header("two runs, then inspect, compare and verify", "trace"))
            + s.text(names)
            + "\n"
        )


def _step_request_body(run: str, bodies: list[Path]) -> Path:
    """The kept body of step 1's request: the one without the plan request's text.

    The plan request carries the task as typed ("fix add"); the step's
    request carries the step's own Task: line and the file.
    """
    for body in bodies:
        data = body.read_bytes()
        if b"fix add" not in data and b"return a - b" in data:
            return body
    raise SystemExit(f"no kept body of run {run} is step 1's request")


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
        s.ract("--no-network", "ship", "check", "--trust-project", "--allow-commands")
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
        s.ract("--no-network", "ship", "check", "--trust-project", "--allow-commands")
        s.ract("ship", "check", "--trust-project")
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
        return (
            "\n".join(_header("the ship commands on one project", "ship")) + text + "\n"
        )


def write_captures(out: Path) -> list[Path]:
    """Make both captures into *out*; the paths written."""
    sys.path.insert(0, str(ROOT))
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, build in (
        ("trace_walkthrough.txt", trace_walkthrough),
        ("ship_walkthrough.txt", ship_walkthrough),
    ):
        with tempfile.TemporaryDirectory(prefix="ract-walk-") as tmp:
            text = build(Path(tmp).resolve())
        text = re.sub(r"[ \t]+\n", "\n", text)
        (out / name).write_text(text, encoding="utf-8", newline="\n")
        written.append(out / name)
    return written


def main(argv: list[str]) -> int:
    if argv != ["--write"]:
        print("usage: python tests/docs/walkthrough_captures.py --write")
        return 2
    for path in write_captures(OUT):
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
