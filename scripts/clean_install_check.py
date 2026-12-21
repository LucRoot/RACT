#!/usr/bin/env python3
"""Install RACT from a built wheel into a clean environment, with no network.

Steps, in order:

1. build a wheel (and an sdist when the ``build`` package is there);
2. make a fresh virtual environment that cannot see this repository;
3. install the wheel from local files only;
4. run the installed ``ract`` from a folder outside the repository:
   ``--version``, ``--help``, ``setup --print-defaults``, ``doctor`` and one
   ``-p --ask`` against the scripted fake model server on 127.0.0.1;
5. compare the installed package files with the tree.

Nothing is downloaded. The build tool (hatchling) and a folder of wheels for
every dependency must already be on this machine. Name the folder with
``--wheelhouse`` or the ``RACT_WHEELHOUSE`` variable. If something is missing,
the script says exactly what and exits 2.

Exit codes: 0 every required step passed, 1 a step failed (or a required step
was skipped), 2 the check could not run or a required step never ran. The
sdist is optional: it is skipped when ``build`` is not installed, and a skip
there does not change the exit code.

    python scripts/clean_install_check.py [--wheelhouse DIR] [--keep]

Run it with a Python that does not have this repository on its path (not an
editable install of this tree, no PYTHONPATH entry for it).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

OK = "ok"
FAILED = "failed"
SKIPPED = "skipped"
CANNOT = "cannot run"

WIDTH = 40
STEP_TIMEOUT = 300

# Every one of these must be ok for exit 0. The sdist is optional.
REQUIRED_STEPS = (
    "build wheel",
    "fresh venv",
    "install wheel",
    "ract --version",
    "ract --help",
    "ract setup --print-defaults",
    "ract doctor",
    "ract -p --ask",
    "installed files match",
)
CLEANUP_STEP = "clean up"

# Variables that point a run at the repository, a proxy, or a pip index.
_DROPPED_ENV = ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV")
_PROXY_ENV = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


@dataclass
class StepResult:
    """What one step did: a name, a status and the first useful line."""

    name: str
    status: str
    detail: str = ""


class CannotRun(Exception):
    """The check cannot run on this machine; the message says why."""


# ---------------------------------------------------------------------------
# Report and exit code (pure, tested without a build)
# ---------------------------------------------------------------------------


def missing_required(results: list[StepResult]) -> list[str]:
    """Required steps that never ran."""
    ran = {r.name for r in results}
    return [name for name in REQUIRED_STEPS if name not in ran]


def exit_code(results: list[StepResult]) -> int:
    """0 only when every required step is ok; the sdist is optional.

    1 on a failure or a skipped required step, 2 when the check could not run
    or a required step never ran.
    """
    if any(r.status == FAILED for r in results):
        return 1
    if any(r.status == CANNOT for r in results):
        return 2
    if missing_required(results):
        return 2
    for r in results:
        if r.name in REQUIRED_STEPS and r.status != OK:
            return 1
    return 0


def format_report(results: list[StepResult], width: int = WIDTH) -> str:
    """A short plain report that fits *width* columns."""
    lines: list[str] = []
    for r in results:
        label = {OK: "ok", FAILED: "FAILED", SKIPPED: "skipped"}.get(r.status, "STOP")
        if r.status == SKIPPED and r.name not in REQUIRED_STEPS:
            label = "skipped (optional)"
        head = f"{label}: {r.name}"
        lines.extend(textwrap.wrap(head, width=width, subsequent_indent="  ") or [head])
        detail = " ".join(r.detail.split())
        if detail and r.status != OK:
            lines.extend(
                textwrap.wrap(
                    detail,
                    width=width,
                    initial_indent="  ",
                    subsequent_indent="  ",
                    break_long_words=True,
                )
            )
    for name in missing_required(results):
        lines.extend(
            textwrap.wrap(f"NOT RUN: {name}", width=width, subsequent_indent="  ")
        )
    code = exit_code(results)
    verdict = {
        0: "Clean install check passed.",
        1: "Clean install check FAILED.",
        2: "Clean install check could not run.",
    }[code]
    lines.append("")
    lines.extend(textwrap.wrap(verdict, width=width))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Guards and helpers
# ---------------------------------------------------------------------------


def _same(a: str, b: Path) -> bool:
    try:
        return Path(a or ".").resolve() == b.resolve()
    except OSError:
        return False


def repo_on_path(
    path_entries: list[str] | None = None, repo: Path = REPO
) -> str | None:
    """The first sys.path entry that is the repository or its src, else None."""
    entries = sys.path if path_entries is None else path_entries
    for entry in entries:
        for target in (repo, repo / "src"):
            if _same(entry, target):
                return entry or "."
    return None


def guard_environment(
    path_entries: list[str] | None = None,
    environ: dict[str, str] | None = None,
    repo: Path = REPO,
) -> None:
    """Refuse to run when the repository is visible to this interpreter."""
    hit = repo_on_path(path_entries, repo)
    if hit is not None:
        raise CannotRun(
            f"the repository is on sys.path ({hit}); run this with a "
            "Python that does not see the tree"
        )
    env = os.environ if environ is None else environ
    for part in env.get("PYTHONPATH", "").split(os.pathsep):
        if part and (_same(part, repo) or _same(part, repo / "src")):
            raise CannotRun(f"PYTHONPATH names the repository ({part}); unset it")


def clean_env(home: Path, pip_cache: Path) -> dict[str, str]:
    """An environment with no repository path, no proxy and a private home."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in _DROPPED_ENV
        and k not in _PROXY_ENV
        and not k.upper().startswith("RACT_")
        and not k.upper().startswith("PIP_")
    }
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_STATE_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        sub = home / name.lower()
        sub.mkdir(parents=True, exist_ok=True)
        env[name] = str(sub)
    env["PIP_NO_INDEX"] = "1"
    env["PIP_CONFIG_FILE"] = os.devnull
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_CACHE_DIR"] = str(pip_cache)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["NO_COLOR"] = "1"
    return env


