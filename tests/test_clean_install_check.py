"""The clean install check: report, exit codes and guards, with no build.

``scripts/clean_install_check.py`` builds a wheel, installs it into a fresh
environment and runs the installed ``ract``. These tests cover only its own
logic with made-up step results; none of them builds, installs or starts a
process.
"""

from __future__ import annotations

import importlib.util
import sys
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


def test_all_steps_ok_exits_zero() -> None:
    results = [S("build wheel", cic.OK), S("install wheel", cic.OK)]
    assert cic.exit_code(results) == 0


def test_a_skipped_step_does_not_fail_the_run() -> None:
    results = [S("build wheel", cic.OK), S("build sdist", cic.SKIPPED, "no build")]
    assert cic.exit_code(results) == 0


def test_a_failed_step_exits_one() -> None:
    results = [S("build wheel", cic.OK), S("ract --version", cic.FAILED, "bad")]
    assert cic.exit_code(results) == 1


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
