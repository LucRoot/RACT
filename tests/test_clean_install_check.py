"""The clean install check: report, exit codes and guards, with no build.

``scripts/clean_install_check.py`` builds a wheel, installs it into a fresh
environment and runs the installed ``ract``. These tests cover only its own
logic with made-up step results; none of them builds, installs or starts a
process.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "clean_install_check", _ROOT / "scripts" / "clean_install_check.py"
)
assert _spec is not None and _spec.loader is not None
cic = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("clean_install_check", cic)
_spec.loader.exec_module(cic)

S = cic.StepResult


def _all_required(status: str = cic.OK) -> list:
    return [S(name, status) for name in cic.REQUIRED_STEPS]


def test_the_required_steps_are_named() -> None:
    assert set(cic.REQUIRED_STEPS) == {
        "build wheel",
        "fresh venv",
        "install wheel",
        "ract --version",
        "ract --help",
        "ract setup --print-defaults",
        "ract doctor",
        "ract -p --ask",
        "installed files match",
    }
    assert "build sdist" not in cic.REQUIRED_STEPS


def test_all_steps_ok_exits_zero() -> None:
    assert cic.exit_code(_all_required()) == 0


def test_a_skipped_sdist_is_optional_and_does_not_fail_the_run() -> None:
    results = [*_all_required(), S("build sdist", cic.SKIPPED, "no build")]
    assert cic.exit_code(results) == 0
    report = cic.format_report(results)
    assert "optional" in report


def test_a_skipped_required_step_is_not_a_pass() -> None:
    results = _all_required()
    results[3] = S(results[3].name, cic.SKIPPED, "skipped")
    assert cic.exit_code(results) == 1


def test_a_required_step_that_never_ran_is_not_a_pass() -> None:
    results = [r for r in _all_required() if r.name != "ract doctor"]
    assert cic.exit_code(results) == 2
    assert "ract doctor" in cic.format_report(results)


def test_a_failed_cleanup_makes_the_run_fail() -> None:
    results = [*_all_required(), S("clean up", cic.FAILED, "locked")]
    assert cic.exit_code(results) == 1


def test_a_failed_step_exits_one() -> None:
    results = [S("build wheel", cic.OK), S("ract --version", cic.FAILED, "bad")]
    assert cic.exit_code(results) == 1
    assert cic.exit_code([*_all_required(), S("build sdist", cic.FAILED, "x")]) == 1


def test_a_failure_wins_over_a_stop() -> None:
    results = [S("a", cic.CANNOT, "x"), S("b", cic.FAILED, "y")]
    assert cic.exit_code(results) == 1


def test_a_check_that_could_not_run_exits_two() -> None:
    assert cic.exit_code([S("setup", cic.CANNOT, "missing")]) == 2


def test_no_steps_is_not_a_pass() -> None:
    assert cic.exit_code([]) == 2


@pytest.mark.parametrize("width", [80, 60, 40])
def test_the_report_fits_the_width_and_is_plain(width: int) -> None:
    long = "x" * 200 + " " + "word " * 40
    results = [
        S("build wheel", cic.OK, "ract-0.7.0-py3-none-any.whl"),
        S("ract setup --print-defaults", cic.FAILED, long),
        S("setup", cic.CANNOT, "no wheel in the wheelhouse for: " + long),
    ]
    report = cic.format_report(results, width)
    for line in report.splitlines():
        assert len(line) <= width, line
    assert "\x1b" not in report
    assert "—" not in report and "–" not in report


def test_the_report_names_each_step_and_the_first_useful_line() -> None:
    report = cic.format_report(
        [S("build wheel", cic.OK), S("ract doctor", cic.FAILED, "boom here")]
    )
    assert "ok: build wheel" in report
    assert "FAILED: ract doctor" in report
    assert "boom here" in report
    assert "FAILED." in report


def test_the_report_says_when_it_could_not_run() -> None:
    report = cic.format_report([S("setup", cic.CANNOT, "hatchling missing")])
    assert "hatchling missing" in report
    assert "could not run" in report


def test_it_refuses_with_the_repository_on_the_path() -> None:
    with pytest.raises(cic.CannotRun, match="sys.path"):
        cic.guard_environment([str(_ROOT / "src")], {})
    with pytest.raises(cic.CannotRun, match="sys.path"):
        cic.guard_environment([str(_ROOT)], {})


def test_it_refuses_with_the_repository_in_pythonpath() -> None:
    with pytest.raises(cic.CannotRun, match="PYTHONPATH"):
        cic.guard_environment([], {"PYTHONPATH": str(_ROOT / "src")})


def test_it_accepts_a_path_without_the_repository(tmp_path: Path) -> None:
    cic.guard_environment([str(tmp_path), str(_ROOT / "scripts")], {})


def test_the_environment_drops_the_repository_proxy_and_ract_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(_ROOT / "src"))
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:1")
    monkeypatch.setenv("RACT_TIER_3_ENABLED", "1")
    monkeypatch.setenv("PIP_INDEX_URL", "http://index.invalid/")
    env = cic.clean_env(tmp_path / "home", tmp_path / "cache")
    assert "PYTHONPATH" not in env
    assert "HTTPS_PROXY" not in env
    assert "RACT_TIER_3_ENABLED" not in env
    assert "PIP_INDEX_URL" not in env
    assert env["PIP_NO_INDEX"] == "1"
    assert env["PIP_CONFIG_FILE"] == os.devnull
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_STATE_HOME"):
        assert Path(env[name]).is_relative_to(tmp_path)


def test_missing_wheels_are_named_exactly(tmp_path: Path) -> None:
    (tmp_path / "PyYAML-6.0.2-cp312-cp312-win_amd64.whl").write_bytes(b"")
    (tmp_path / "tree_sitter-0.25.0-cp312-abi3-win_amd64.whl").write_bytes(b"")
    needed = ["pyyaml", "tree-sitter", "httpx", "zstandard"]
    assert cic.missing_wheels(needed, tmp_path) == ["httpx", "zstandard"]
    assert cic.missing_wheels(needed, tmp_path / "nope") == sorted(needed)


def test_requirements_are_read_from_the_wheel_metadata(tmp_path: Path) -> None:
    import zipfile

    wheel = tmp_path / "ract-0.0.0-py3-none-any.whl"
    meta = (
        "Metadata-Version: 2.1\nName: ract\nVersion: 0.0.0\n"
        "Requires-Dist: pyyaml>=6.0\n"
        "Requires-Dist: Tree_Sitter<0.27,>=0.23\n"
        'Requires-Dist: pytest>=8.0; extra == "dev"\n'
    )
    with zipfile.ZipFile(wheel, "w") as zf:
        zf.writestr("ract-0.0.0.dist-info/METADATA", meta)
    assert cic.wheel_requirements(wheel) == ["pyyaml", "tree-sitter"]


def test_a_missing_wheelhouse_is_a_stop_not_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RACT_WHEELHOUSE", raising=False)
    with pytest.raises(cic.CannotRun, match="wheelhouse"):
        cic.locate_wheelhouse(None)
    with pytest.raises(cic.CannotRun, match="does not exist"):
        cic.locate_wheelhouse(str(tmp_path / "none"))
    assert cic.locate_wheelhouse(str(tmp_path)) == tmp_path.resolve()


def test_main_exits_two_and_says_why_when_the_guard_trips(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # pytest runs with the tree's src on the path, so the real guard trips.
    monkeypatch.setattr(sys, "path", [str(_ROOT / "src"), *sys.path])
    assert cic.main([]) == 2
    out = capsys.readouterr().out
    assert "sys.path" in out
    assert "could not run" in out


def test_a_pip_config_file_in_the_environment_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PIP_CONFIG_FILE", str(tmp_path / "pip.ini"))
    env = cic.clean_env(tmp_path / "home", tmp_path / "cache")
    assert env["PIP_CONFIG_FILE"] == os.devnull


def _capture(monkeypatch: pytest.MonkeyPatch) -> list:
    calls: list = []

    def fake_run(args: list, *, env: dict, cwd: Path, timeout: int = 1):  # type: ignore[no-untyped-def]
        calls.append((list(args), dict(env)))
        return subprocess.CompletedProcess(args, 1, "", "boom")

    monkeypatch.setattr(cic, "run", fake_run)
    return calls


def test_pip_wheel_gets_no_index_and_no_pip_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture(monkeypatch)
    env = cic.clean_env(tmp_path / "home", tmp_path / "cache")
    cic.step_build(tmp_path, env)
    args, seen = calls[0]
    assert "wheel" in args and "--no-index" in args
    assert seen["PIP_CONFIG_FILE"] == os.devnull


def test_pip_install_gets_no_index_and_no_pip_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _capture(monkeypatch)
    monkeypatch.setattr(cic, "wheel_requirements", lambda w: [])
    env = cic.clean_env(tmp_path / "home", tmp_path / "cache")
    cic.step_install(tmp_path / "v", tmp_path / "ract-0.whl", tmp_path, env, tmp_path)
    args, seen = calls[0]
    assert "install" in args and "--no-index" in args
    assert seen["PIP_CONFIG_FILE"] == os.devnull


class _FakeStdout:
    """A stdout whose readline blocks for a while, then ends."""

    def __init__(self, lines: list, delay: float) -> None:
        self.lines = list(lines)
        self.delay = delay
        self.closed = False

    def readline(self) -> str:
        if self.delay:
            time.sleep(self.delay)
            self.delay = 0
        return self.lines.pop(0) if self.lines else ""

    def close(self) -> None:
        self.closed = True


class _FakeProc:
    def __init__(self, stdout: _FakeStdout) -> None:
        self.stdout = stdout
        self.pid = 4242

    def poll(self) -> int | None:
        return None


def test_the_startup_deadline_holds_while_waiting_for_the_first_line() -> None:
    proc = _FakeProc(_FakeStdout([], delay=5))
    start = time.monotonic()
    with pytest.raises(cic.CannotRun, match="did not start"):
        cic.wait_for_url(proc, 0.5)  # type: ignore[arg-type]
    assert time.monotonic() - start < 3


def test_the_url_is_read_and_the_pipe_keeps_being_drained() -> None:
    out = _FakeStdout(["noise\n", "serving http://127.0.0.1:5555 now\n", "more\n"], 0)
    proc = _FakeProc(out)
    assert cic.wait_for_url(proc, 5) == "http://127.0.0.1:5555"  # type: ignore[arg-type]
    deadline = time.monotonic() + 3
    while out.lines and time.monotonic() < deadline:
        time.sleep(0.05)
    assert out.lines == []


def test_stop_uses_a_tree_kill_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list = []
    monkeypatch.setattr(cic, "_is_windows", lambda: True)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, **kw: (
            seen.append(list(args)) or subprocess.CompletedProcess(args, 0, "", "")
        ),
    )

    class P:
        pid = 77
        stdout = None

        def poll(self) -> int | None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

    cic.stop_process(P())  # type: ignore[arg-type]
    assert seen == [["taskkill", "/T", "/F", "/PID", "77"]]


def test_stop_terminates_then_kills_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cic, "_is_windows", lambda: False)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: seen.append(sig), raising=False)
    seen: list = []

    class P:
        pid = 78
        stdout = None
        calls = 0

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            seen.append("terminate")

        def kill(self) -> None:
            seen.append("kill")

        def wait(self, timeout: float | None = None) -> int:
            P.calls += 1
            if P.calls == 1:
                raise subprocess.TimeoutExpired("x", 1)
            return 0

    cic.stop_process(P())  # type: ignore[arg-type]
    assert "kill" in seen or len(seen) >= 2


def test_the_group_is_killed_even_when_the_leader_exits_on_terminate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal

    monkeypatch.setattr(cic, "_is_windows", lambda: False)
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    sent: list = []
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: sent.append(sig), raising=False)

    class P:
        pid = 79
        stdout = None

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            sent.append("terminate")

        def kill(self) -> None:
            sent.append("kill")

        def wait(self, timeout: float | None = None) -> int:
            return 0

    cic.kill_tree(P())  # type: ignore[arg-type]
    assert sent[0] == signal.SIGTERM
    assert signal.SIGKILL in sent


def test_the_group_is_killed_when_the_leader_already_exited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal

    monkeypatch.setattr(cic, "_is_windows", lambda: False)
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    sent: list = []
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: sent.append(sig), raising=False)

    class P:
        pid = 80
        stdout = None

        def poll(self) -> int | None:
            return 0

        def terminate(self) -> None:
            sent.append("terminate")

        def kill(self) -> None:
            sent.append("kill")

        def wait(self, timeout: float | None = None) -> int:
            return 0

    cic.kill_tree(P())  # type: ignore[arg-type]
    assert signal.SIGKILL in sent


def test_making_files_writable_never_enters_a_junction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "plain.txt").write_text("x", encoding="utf-8")
    walked: list = []

    def walk(root: str, topdown: bool = True):  # noqa: ANN202
        dirs = ["outside"]
        yield (str(tmp_path), dirs, ["plain.txt"])
        walked.append(list(dirs))
        for name in dirs:
            yield (str(tmp_path / name), [], ["far.txt"])

    monkeypatch.setattr(os, "walk", walk)
    monkeypatch.setattr(
        os.path, "isjunction", lambda p: os.path.basename(p) == "outside", raising=False
    )
    touched: list = []
    monkeypatch.setattr(os, "chmod", lambda p, mode, **kw: touched.append(str(p)))

    cic._make_writable(tmp_path)

    assert walked == [[]]
    assert not any("outside" in p for p in touched)
    assert str(tmp_path / "plain.txt") in touched


def test_making_files_writable_never_follows_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "plain.txt").write_text("x", encoding="utf-8")
    link = tmp_path / "python"
    real_islink = os.path.islink
    monkeypatch.setattr(
        os,
        "walk",
        lambda root, topdown=True: iter([(str(tmp_path), [], ["plain.txt", "python"])]),
    )
    monkeypatch.setattr(
        os.path,
        "islink",
        lambda p: os.path.basename(p) == "python" or real_islink(p),
    )
    touched: list = []
    monkeypatch.setattr(os, "chmod", lambda p, mode, **kw: touched.append(p))

    cic._make_writable(tmp_path)

    assert str(link) not in [str(p) for p in touched]
    assert str(tmp_path / "plain.txt") in [str(p) for p in touched]


def test_a_timed_out_child_gets_a_tree_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list = []
    real = cic.kill_tree

    def spy(proc: subprocess.Popen) -> None:  # type: ignore[type-arg]
        killed.append(proc.pid)
        real(proc)

    monkeypatch.setattr(cic, "kill_tree", spy)
    with pytest.raises(subprocess.TimeoutExpired):
        cic.run(
            [sys.executable, "-c", "import time;time.sleep(60)"],
            env=dict(os.environ),
            cwd=Path.cwd(),
            timeout=1,
        )
    assert len(killed) == 1


def test_a_folder_that_cannot_be_removed_is_a_failed_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(path: object, *a: object, **k: object) -> None:
        raise PermissionError("locked")

    monkeypatch.setattr(cic.shutil, "rmtree", boom)
    (tmp_path / "x").mkdir()
    step = cic.remove_tree(tmp_path / "x")
    assert step.name == "clean up"
    assert step.status == cic.FAILED
    assert "locked" in step.detail


def test_a_folder_that_is_removed_is_an_ok_step(tmp_path: Path) -> None:
    (tmp_path / "x" / "y").mkdir(parents=True)
    (tmp_path / "x" / "y" / "f.txt").write_text("a", encoding="utf-8")
    assert cic.remove_tree(tmp_path / "x").status == cic.OK
    assert not (tmp_path / "x").exists()


def test_an_unexpected_error_is_reported_as_could_not_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("odd failure here")

    monkeypatch.setattr(cic, "run_all", boom)
    assert cic.main([]) == 2
    out = capsys.readouterr().out
    assert "odd failure here" in out
    assert "Traceback" not in out
    assert "could not run" in out


def _tree(root: Path, files: dict) -> None:
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)


def test_package_data_files_are_compared_too(tmp_path: Path) -> None:
    tree, inst = tmp_path / "tree", tmp_path / "inst"
    _tree(tree, {"a.py": b"x=1\n", "default_prompts/manager.txt": b"plan\n"})
    _tree(inst, {"a.py": b"x=1\r\n", "default_prompts/manager.txt": b"other\n"})
    step = cic.compare_trees(tree, inst)
    assert step.status == cic.FAILED
    assert "manager.txt" in step.detail
    _tree(inst, {"default_prompts/manager.txt": b"plan\r\n"})
    step = cic.compare_trees(tree, inst)
    assert step.status == cic.OK
    assert "2 files" in step.detail


def test_a_missing_data_file_fails(tmp_path: Path) -> None:
    tree, inst = tmp_path / "tree", tmp_path / "inst"
    _tree(tree, {"a.py": b"", "default_prompts/manager.txt": b"p"})
    _tree(inst, {"a.py": b""})
    step = cic.compare_trees(tree, inst)
    assert step.status == cic.FAILED and "missing" in step.detail


def test_comparing_zero_files_fails(tmp_path: Path) -> None:
    (tmp_path / "tree").mkdir()
    (tmp_path / "inst").mkdir()
    step = cic.compare_trees(tmp_path / "tree", tmp_path / "inst")
    assert step.status == cic.FAILED
    assert "no files" in step.detail


def test_a_verb_is_always_the_first_word_of_a_ract_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # After a flag, a verb word is read as a task to plan, so a call such
    # as `--config ract.yaml doctor` starts a model run instead of doctor.
    from ract.cli import CLI_VERBS

    calls: list[list[str]] = []

    def fake_ract(venv, args, env, cwd):  # type: ignore[no-untyped-def]
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 0, cic.SCENARIO_ANSWER, "")

    monkeypatch.setattr(cic, "_ract", fake_ract)
    monkeypatch.setattr(cic, "start_fake_server", lambda s, e: (None, "u"))
    monkeypatch.setattr(cic, "write_workspace", lambda ws, url, venv: None)
    cic.step_doctor_and_ask(tmp_path, tmp_path, {}, tmp_path / "s.json")
    assert ["doctor", "--config", "ract.yaml"] in calls
    for args in calls:
        verbs = [i for i, word in enumerate(args) if word in CLI_VERBS]
        assert verbs in ([], [0]), args


def test_the_installed_package_must_sit_inside_the_venv(tmp_path: Path) -> None:
    venv = tmp_path / "venv"
    (venv / "Lib" / "ract").mkdir(parents=True)
    assert cic.inside(venv / "Lib" / "ract", venv)
    assert not cic.inside(tmp_path / "elsewhere" / "ract", venv)
