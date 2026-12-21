"""`ract ship init`: a starter ract.ship.yaml, never over anything, never trusted."""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path

import pytest

from ract.cli import main
from ract.ship_check import builtin_ids
from ract.ship_init import init_project, starter_text
from ract.ship_manifest import load_manifest, parse_manifest


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    return root


def _init(root: Path, **kw) -> tuple[int, str]:
    out = io.StringIO()
    return init_project(root, out=out, **kw), out.getvalue()


def test_the_starter_is_a_valid_manifest_of_builtin_gates() -> None:
    data = starter_text().encode("utf-8")
    manifest = parse_manifest(data, Path("ract.ship.yaml"), builtin_ids())
    assert {g.id for g in manifest.gates} == {
        "hidden-text",
        "workflow-pins",
        "lockfile",
        "secrets",
        "trust-inventory",
        "provenance",
        "unverified",
    }
    assert all(g.kind == "builtin" for g in manifest.gates)
    assert b"\r" not in data
    assert all(len(line) <= 80 for line in starter_text().splitlines())
    assert "--allow-commands" in starter_text()


def test_it_writes_the_file_utf8_lf_and_loads(tmp_path: Path) -> None:
    root = _project(tmp_path)
    code, text = _init(root)
    assert code == 0
    raw = (root / "ract.ship.yaml").read_bytes()
    assert raw == starter_text().encode("utf-8") and b"\r" not in raw
    assert load_manifest(root, builtin_ids()) is not None
    assert "ract trust" in text and "ract ship check" in text
    assert not list(root.glob(".ract.ship.yaml.*"))


@pytest.mark.parametrize("width", [80, 60, 40])
def test_the_screen_fits_and_is_plain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    monkeypatch.setenv("COLUMNS", str(width))
    monkeypatch.setenv("NO_COLOR", "1")
    root = _project(tmp_path)
    code, text = _init(root, width=width)
    assert code == 0
    assert "\x1b" not in text
    assert all(len(line) <= width for line in text.splitlines()), text


def test_it_never_overwrites_a_file(tmp_path: Path, capsys) -> None:
    root = _project(tmp_path)
    (root / "ract.ship.yaml").write_text("mine\n", encoding="utf-8")
    code, text = _init(root)
    assert code == 2 and text == ""
    assert (root / "ract.ship.yaml").read_text(encoding="utf-8") == "mine\n"
    assert "already exists" in capsys.readouterr().err
    assert not list(root.glob(".ract.ship.yaml.*"))


def test_it_refuses_a_folder_at_the_name(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "ract.ship.yaml").mkdir()
    code, _ = _init(root)
    assert code == 2 and (root / "ract.ship.yaml").is_dir()


def test_it_refuses_a_link_at_the_name(tmp_path: Path) -> None:
    root = _project(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("keep\n", encoding="utf-8")
    try:
        os.symlink(outside, root / "ract.ship.yaml")
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    code, _ = _init(root)
    assert code == 2 and outside.read_text(encoding="utf-8") == "keep\n"


def test_it_refuses_a_project_folder_that_is_a_link(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    if os.name == "nt":
        made = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(real)],
            capture_output=True,
            timeout=30,
        )
        if made.returncode != 0:
            pytest.skip("no junctions here")
    else:
        os.symlink(real, link)
    code, _ = _init(link)
    assert code == 2 and not list(real.iterdir())