def first_useful_line(text: str) -> str:
    """The last line that says what went wrong, else the last non-empty line."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "(no output)"
    for ln in reversed(lines):
        if re.search(r"error|no matching|could not|not found|failed", ln, re.I):
            return ln
    return lines[-1]


def run(
    args: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
    timeout: int = STEP_TIMEOUT,
) -> subprocess.CompletedProcess[str]:
    """Run a child; on a timeout or an interrupt kill its whole process tree."""
    proc = subprocess.Popen(
        args,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        **_group_kwargs(),
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException:
        kill_tree(proc)
        try:
            proc.communicate(timeout=10)
        except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
            print(f"[clean_install_check] child output not drained: {exc}", flush=True)
        raise
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


def _is_windows() -> bool:
    return os.name == "nt"


def _group_kwargs() -> dict[str, bool]:
    """Put a child in its own process group where the platform allows it."""
    return {} if _is_windows() else {"start_new_session": True}


def kill_tree(proc: subprocess.Popen[str]) -> None:
    """Kill a child and its descendants (a venv launcher has a grandchild)."""
    if _is_windows():
        if proc.poll() is not None:
            return
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"[clean_install_check] taskkill failed: {exc}", flush=True)
            proc.kill()
        return
    import signal

    killpg = getattr(os, "killpg")  # noqa: B009 - absent on Windows
    if proc.poll() is None:
        try:
            killpg(proc.pid, signal.SIGTERM)
        except OSError as exc:
            print(f"[clean_install_check] killpg: {exc}", flush=True)
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            print("[clean_install_check] child did not stop; killing", flush=True)
    # The leader may have gone while a grandchild ignores the polite signal:
    # the whole group gets the hard one either way.
    try:
        killpg(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    except OSError as exc:
        print(f"[clean_install_check] group already gone: {exc}", flush=True)
    if proc.poll() is None:
        proc.kill()


def _dist_key(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def wheel_requirements(wheel: Path) -> list[str]:
    """Names of the wheel's required (non-extra) dependencies."""
    import zipfile

    with zipfile.ZipFile(wheel) as zf:
        meta = next(n for n in zf.namelist() if n.endswith(".dist-info/METADATA"))
        text = zf.read(meta).decode("utf-8", "replace")
    names: list[str] = []
    for line in text.splitlines():
        if not line.startswith("Requires-Dist:"):
            continue
        spec = line.split(":", 1)[1].strip()
        if "extra ==" in spec:
            continue
        m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
        if m:
            names.append(_dist_key(m.group(1)))
    return names


