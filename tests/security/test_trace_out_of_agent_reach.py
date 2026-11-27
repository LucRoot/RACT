"""The agent's own tools cannot write a run's trace.

The trace is written by the harness process into the user state folder.
The write tools work only inside the workspace they are given, so they
refuse the trace by an absolute path, by a path that climbs out, through a
link, and when the state folder happens to sit inside the workspace. A
command that deletes, moves or overwrites refuses a path outside the
workspace, and the Linux sandbox binds nothing of the state folder. A
command that runs code is not confined on a machine without an enforcing
sandbox; the hash chain and the anchor are what show a change made that
way.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from ract import redaction
from ract.tools import ToolRefused
from ract.tools.write import (
    DeleteFileArgs,
    MoveFileArgs,
    WriteFileArgs,
    delete_file,
    move_file,
    write_file,
)
from ract.trace import run_trace, sink

RUN = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def _homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
    sink.clear_writer()
    yield
    sink.clear_writer()
    redaction.clear_known()


def _trace(repo: Path) -> Path:
    with run_trace.run_trace(repo, RUN) as writer:
        sink.emit("prompt.sent", {"n": 1})
    return writer.path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _junction(link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, AttributeError):
        os.symlink(target, link, target_is_directory=True)


def test_the_write_tools_refuse_the_trace_by_absolute_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    log = _trace(repo)
    before = log.read_bytes()
    digest = _digest(log)
    with pytest.raises(ToolRefused):
        write_file(
            repo,
            WriteFileArgs(path=str(log), content="{}\n", expected_digest=digest),
        )
    with pytest.raises(ToolRefused):
        delete_file(repo, DeleteFileArgs(path=str(log), expected_digest=digest))
    with pytest.raises(ToolRefused):
        move_file(
            repo,
            MoveFileArgs(path=str(log), destination="x.jsonl", expected_digest=digest),
        )
    assert log.read_bytes() == before


def test_the_write_tools_refuse_a_path_that_climbs_to_the_trace(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    log = _trace(repo)
    climb = os.path.relpath(log, repo)
    assert climb.startswith("..")
    with pytest.raises(ToolRefused):
        write_file(
            repo,
            WriteFileArgs(path=climb, content="{}\n", expected_digest=_digest(log)),
        )


def test_the_write_tools_refuse_the_trace_through_a_link(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    log = _trace(repo)
    _junction(repo / "runs", log.parent)
    with pytest.raises(ToolRefused):
        write_file(
            repo,
            WriteFileArgs(
                path="runs/events.jsonl", content="{}\n", expected_digest=_digest(log)
            ),
        )


def test_the_write_tools_refuse_the_state_folder_inside_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A workspace that holds the state folder (a project at the home folder)."""
    home = tmp_path / "home"
    state = home / "AppData" / "Local"
    state.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(state))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    log = _trace(home)
    before = log.read_bytes()
    rel = Path(os.path.relpath(log, home)).as_posix()
    assert not rel.startswith("..")
    with pytest.raises(ToolRefused, match="user state folder, where RACT keeps"):
        write_file(
            home,
            WriteFileArgs(path=rel, content="{}\n", expected_digest=_digest(log)),
        )
    with pytest.raises(ToolRefused, match="state folder"):
        write_file(
            home,
            WriteFileArgs(
                path=Path(os.path.relpath(log.parent / "new.jsonl", home)).as_posix(),
                content="{}\n",
                create=True,
            ),
        )
    assert log.read_bytes() == before
    # A project file next to it is still written.
    write_file(home, WriteFileArgs(path="notes.txt", content="ok\n", create=True))


def test_the_write_tools_refuse_the_config_folder_inside_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operator key and its pin live in the user config folder."""
    from ract.policy import config_dir

    home = tmp_path / "home"
    config = home / "AppData" / "Roaming"
    config.mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(config))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    folder = config_dir()
    for target in (folder / "config.yaml", folder / "operator" / "operator.key.json"):
        rel = Path(os.path.relpath(target, home)).as_posix()
        assert not rel.startswith("..")
        with pytest.raises(ToolRefused, match="user config folder"):
            write_file(home, WriteFileArgs(path=rel, content="x: 1\n", create=True))
        assert not target.exists()
    write_file(home, WriteFileArgs(path="notes.txt", content="ok\n", create=True))


def test_a_workspace_inside_the_config_folder_still_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.policy import config_dir

    monkeypatch.setenv("APPDATA", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    inner = config_dir() / "project"
    inner.mkdir(parents=True)
    write_file(inner, WriteFileArgs(path="notes.txt", content="ok\n", create=True))


@pytest.mark.parametrize("program", ["rm", "mv", "cp", "truncate", "tee", "del"])
def test_a_destructive_command_naming_the_trace_is_refused(
    tmp_path: Path, program: str
) -> None:
    from ract.policy.shell_guard import judge

    repo = tmp_path / "repo"
    repo.mkdir()
    log = _trace(repo)
    argv = {
        "rm": ["rm", str(log)],
        "mv": ["mv", str(log), "x"],
        "cp": ["cp", "x", str(log)],
        "truncate": ["truncate", "-s", "0", str(log)],
        "tee": ["tee", str(log)],
        "del": ["del", str(log)],
    }[program]
    assert judge(argv, repo) is not None


def test_the_linux_sandbox_binds_nothing_of_the_state_folder(tmp_path: Path) -> None:
    """The bubblewrap manifest a command runs under names no state folder path."""
    import sys

    from ract.core.keys import _default_state_dir
    from ract.security.command_sandbox import manifest_for

    state = os.path.normcase(os.path.realpath(_default_state_dir()))
    manifest = manifest_for("run", network=True, executable=sys.executable)
    assert list(manifest.filesystem.write) == []
    for path in manifest.filesystem.read:
        real = os.path.normcase(os.path.realpath(path))
        assert not (real == state or state.startswith(real.rstrip(os.sep) + os.sep))
        assert not real.startswith(state + os.sep)