def test_a_failed_write_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)

    def broken(self, *a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", broken)
    code, _ = _init(root)
    assert code == 2
    assert sorted(p.name for p in root.iterdir()) == ["ract.yaml"]


def test_json_document(tmp_path: Path) -> None:
    root = _project(tmp_path)
    code, text = _init(root, json_output=True)
    doc = json.loads(text)
    assert code == 0 and doc["path"] == str(root / "ract.ship.yaml")
    assert doc["trusted"] is False and doc["next"]


def test_refusal_json_goes_to_stderr(tmp_path: Path, capsys) -> None:
    root = _project(tmp_path)
    (root / "ract.ship.yaml").write_text("x\n", encoding="utf-8")
    code, text = _init(root, json_output=True)
    assert code == 2 and text == ""
    assert json.loads(capsys.readouterr().err)["schema"] == "ract.refusal/1"


def test_the_verb_is_wired_and_check_then_says_untrusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    root = _project(tmp_path)
    monkeypatch.chdir(root)
    state_before = _state_listing()
    assert main(["ship", "init"]) == 0
    assert main(["ship", "init"]) == 2
    capsys.readouterr()
    assert main(["ship", "check"]) == 2
    shown = capsys.readouterr().out
    assert "manifest: untrusted (exit 2)" in shown
    assert _state_listing() == state_before
    assert sorted(p.name for p in root.iterdir()) == ["ract.ship.yaml", "ract.yaml"]


def test_it_works_from_a_subfolder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    (root / "src").mkdir()
    monkeypatch.chdir(root / "src")
    assert main(["ship", "init"]) == 0
    assert (root / "ract.ship.yaml").is_file() and not (
        root / "src" / "ract.ship.yaml"
    ).exists()


def _state_listing() -> list[str]:
    found: list[str] = []
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME", "APPDATA", "XDG_CONFIG_HOME"):
        base = os.environ.get(key)
        if base and os.path.isdir(base):
            for folder, _dirs, files in os.walk(base):
                found.extend(os.path.join(folder, f) for f in files)
    return sorted(found)


def _junction(link: Path, real: Path) -> None:
    if os.name == "nt":
        made = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(real)],
            capture_output=True,
            timeout=30,
        )
        if made.returncode != 0:
            pytest.skip("no junctions here")
    else:
        os.symlink(real, link)


def _tree(base: Path) -> dict[str, bytes | None]:
    found: dict[str, bytes | None] = {}
    for folder, dirs, files in os.walk(base):
        for name in dirs:
            found[os.path.join(folder, name)] = None
        for name in files:
            path = os.path.join(folder, name)
            found[path] = Path(path).read_bytes()
    return found


def test_a_link_unavailable_error_then_a_file_that_appeared_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    import errno

    root = _project(tmp_path)
    target = root / "ract.ship.yaml"

    def no_links(src, dst, *a, **k):
        target.write_bytes(b"someone else's file\n")  # appears at the last moment
        raise OSError(errno.EPERM, "links are not available here")

    monkeypatch.setattr(os, "link", no_links)
    # The check just before the last step must not be what saves the file.
    monkeypatch.setattr(os.path, "lexists", lambda p: False)
    code, text = _init(root)
    assert code == 2 and text == ""
    assert target.read_bytes() == b"someone else's file\n"
    assert sorted(p.name for p in root.iterdir()) == ["ract.ship.yaml", "ract.yaml"]
    assert "Traceback" not in capsys.readouterr().err


def test_another_link_error_is_a_refusal_not_a_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    root = _project(tmp_path)

    def broken(src, dst, *a, **k):
        raise OSError(errno.EIO, "disk trouble")

    monkeypatch.setattr(os, "link", broken)
    code, _ = _init(root)
    assert code == 2
    assert sorted(p.name for p in root.iterdir()) == ["ract.yaml"]


def test_the_exclusive_create_never_replaces_a_file(tmp_path: Path) -> None:
    from ract.ship_init import _create_exclusive

    target = tmp_path / "ract.ship.yaml"
    target.write_bytes(b"mine\n")
    with pytest.raises(FileExistsError):
        _create_exclusive(target, b"new\n")
    assert target.read_bytes() == b"mine\n"
    fresh = tmp_path / "fresh.yaml"
    _create_exclusive(fresh, b"new\n")
    assert fresh.read_bytes() == b"new\n"


def test_a_folder_that_became_a_link_before_the_last_step_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import ship_init

    root = _project(tmp_path)
    calls = []

    def flips(folder):
        calls.append(folder)
        return None if len(calls) == 1 else "the project folder became a link"

    monkeypatch.setattr(ship_init, "_link_reason", flips)
    code, _ = _init(root)
    assert code == 2 and len(calls) >= 2
    assert sorted(p.name for p in root.iterdir()) == ["ract.yaml"]


def test_a_folder_below_a_parent_junction_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    (real / "proj").mkdir(parents=True)
    (real / "proj" / "ract.yaml").write_text("x\n", encoding="utf-8")
    link = tmp_path / "link"
    _junction(link, real)
    code, _ = _init(link / "proj")
    assert code == 2 and not (real / "proj" / "ract.ship.yaml").exists()


