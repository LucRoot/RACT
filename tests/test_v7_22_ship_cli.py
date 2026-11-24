"""V7-22 (ADR-0052 D1, D3): `ract ship check` exit codes, trust refusal and its screen."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from ract import ship_check
from ract.ship_check import GateOutcome
from ract.ship_cli import WIDTH, check_project


@pytest.fixture
def gates(monkeypatch: pytest.MonkeyPatch) -> dict:
    registry = {
        "alpha": lambda root: GateOutcome("pass"),
        "beta": lambda root: GateOutcome(
            "not_run", note="the tool is not installed here"
        ),
    }
    monkeypatch.setattr(ship_check, "BUILTINS", registry)
    return registry


def _project(tmp_path: Path, *, beta_blocking: bool) -> Path:
    root = tmp_path / "sample"
    root.mkdir()
    (root / "ract.ship.yaml").write_text(
        "gates:\n"
        "  - id: alpha\n    phase: static\n    kind: builtin\n    blocking: true\n"
        f"  - id: beta\n    phase: test\n    kind: builtin\n    blocking: {str(beta_blocking).lower()}\n",
        encoding="utf-8",
    )
    return root


def _check(root: Path, *, trust_project: bool = True) -> tuple[int, str]:
    out = io.StringIO()
    code = check_project(root, trust_project=trust_project, out=out)
    return code, out.getvalue()


def test_a_blocking_not_run_fails_with_exit_1(tmp_path: Path, gates: dict) -> None:
    code, text = _check(_project(tmp_path, beta_blocking=True))
    assert code == 1
    assert text.splitlines()[0] == "ship check: sample, manifest ract.ship.yaml"
    assert "phase static\n  alpha  pass\nphase test\n  beta   not_run\n" in text
    assert "    the tool is not installed here\n" in text
    assert text.rstrip().endswith("result: fail (exit 1)")
    assert all(len(line) <= WIDTH for line in text.splitlines())


def test_a_non_blocking_not_run_passes_with_exit_0(tmp_path: Path, gates: dict) -> None:
    code, text = _check(_project(tmp_path, beta_blocking=False))
    assert code == 0 and text.rstrip().endswith("result: pass (exit 0)")


def test_an_untrusted_manifest_is_refused_with_exit_2(
    tmp_path: Path, gates: dict
) -> None:
    ran: list[str] = []
    gates["alpha"] = lambda root: ran.append("alpha") or GateOutcome("pass")
    code, text = _check(_project(tmp_path, beta_blocking=False), trust_project=False)
    assert code == 2 and ran == []
    assert text.rstrip().endswith("manifest: untrusted (exit 2)")
    # The note wraps at the terminal width; the advice is read across lines.
    assert "ract trust" in " ".join(text.split())


def test_an_invalid_or_missing_manifest_is_exit_2(tmp_path: Path, gates: dict) -> None:
    code, text = _check(tmp_path)
    assert code == 2 and text.rstrip().endswith("manifest: missing (exit 2)")
    (tmp_path / "ract.ship.yaml").write_text("gates: []\n", encoding="utf-8")
    code, text = _check(tmp_path)
    assert code == 2 and text.rstrip().endswith("manifest: invalid (exit 2)")


def test_the_verb_is_wired(
    tmp_path: Path, gates: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.cli import main

    monkeypatch.chdir(_project(tmp_path, beta_blocking=True))
    assert main(["ship", "check", "--trust-project"]) == 1
    assert main(["ship"]) == 2


def test_the_screen_matches_the_golden_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """compared line by line with docs/ux/v07/golden/ship_check_60.txt."""
    golden = (
        Path(__file__).resolve().parents[1]
        / "docs"
        / "ux"
        / "v07"
        / "golden"
        / "ship_check_60.txt"
    ).read_text(encoding="utf-8")
    registry = {
        "workflow-pins": lambda r: GateOutcome("pass"),
        "hidden-text": lambda r: GateOutcome("pass"),
        "lockfile": lambda r: GateOutcome(
            "fail", note="no lockfile for the python manifest at pyproject.toml"
        ),
        "secrets": lambda r: GateOutcome("pass"),
        "coverage": lambda r: GateOutcome(
            "not_run", note="the coverage tool is not installed here"
        ),
    }
    monkeypatch.setattr(ship_check, "BUILTINS", registry)
    root = tmp_path / "sample project"
    root.mkdir()
    rows = [
        ("workflow-pins", "static"),
        ("hidden-text", "static"),
        ("lockfile", "dependencies"),
        ("secrets", "secrets"),
        ("coverage", "test"),
    ]
    (root / "ract.ship.yaml").write_text(
        "gates:\n"
        + "".join(
            f"  - id: {g}\n    phase: {p}\n    kind: builtin\n    blocking: true\n"
            for g, p in rows
        ),
        encoding="utf-8",
    )
    code, text = _check(root)
    assert code == 1
    want = [line for line in golden.splitlines() if "hidden-text" not in line]
    got = [line for line in text.splitlines() if "hidden-text" not in line]
    assert got == want


def test_check_finds_the_manifest_from_a_subfolder(
    tmp_path: Path, gates: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """the manifest is at the project root, not the current folder."""
    from ract.cli import main

    root = _project(tmp_path, beta_blocking=False)
    (root / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    (root / "src").mkdir()
    monkeypatch.chdir(root / "src")
    assert main(["ship", "check", "--trust-project"]) == 0


def test_the_gates_that_run_are_the_bytes_that_were_trusted(
    tmp_path: Path, gates: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trust is decided on the bytes the gates come from: file A trusted, bytes B parsed, A again."""
    from ract import ship_cli, ship_manifest, trust

    root = _project(tmp_path, beta_blocking=False)
    trust.trust(root)  # A is trusted, and A is on disk for every trust read
    ran: list[str] = []
    gates["alpha"] = lambda r: ran.append("alpha") or GateOutcome("pass")
    b_bytes = (
        (root / "ract.ship.yaml")
        .read_bytes()
        .replace(b"blocking: true", b"blocking: false")
    )
    real = ship_manifest.parse_manifest

    def load_b(where, known):  # noqa: ANN001, ANN202
        return real(b_bytes, where / "ract.ship.yaml", known)

    monkeypatch.setattr(ship_cli, "load_manifest", load_b)
    code, text = _check(root, trust_project=False)
    assert code == 2 and ran == []
    assert "not trusted" in text


