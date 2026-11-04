"""V7-01 reproduction: one prompt per entry path against the fake model server.

Run from the repository root:  python docs/review/V7-01_repro.py

Each path gets its own fake server (scenario baseline_j4_today), its own temporary workspace, and
its own temporary LOCALAPPDATA, APPDATA, HOME and USERPROFILE, so the operator's real state folders
are not touched. The real folders are listed before and after the runs; any difference is printed.
RACT_* variables are removed from the child environment, as the tests do.

For each path the table shows the exit code, and every events.jsonl and egress.jsonl the run left
under the temporary state folders and the workspace.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REAL_FOLDERS = [
    Path(os.path.expanduser("~")) / ".ract",
    Path(os.environ.get("LOCALAPPDATA", "")) / "RACT",
]
# The driver itself imports ract (through the test helpers), and ract resolves its state folder
# in this process too. Point this process at a temporary home before any ract import, so nothing
# this driver does touches the real folders.
_DRIVER_HOME = Path(tempfile.mkdtemp(prefix="v701_driver_"))
for _key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE"):
    os.environ[_key] = str(_DRIVER_HOME)
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from tests.fixtures.fake_model_server import FakeModelServer  # noqa: E402
from tests.test_session_turn import _repo  # noqa: E402

SCENARIO = "baseline_j4_today"
PATHS: list[tuple[str, list[str], str | None]] = [
    ("one-shot run (ract -p)", ["-p", "fix add", "--accept-edits"], None),
    ('run with json (ract "<intent>" --json)', ["fix add", "--json"], None),
    ("loop (--loop --yolo)", ["fix add", "--loop", "--yolo"], None),
    (
        "headless stream-json",
        ["-p", "fix add", "--output-format", "stream-json", "--accept-edits"],
        None,
    ),
    ("interactive session (ract repl, stdin /exit)", ["repl"], "/exit\n"),
]


def _listing(folders: list[Path]) -> list[str]:
    rows: list[str] = []
    for folder in folders:
        if not folder.exists():
            rows.append(f"{folder}: absent")
            continue
        for path in sorted(folder.rglob("*")):
            stat = path.stat()
            rows.append(f"{path} {stat.st_size} {stat.st_mtime_ns}")
    return rows


def _child_env(state: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE"):
        env[key] = str(state)
    env["PYTHONPATH"] = str(ROOT / "src")
    return env


def _run_repl(ws: Path, state: Path) -> tuple[int, str]:
    """`ract repl` needs a terminal: run it in a pseudo-terminal, send /exit, and close it."""
    from tests.ux.terminal_driver import spawn  # noqa: PLC0415

    with spawn(
        [sys.executable, "-m", "ract.cli", "repl"], cwd=str(ws), env=_child_env(state)
    ) as session:
        session.wait_quiet(8.0, timeout=90.0)
        session.send_line("/exit")
        session.wait_quiet(5.0, timeout=60.0)
    return -1, "pty session (exit code not captured)"


def _run_path(
    args: list[str], stdin: str | None, workdir: Path, base_url: str
) -> tuple[int, str]:
    state = Path(tempfile.mkdtemp(prefix="v701_state_"))
    ws = _repo(workdir, base_url)
    if args == ["repl"]:
        code, note = _run_repl(ws, state)
    else:
        result = subprocess.run(
            [sys.executable, "-m", "ract.cli", *args],
            cwd=ws,
            env=_child_env(state),
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=240,
            stdin=None if stdin is not None else subprocess.DEVNULL,
        )
        code = result.returncode
        note = ""
        if code != 0:
            note = " stderr=" + " ".join(result.stderr.split())[-160:]
    found = sorted(
        str(p.relative_to(state)) for p in state.rglob("events.jsonl")
    ) + sorted(str(p.relative_to(ws)) for p in ws.rglob("events.jsonl"))
    ledger = sorted(str(p.relative_to(state)) for p in state.rglob("egress.jsonl"))
    return code, f"events={found or 'none'} ledger={ledger or 'none'}{note}"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    before = _listing(REAL_FOLDERS)
    print("| entry path | exit | files written |")
    print("|---|---|---|")
    for label, args, stdin in PATHS:
        server = FakeModelServer(SCENARIO).start()
        try:
            with tempfile.TemporaryDirectory(prefix="v701_ws_") as tmp:
                code, written = _run_path(args, stdin, Path(tmp), server.base_url)
        finally:
            server.stop()
        print(f"| {label} | {code} | {written} |")
    after = _listing(REAL_FOLDERS)
    changed = sorted(set(after) ^ set(before))
    print(
        f"real state folders: {'unchanged' if not changed else 'CHANGED: ' + ', '.join(changed[:10])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