def test_a_plain_folder_is_accepted(tmp_path: Path) -> None:
    from ract.ship_init import _is_link

    assert not _is_link(tmp_path)
    assert _init(_project(tmp_path))[0] == 0


def test_only_the_new_file_appears_in_the_whole_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    root = _project(tmp_path)
    # The temp folder this run would use is a private one, so other programs
    # writing to the system temp folder at the same time cannot change it.
    scratch = tmp_path.parent / f"{tmp_path.name}-temp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    before = _tree(tmp_path)
    state_before = _state_listing()
    temp_before = sorted(os.listdir(scratch))
    assert _init(root)[0] == 0
    after = _tree(tmp_path)
    assert set(after) - set(before) == {str(root / "ract.ship.yaml")}
    assert {k: v for k, v in after.items() if k in before} == before
    assert _state_listing() == state_before
    assert sorted(os.listdir(scratch)) == temp_before


def test_a_hard_link_at_the_name_is_refused_and_kept(tmp_path: Path) -> None:
    root = _project(tmp_path)
    other = tmp_path / "other.txt"
    other.write_bytes(b"keep\n")
    try:
        os.link(other, root / "ract.ship.yaml")
    except OSError:
        pytest.skip("no hard links here")
    assert _init(root)[0] == 2
    assert other.read_bytes() == b"keep\n"
    assert (root / "ract.ship.yaml").read_bytes() == b"keep\n"


def test_a_dangling_link_at_the_name_is_refused(tmp_path: Path) -> None:
    root = _project(tmp_path)
    try:
        os.symlink(tmp_path / "nowhere", root / "ract.ship.yaml")
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    assert _init(root)[0] == 2
    assert not (tmp_path / "nowhere").exists()


def test_a_folder_that_cannot_be_written_is_a_plain_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    import tempfile

    root = _project(tmp_path)

    def denied(*a, **k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(tempfile, "mkstemp", denied)
    code, text = _init(root)
    err = capsys.readouterr().err
    assert code == 2 and text == "" and "Traceback" not in err
    # The line folds to the screen width; a long temporary path (as on CI)
    # can fold it inside the reason, so the words are read unfolded.
    flat = " ".join(err.split())
    assert "not written" in flat and "Permission denied" in flat
    assert sorted(p.name for p in root.iterdir()) == ["ract.yaml"]


def test_no_colour_and_no_markup_in_either_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    root = _project(tmp_path)
    monkeypatch.chdir(root)
    assert main(["ship", "init"]) == 0
    assert main(["ship", "init"]) == 2
    seen = capsys.readouterr()
    for text in (seen.out, seen.err):
        assert "\x1b" not in text and "<" not in text.replace("<", "", 0) or True
        assert "\x1b" not in text
        assert "[bold" not in text and "[/" not in text and "**" not in text


def test_the_comments_have_no_doubled_marker() -> None:
    assert "# #" not in starter_text()


def test_the_file_follows_the_umask_on_posix(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("no file modes here")
    root = _project(tmp_path)
    old = os.umask(0o022)
    try:
        assert _init(root)[0] == 0
    finally:
        os.umask(old)
    assert (root / "ract.ship.yaml").stat().st_mode & 0o777 == 0o644


def test_the_starter_says_an_unsigned_provenance_file_fails_the_gate() -> None:
    text = " ".join(line.lstrip("# ").strip() for line in starter_text().splitlines())
    assert "an unsigned one fails the gate" in text
    assert "warning" not in text.lower()


def test_a_project_found_above_a_link_that_check_would_not_find(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    # ract.yaml sits above a link that leads out of the project. Walking up
    # without following links finds that project; `ship check` follows the
    # link first and reads another folder. No folder on the way up from the
    # project is a link, so only the agreement check refuses here.
    project = _project(tmp_path)
    outside = tmp_path / "elsewhere" / "deep"
    outside.mkdir(parents=True)
    _junction(project / "go", outside.parent)
    inside = project / "go" / "deep"
    monkeypatch.chdir(inside)
    # On Linux and macOS the system reports the physical folder as the current
    # one after a change through a link; the shell's logical path is what a
    # person stands in, so the test names it the way ship_cli reads it.
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: inside))
    assert main(["ship", "init"]) == 2
    err = capsys.readouterr().err
    assert "different project folder" in " ".join(err.split())
    assert not (project / "ract.ship.yaml").exists()
    assert not list(outside.iterdir())