def missing_wheels(requirements: list[str], wheelhouse: Path) -> list[str]:
    """Required names that have no wheel or sdist file in *wheelhouse*."""
    have: set[str] = set()
    if wheelhouse.is_dir():
        for f in wheelhouse.iterdir():
            if f.suffix == ".whl" or f.name.endswith((".tar.gz", ".zip")):
                have.add(_dist_key(re.split(r"-\d", f.name, maxsplit=1)[0]))
    return sorted({r for r in requirements if r not in have})


def console_script(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / "ract.exe"
    return venv / "bin" / "ract"


def venv_python(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


def preflight_build() -> None:
    if importlib.util.find_spec("hatchling") is None:
        raise CannotRun(
            "the build backend 'hatchling' is not installed here and "
            "cannot be downloaded; install it into this Python first"
        )


def locate_wheelhouse(arg: str | None) -> Path:
    value = arg or os.environ.get("RACT_WHEELHOUSE")
    if not value:
        raise CannotRun(
            "no wheelhouse: pass --wheelhouse DIR (or set RACT_WHEELHOUSE) "
            "with a wheel for every dependency"
        )
    path = Path(value).resolve()
    if not path.is_dir():
        raise CannotRun(f"the wheelhouse folder does not exist: {path}")
    return path


def step_build(dist: Path, env: dict[str, str]) -> list[StepResult]:
    out: list[StepResult] = []
    proc = run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            str(REPO),
            "--no-index",
            "--no-deps",
            "--no-build-isolation",
            "-w",
            str(dist),
        ],
        env=env,
        cwd=dist,
    )
    wheels = sorted(dist.glob("ract-*.whl"))
    if proc.returncode != 0 or len(wheels) != 1:
        out.append(
            StepResult(
                "build wheel",
                FAILED,
                first_useful_line(proc.stdout + "\n" + proc.stderr),
            )
        )
        return out
    out.append(StepResult("build wheel", OK, wheels[0].name))
    if importlib.util.find_spec("build") is None:
        out.append(
            StepResult("build sdist", SKIPPED, "optional; 'build' is not installed")
        )
        return out
    proc = run(
        [
            sys.executable,
            "-m",
            "build",
            "--sdist",
            "--no-isolation",
            "--outdir",
            str(dist),
            str(REPO),
        ],
        env=env,
        cwd=dist,
    )
    sdists = sorted(dist.glob("ract-*.tar.gz"))
    if proc.returncode != 0 or not sdists:
        out.append(
            StepResult(
                "build sdist",
                FAILED,
                first_useful_line(proc.stdout + "\n" + proc.stderr),
            )
        )
    else:
        out.append(StepResult("build sdist", OK, sdists[0].name))
    return out


def step_venv(venv: Path, env: dict[str, str], cwd: Path) -> StepResult:
    proc = run([sys.executable, "-m", "venv", str(venv)], env=env, cwd=cwd)
    if proc.returncode != 0 or not venv_python(venv).exists():
        return StepResult(
            "fresh venv", FAILED, first_useful_line(proc.stdout + proc.stderr)
        )
    # The venv must not see this repository or any other ract.
    probe = run(
        [
            str(venv_python(venv)),
            "-I",
            "-c",
            "import importlib.util as u;print(u.find_spec('ract') is None)",
        ],
        env=env,
        cwd=cwd,
    )
    if probe.stdout.strip() != "True":
        return StepResult("fresh venv", FAILED, "'ract' is importable before install")
    return StepResult("fresh venv", OK)


def step_install(
    venv: Path, wheel: Path, wheelhouse: Path, env: dict[str, str], cwd: Path
) -> StepResult:
    py = str(venv_python(venv))
    missing = missing_wheels(wheel_requirements(wheel), wheelhouse)
    if missing:
        raise CannotRun("no wheel in the wheelhouse for: " + ", ".join(missing))
    proc = run(
        [
            py,
            "-m",
            "pip",
            "install",
            "--no-index",
            "--find-links",
            str(wheelhouse),
            "--find-links",
            str(wheel.parent),
            str(wheel),
        ],
        env=env,
        cwd=cwd,
    )
    if proc.returncode != 0:
        text = proc.stdout + "\n" + proc.stderr
        if re.search(r"No matching distribution|Could not find a version", text):
            raise CannotRun(
                "a dependency has no local wheel: " + first_useful_line(text)
            )
        return StepResult("install wheel", FAILED, first_useful_line(text))
    if not console_script(venv).exists():
        return StepResult("install wheel", FAILED, "no 'ract' console script")
    return StepResult("install wheel", OK)


