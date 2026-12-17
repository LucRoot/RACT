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

Exit codes: 0 every step passed, 1 a step failed, 2 the check could not run.

    python scripts/clean_install_check.py [--wheelhouse DIR] [--keep]

Run it with a Python that does not have this repository on its path (not an
editable install of this tree, no PYTHONPATH entry for it).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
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


def exit_code(results: list[StepResult]) -> int:
    """0 when every step passed or was skipped, 1 on a failure, 2 if it could not run."""
    if any(r.status == FAILED for r in results):
        return 1
    if any(r.status == CANNOT for r in results):
        return 2
    if not results:
        return 2
    return 0


def format_report(results: list[StepResult], width: int = WIDTH) -> str:
    """A short plain report that fits *width* columns."""
    lines: list[str] = []
    for r in results:
        label = {OK: "ok", FAILED: "FAILED", SKIPPED: "skipped"}.get(r.status, "STOP")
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
    return subprocess.run(
        args,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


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
        out.append(StepResult("build sdist", SKIPPED, "'build' not installed"))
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
    server_env = dict(env)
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
        env=server_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        m = re.search(r"(http://127\.0\.0\.1:\d+)", line)
        if m:
            return proc, m.group(1)
        if proc.poll() is not None:
            break
    stop_process(proc)
    raise CannotRun("the fake model server did not start")


def stop_process(proc: subprocess.Popen[str]) -> None:
    """Stop a process this script started."""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
    if proc.stdout is not None:
        proc.stdout.close()


def step_doctor_and_ask(
    venv: Path, workdir: Path, env: dict[str, str], scenario: Path
) -> list[StepResult]:
    out: list[StepResult] = []
    server, url = start_fake_server(scenario, env)
    try:
        ws = workdir / "project"
        write_workspace(ws, url, venv)
        # Plain `ract doctor` reads the config only; the provider ping is
        # opt-in (--check-providers) and is not used here.
        proc = _ract(venv, ["--config", "ract.yaml", "doctor"], env, ws)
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
    tree = REPO / "src" / "ract"
    differ: list[str] = []
    missing: list[str] = []
    checked = 0
    for src in sorted(tree.rglob("*.py")):
        if "__pycache__" in src.parts:
            continue
        rel = src.relative_to(tree)
        dst = installed / rel
        if not dst.is_file():
            missing.append(rel.as_posix())
        elif _norm(dst.read_bytes()) != _norm(src.read_bytes()):
            differ.append(rel.as_posix())
        checked += 1
    extra = [
        p.relative_to(installed).as_posix()
        for p in installed.rglob("*.py")
        if "__pycache__" not in p.parts
        and not (tree / p.relative_to(installed)).is_file()
    ]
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
            shutil.rmtree(base, ignore_errors=True)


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
    print(format_report(results))
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
