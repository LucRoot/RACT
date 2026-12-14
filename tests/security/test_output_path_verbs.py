"""Verbs that write a file or a new name, with no person at a terminal.

``trace anchor`` writes only where the shared output check allows, the new
name of ``refactor`` and ``rename`` is a plain identifier and a refactor
leaves protected files alone, and the coverage badge goes through the same
output check as every other file a caller names.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ract import terminal_gate
from ract.trace import run_trace, sink
from ract.trace.cli_trace import _trace_command

RUN = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        folder = tmp_path / "homes" / name.lower()
        folder.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(folder))
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: False)
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "ract.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.chdir(folder)
    return folder


# ------------------------------------------------------------- trace anchor


def _make_trace(folder: Path) -> None:
    sink.clear_writer()
    with run_trace.run_trace(folder, RUN):
        for index in range(3):
            sink.emit("prompt.sent", {"n": index})
    sink.clear_writer()


@pytest.mark.parametrize("name", ["AGENTS.md", "conftest.py", "AGENTS.md."])
def test_anchor_refuses_a_protected_file(
    repo: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    _make_trace(repo)
    assert _trace_command(["anchor", RUN, name]) == 2
    assert not (repo / name).exists()
    assert "[ract]" in capsys.readouterr().err


def test_anchor_refuses_a_folder_outside_the_current_one(
    repo: Path, tmp_path: Path
) -> None:
    _make_trace(repo)
    outside = tmp_path / "outside"
    outside.mkdir()
    assert _trace_command(["anchor", RUN, str(outside / "a.json")]) == 2
    assert not (outside / "a.json").exists()


def test_anchor_still_writes_a_plain_file_in_the_current_folder(repo: Path) -> None:
    _make_trace(repo)
    assert _trace_command(["anchor", RUN, "run.anchor.json"]) == 0
    assert json.loads((repo / "run.anchor.json").read_text(encoding="utf-8"))


# ------------------------------------------------- refactor and rename verbs

_BAD_NAMES = [
    "__import__('os').system('calc')",
    "class",
    "a b",
    "a;b",
    "x.y",
    "1abc",
    chr(0xFF41),
]


def _source(repo: Path) -> Path:
    path = repo / "m.py"
    path.write_text("def old_fn():\n    return 1\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("new", _BAD_NAMES)
def test_refactor_refuses_a_new_name_that_is_not_an_identifier(
    repo: Path, capsys: pytest.CaptureFixture[str], new: str
) -> None:
    from ract.cli import main

    source = _source(repo)
    before = source.read_bytes()
    assert main(["refactor", "--old", "old_fn", "--new", new]) == 2
    err = capsys.readouterr().err
    assert err.startswith("[ract]")
    assert len(err.strip().splitlines()) == 1
    assert source.read_bytes() == before


@pytest.mark.parametrize("new", _BAD_NAMES)
def test_rename_refuses_a_new_name_that_is_not_an_identifier(
    repo: Path, capsys: pytest.CaptureFixture[str], new: str
) -> None:
    from ract.cli import main

    source = _source(repo)
    code = main(
        ["rename", "preview", "--old", "old_fn", "--new", new, "--file", "m.py"]
    )
    assert code == 2
    assert capsys.readouterr().err.startswith("[ract]")
    assert source.read_text(encoding="utf-8").startswith("def old_fn")


def test_refactor_with_a_plain_name_still_works(repo: Path) -> None:
    from ract.cli import main

    source = _source(repo)
    assert main(["refactor", "--old", "old_fn", "--new", "new_fn"]) == 0
    assert "def new_fn" in source.read_text(encoding="utf-8")


def test_refactor_leaves_a_protected_file_alone_without_a_person(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.cli import main

    source = _source(repo)
    conftest = repo / "conftest.py"
    conftest.write_text("def old_fn():\n    return 2\n", encoding="utf-8")
    before = conftest.read_bytes()
    assert main(["refactor", "--old", "old_fn", "--new", "new_fn"]) == 2
    assert capsys.readouterr().err.startswith("[ract]")
    assert conftest.read_bytes() == before
    assert "def old_fn" in source.read_text(encoding="utf-8")


def test_refactor_may_touch_a_protected_file_for_a_person(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.cli import main

    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: True)
    conftest = repo / "conftest.py"
    conftest.write_text("def old_fn():\n    return 2\n", encoding="utf-8")
    assert main(["refactor", "--old", "old_fn", "--new", "new_fn"]) == 0
    assert "def new_fn" in conftest.read_text(encoding="utf-8")


def test_a_dry_run_names_nothing_to_write_and_is_not_refused_for_a_file(
    repo: Path,
) -> None:
    from ract.cli import main

    _source(repo)
    (repo / "conftest.py").write_text("def old_fn():\n    pass\n", encoding="utf-8")
    code = main(["refactor", "--old", "old_fn", "--new", "new_fn", "--dry-run"])
    assert code == 0


# ------------------------------------------------------------ coverage badge


def _badge_config(repo: Path, badge_path: str) -> None:
    (repo / "ract.yaml").write_text(
        f"coverage_gate:\n  badge_path: {badge_path}\n", encoding="utf-8"
    )


def _fake_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    from ract import coverage_delta

    class _Ok:
        def is_ok(self) -> bool:
            return True

        def unwrap(self) -> SimpleNamespace:
            return SimpleNamespace(percent_covered=88.0)

    monkeypatch.setattr(coverage_delta, "run_snapshot", lambda *a, **k: _Ok())


@pytest.mark.parametrize("badge", ["AGENTS.md", "conftest.py", "AGENTS.md."])
def test_the_configured_badge_path_cannot_be_a_protected_file(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    badge: str,
) -> None:
    from ract.cli import main

    _fake_snapshot(monkeypatch)
    _badge_config(repo, badge)
    assert main(["coverage", "badge"]) == 2
    assert "[ract]" in capsys.readouterr().err
    assert not (repo / badge).exists()


def test_the_configured_badge_path_cannot_leave_the_project(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ract.cli import main

    _fake_snapshot(monkeypatch)
    _badge_config(repo, "../outside/badge.json")
    (tmp_path / "outside").mkdir()
    assert main(["coverage", "badge"]) == 2
    assert not (tmp_path / "outside" / "badge.json").exists()


def test_the_configured_badge_path_may_name_a_plain_file(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.cli import main

    _fake_snapshot(monkeypatch)
    _badge_config(repo, "docs/coverage-badge.json")
    assert main(["coverage", "badge"]) == 0
    assert (repo / "docs" / "coverage-badge.json").is_file()


# -------------------------------------------------------------- docs generate


def _docs_project(repo: Path, module: str) -> None:
    target = repo / module
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('"""A module."""\n\n\ndef f():\n    """Do it."""\n', "utf-8")


@pytest.mark.parametrize("module", ["claude.py", "sub/agents.py", "AGENTS.py"])
def test_docs_generate_refuses_a_protected_name_without_a_person(
    repo: Path, capsys: pytest.CaptureFixture[str], module: str
) -> None:
    from ract.cli import main

    _docs_project(repo, module)
    assert main(["docs", "generate"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("[ract]")
    assert len(err.strip().splitlines()) == 1
    assert not (repo / "docs").exists()


def test_docs_generate_writes_a_plain_module_without_a_person(repo: Path) -> None:
    from ract.cli import main

    _docs_project(repo, "tool.py")
    assert main(["docs", "generate"]) == 0
    assert (repo / "docs" / "api" / "tool.md").is_file()


def test_docs_generate_is_not_checked_for_a_person(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.cli import main

    monkeypatch.setattr(terminal_gate, "stream_is_console", lambda stream: True)
    _docs_project(repo, "tool.py")
    assert main(["docs", "generate"]) == 0
    assert (repo / "docs" / "api" / "tool.md").is_file()


def test_the_badge_path_checked_is_the_path_written(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import coverage_delta, output_path
    from ract.cli import main

    _fake_snapshot(monkeypatch)
    sub = repo / "sub"
    sub.mkdir()
    (sub / "ract.yaml").write_text(
        "coverage_gate:\n  badge_path: out/badge.json\n", encoding="utf-8"
    )
    elsewhere = repo / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    checked: list[Path] = []
    written: list[Path] = []
    real = output_path.output_problem

    def spy_check(target: Path, *a: object, **k: object) -> str:
        checked.append(Path(target))
        return real(target, *a, **k)

    real_save = coverage_delta.save_coverage_badge

    def spy_save(snapshot: object, target: Path) -> Path:
        written.append(Path(target))
        return real_save(snapshot, target)

    monkeypatch.setattr(output_path, "output_problem", spy_check)
    monkeypatch.setattr(coverage_delta, "save_coverage_badge", spy_save)
    assert main(["coverage", "badge", "--config", str(sub / "ract.yaml")]) == 0
    assert len(checked) == 1 and len(written) == 1
    assert checked[0] == written[0] == sub.resolve() / "out" / "badge.json"
    assert written[0].is_file()
    assert not (elsewhere / "out").exists()


def test_a_typed_badge_output_is_judged_where_it_is_written(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.cli import main

    _fake_snapshot(monkeypatch)
    hooks = repo / "sub" / ".githooks"
    hooks.mkdir(parents=True)
    (repo / "sub" / "ract.yaml").write_text("{}\n", encoding="utf-8")
    code = main(
        [
            "coverage",
            "badge",
            "--config",
            str(repo / "sub" / "ract.yaml"),
            "--output",
            ".githooks/pre-commit",
        ]
    )
    assert code == 2
    assert not (hooks / "pre-commit").exists()