def test_a_hostile_manifest_through_the_command_is_exit_2(
    tmp_path: Path, gates: dict
) -> None:
    (tmp_path / "ract.ship.yaml").write_text(
        "gates: " + "[" * 3000 + "]" * 3000 + "\n", encoding="utf-8"
    )
    code, text = _check(tmp_path)
    assert code == 2 and text.rstrip().endswith("manifest: invalid (exit 2)")


def test_a_hostile_ract_yaml_is_refused_with_exit_2(
    tmp_path: Path, gates: dict
) -> None:
    root = _project(tmp_path, beta_blocking=False)
    (root / "ract.yaml").write_text("mcp_servers: 5\n", encoding="utf-8")
    code, text = _check(root)
    assert code == 2 and "cannot be read" in text


def test_hostile_text_from_the_manifest_is_cleaned_before_it_is_shown(
    tmp_path: Path, gates: dict
) -> None:
    (tmp_path / "ract.ship.yaml").write_text(
        "gates: []\n\x1b[2Jevil‮: 1\n", encoding="utf-8"
    )
    code, text = _check(tmp_path)
    assert code == 2
    assert "\x1b" not in text and "‮" not in text


@pytest.mark.parametrize("width", [80, 60, 40])
def test_the_screen_fits_the_terminal(tmp_path: Path, gates: dict, width: int) -> None:
    import io

    from ract.ship_cli import check_project

    root = _project(tmp_path, beta_blocking=True)
    gates["beta"] = lambda r: GateOutcome(
        "not_run", note="a/very/long/path/" * 6 + "file.py could not be read here"
    )
    out = io.StringIO()
    check_project(root, trust_project=True, out=out, width=width)
    assert all(len(line) <= width for line in out.getvalue().splitlines())
