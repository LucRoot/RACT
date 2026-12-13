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