def read_version() -> str:
    return (REPO / "VERSION").read_text(encoding="utf-8").split()[0]


def _ract(
    venv: Path, args: list[str], env: dict[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    return run([str(console_script(venv)), *args], env=env, cwd=cwd, timeout=240)


def step_cli(
    venv: Path, workdir: Path, env: dict[str, str], version: str
) -> list[StepResult]:
    out: list[StepResult] = []

    proc = _ract(venv, ["--version"], env, workdir)
    if proc.returncode == 0 and version in proc.stdout:
        out.append(StepResult("ract --version", OK, proc.stdout.strip()))
    else:
        out.append(
            StepResult(
                "ract --version",
                FAILED,
                f"want {version}; got " + first_useful_line(proc.stdout + proc.stderr),
            )
        )

    proc = _ract(venv, ["--help"], env, workdir)
    if proc.returncode == 0 and "usage" in proc.stdout.lower():
        out.append(StepResult("ract --help", OK))
    else:
        out.append(
            StepResult(
                "ract --help", FAILED, first_useful_line(proc.stdout + proc.stderr)
            )
        )

    proc = _ract(venv, ["setup", "--print-defaults"], env, workdir)
    if proc.returncode == 0 and proc.stdout.strip():
        out.append(StepResult("ract setup --print-defaults", OK))
    else:
        out.append(
            StepResult(
                "ract setup --print-defaults",
                FAILED,
                first_useful_line(proc.stdout + proc.stderr),
            )
        )
    return out


SCENARIO_ANSWER = "add() is wrong: it returns a - b."


def write_workspace(ws: Path, base_url: str, venv: Path) -> None:
    """A tiny project, with a minimal ract.yaml that points at *base_url*."""
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "calc.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (ws / "ract.yaml").write_text(
        "project:\n  name: demo\n\n"
        "manager_provider: local\n\n"
        "providers:\n"
        "  local:\n"
        "    adapter: local_http\n"
        f"    url: {base_url}\n"
        "    model: fake-coder\n\n"
        "prompts_dir: prompts\n",
        encoding="utf-8",
    )
    (ws / "prompts").mkdir()
    # The planning prompt as the installed wheel ships it.
    shipped = next(
        (venv / ("Lib" if os.name == "nt" else "lib")).rglob(
            "ract/default_prompts/manager.txt"
        ),
        None,
    )
    if shipped is None:
        raise FileNotFoundError("manager.txt is not in the installed package")
    shutil.copy(shipped, ws / "prompts" / "manager.txt")
    subprocess.run(
        ["git", "init", "-q"], cwd=ws, capture_output=True, check=False, timeout=60
    )


def write_scenario(path: Path) -> None:
    turns = [
        {
            "reply": {
                "kind": "text",
                "content": json.dumps(
                    {"tool": "read_file", "arguments": {"path": "src/calc.py"}}
                ),
            }
        },
        {
            "reply": {
                "kind": "text",
                "content": json.dumps({"final": SCENARIO_ANSWER}),
            }
        },
    ]
    path.write_text(
        json.dumps({"name": "clean_install", "model": "fake-coder", "turns": turns}),
        encoding="utf-8",
    )


def start_fake_server(
    scenario: Path, env: dict[str, str]
) -> tuple[subprocess.Popen[str], str]:
    """Start the fake model server on 127.0.0.1; return the process and URL."""
    proc = subprocess.Popen(
        [
            sys.executable,
            "-u",
            "-m",
            "tests.fixtures.fake_model_server",
            "--scenario",
            str(scenario),
        ],
        cwd=REPO,
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        **_group_kwargs(),
    )
    try:
        return proc, wait_for_url(proc, 30)
    except BaseException:
        stop_process(proc)
        raise


def wait_for_url(proc: subprocess.Popen[str], timeout: float) -> str:
    """The server's URL from its output, within *timeout* seconds in all.

    A reader thread takes every line, so a quiet server cannot hold the
    deadline hostage and a chatty one cannot fill the pipe afterwards.
    """
    lines: queue.Queue[str | None] = queue.Queue()
    stdout = proc.stdout
    if stdout is None:
        raise CannotRun("the fake model server has no output to read")

    def pump() -> None:
        try:
            while True:
                line = stdout.readline()
                if not line:
                    break
                lines.put(line)
        except (OSError, ValueError) as exc:
            print(f"[clean_install_check] server output ended: {exc}", flush=True)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        try:
            line = lines.get(timeout=min(left, 0.2))
        except queue.Empty:
            continue
        if line is None:
            break
        m = re.search(r"(http://127\.0\.0\.1:\d+)", line)
        if m:
            return m.group(1)
    raise CannotRun("the fake model server did not start")


def stop_process(proc: subprocess.Popen[str]) -> None:
    """Stop a process this script started, and its descendants."""
    kill_tree(proc)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired as exc:
        print(f"[clean_install_check] server did not exit: {exc}", flush=True)
    if proc.stdout is not None:
        try:
            proc.stdout.close()
        except (OSError, ValueError) as exc:
            print(f"[clean_install_check] closing server output: {exc}", flush=True)


def step_doctor_and_ask(
    venv: Path, workdir: Path, env: dict[str, str], scenario: Path
) -> list[StepResult]:
    out: list[StepResult] = []
    server: subprocess.Popen[str] | None = None
    try:
        server, url = start_fake_server(scenario, env)
        ws = workdir / "project"
        write_workspace(ws, url, venv)
        # Plain `ract doctor` reads the config only; the provider ping is
        # opt-in (--check-providers) and is not used here. The verb comes
        # first: after a flag, a verb word is read as a task to plan.
        proc = _ract(venv, ["doctor", "--config", "ract.yaml"], env, ws)
        text = proc.stdout + proc.stderr
        if proc.returncode == 0 and "Traceback" not in text:
            out.append(StepResult("ract doctor", OK))
        else:
            out.append(StepResult("ract doctor", FAILED, first_useful_line(text)))
        proc = _ract(
            venv,
            ["--config", "ract.yaml", "-p", "--ask", "is add() correct?"],
            env,
            ws,
        )
        text = proc.stdout + proc.stderr
        if proc.returncode == 0 and SCENARIO_ANSWER in proc.stdout:
            out.append(StepResult("ract -p --ask", OK))
        else:
            out.append(
                StepResult(
                    "ract -p --ask",
                    FAILED,
                    f"exit {proc.returncode}: " + first_useful_line(text),
                )
            )
    finally:
        if server is not None:
            stop_process(server)
    return out


def _norm(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def step_files_match(venv: Path, env: dict[str, str], cwd: Path) -> StepResult:
    """Every installed file of the package equals the tree's file."""
    proc = run(
        [
            str(venv_python(venv)),
            "-I",
            "-c",
            "import ract,sys;print(ract.__file__)",
        ],
        env=env,
        cwd=cwd,
    )
    if proc.returncode != 0:
        return StepResult(
            "installed files match", FAILED, first_useful_line(proc.stderr)
        )
    installed = Path(proc.stdout.strip()).parent
    if REPO in installed.parents:
        return StepResult(
            "installed files match", FAILED, "ract is imported from the tree"
        )
    if not inside(installed, venv):
        return StepResult(
            "installed files match", FAILED, "ract is not inside the new venv"
        )
    return compare_trees(REPO / "src" / "ract", installed)


def inside(path: Path, root: Path) -> bool:
    """True when *path* is under *root*, after resolving links."""
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


_IGNORED_NAMES = {".DS_Store", "Thumbs.db"}


def _package_files(root: Path) -> list[Path]:
    """Every file of the package: code and data, never caches."""
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file()
        and "__pycache__" not in p.parts
        and p.suffix != ".pyc"
        and p.name not in _IGNORED_NAMES
    )


def compare_trees(tree: Path, installed: Path) -> StepResult:
    """Every file of the tree's package (data included) equals the installed one."""
    differ: list[str] = []
    missing: list[str] = []
    checked = 0
    for src in _package_files(tree):
        rel = src.relative_to(tree)
        dst = installed / rel
        if not dst.is_file():
            missing.append(rel.as_posix())
        elif _norm(dst.read_bytes()) != _norm(src.read_bytes()):
            differ.append(rel.as_posix())
        checked += 1
    extra = [
        p.relative_to(installed).as_posix()
        for p in _package_files(installed)
        if not (tree / p.relative_to(installed)).is_file()
    ]
    if checked == 0:
        return StepResult("installed files match", FAILED, "no files were compared")
    problems = []
    if missing:
        problems.append(f"{len(missing)} missing (first {missing[0]})")
    if differ:
        problems.append(f"{len(differ)} differ (first {differ[0]})")
    if extra:
        problems.append(f"{len(extra)} extra (first {extra[0]})")
    if problems:
        return StepResult("installed files match", FAILED, "; ".join(problems))
    return StepResult("installed files match", OK, f"{checked} files equal")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def run_all(
    results: list[StepResult], wheelhouse_arg: str | None, keep: bool
) -> list[StepResult]:
    """Run every step, appending to *results* so a stop keeps what ran."""
    guard_environment()
    preflight_build()
    wheelhouse = locate_wheelhouse(wheelhouse_arg)
    base = Path(tempfile.mkdtemp(prefix="ract_clean_install_")).resolve()
    if REPO in base.parents or base == REPO:
        shutil.rmtree(base, ignore_errors=True)
        raise CannotRun("the temp folder is inside the repository")
    try:
        env = clean_env(base / "home", base / "pipcache")
        dist = base / "dist"
        work = base / "work"
        dist.mkdir()
        work.mkdir()
        results.extend(step_build(dist, env))
        if any(r.status == FAILED for r in results):
            return results
        wheel = sorted(dist.glob("ract-*.whl"))[0]
        venv = base / "venv"
        results.append(step_venv(venv, env, work))
        if results[-1].status != OK:
            return results
        results.append(step_install(venv, wheel, wheelhouse, env, work))
        if results[-1].status != OK:
            return results
        results.extend(step_cli(venv, work, env, read_version()))
        scenario = base / "scenario.json"
        write_scenario(scenario)
        results.extend(step_doctor_and_ask(venv, work, env, scenario))
        results.append(step_files_match(venv, env, work))
        return results
    finally:
        if keep:
            print(f"kept: {base}")
        else:
            results.append(remove_tree(base))


def _make_writable(root: Path) -> None:
    """Clear read-only bits (git leaves some) so removal can work.

    A link or a Windows junction is never followed or entered: a venv's
    python is a link to the base interpreter, which must not be touched.
    """
    isjunction = getattr(os.path, "isjunction", lambda _path: False)

    def foreign(path: str) -> bool:
        return os.path.islink(path) or bool(isjunction(path))

    for dirpath, dirs, files in os.walk(root, topdown=True):
        dirs[:] = [d for d in dirs if not foreign(os.path.join(dirpath, d))]
        for name in dirs + files:
            path = os.path.join(dirpath, name)
            if foreign(path):
                continue
            try:
                os.chmod(path, 0o700)
            except OSError:
                continue


def remove_tree(base: Path) -> StepResult:
    """Remove the temp folder; say so plainly when it cannot be removed."""
    try:
        _make_writable(base)
        shutil.rmtree(base)
    except OSError as exc:
        return StepResult(CLEANUP_STEP, FAILED, f"could not remove {base}: {exc}")
    if base.exists():
        return StepResult(CLEANUP_STEP, FAILED, f"{base} is still there")
    return StepResult(CLEANUP_STEP, OK)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install RACT from a built wheel into a clean venv, offline."
    )
    parser.add_argument("--wheelhouse", help="folder with a wheel per dependency")
    parser.add_argument("--keep", action="store_true", help="keep the temp folder")
    args = parser.parse_args(argv)
    results: list[StepResult] = []
    try:
        run_all(results, args.wheelhouse, args.keep)
    except CannotRun as exc:
        results.append(StepResult("setup", CANNOT, str(exc)))
    except subprocess.TimeoutExpired as exc:
        results.append(StepResult("run", FAILED, f"timed out: {exc.cmd}"))
    except Exception as exc:
        results.append(
            StepResult("run", CANNOT, first_useful_line(f"{type(exc).__name__}: {exc}"))
        )
    print(format_report(results))
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
# RACT v0.7.0 - Evidence and Replay
