"""The trust prompt shows what a ship manifest runs and which gates can fail."""

from __future__ import annotations

from pathlib import Path

from ract import trust


def _write(root: Path, text: str) -> None:
    (root / "ract.ship.yaml").write_text(text, encoding="utf-8")


def _gate(gate_id: str, phase: str, kind: str, blocking: str, extra: str = "") -> str:
    return (
        f"  - id: {gate_id}\n    phase: {phase}\n    kind: {kind}\n"
        f"    blocking: {blocking}\n{extra}"
    )


def _ship(root: Path):
    [item] = [i for i in trust.trust_items(root) if i.kind == "ship"]
    return item


def test_gates_that_never_block_are_shown_as_not_blocking(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "gates:\n"
        + _gate("secrets", "static", "builtin", "false")
        + _gate("lockfile", "static", "builtin", "false"),
    )
    text = trust.listing([_ship(tmp_path)])
    assert "secrets (static): not blocking" in text
    assert "lockfile (static): not blocking" in text
    assert "2 gates, 2 not blocking" in text
    assert "no gate blocks: a check can never fail" in text


def test_a_strict_manifest_shows_blocking_and_no_warning(tmp_path: Path) -> None:
    _write(tmp_path, "gates:\n" + _gate("secrets", "static", "builtin", "true"))
    text = trust.listing([_ship(tmp_path)])
    assert "secrets (static): blocking" in text
    assert "can never fail" not in text


def test_a_command_gate_shows_its_argv(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "gates:\n"
        + _gate(
            "lint",
            "static",
            "command",
            "true",
            "    command: [python, -m, ruff, check, .]\n",
        ),
    )
    text = trust.listing([_ship(tmp_path)])
    assert "runs python -m ruff check ." in text


def test_a_configured_coverage_command_is_shown(tmp_path: Path) -> None:
    (tmp_path / "ract.yaml").write_text(
        "coverage_gate:\n  enabled: true\n  command: [pytest, --cov]\n",
        encoding="utf-8",
    )
    _write(tmp_path, "gates:\n" + _gate("coverage", "test", "builtin", "true"))
    assert "runs (from ract.yaml) pytest --cov" in trust.listing([_ship(tmp_path)])


def test_an_adapter_gate_without_a_repository_definition_is_said_so(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "gates:\n" + _gate("nothing-here", "static", "adapter", "true"))
    text = trust.listing([_ship(tmp_path)])
    assert "nothing-here (static): blocking" in text
    assert "none of this name" in text


def test_hostile_argv_words_are_shown_escaped_and_never_raw(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "gates:\n  - id: bad\n    phase: static\n    kind: command\n"
        '    blocking: true\n    command: ["echo", "a\\u001b[2Jb\\rc"]\n',
    )
    item = _ship(tmp_path)
    text = trust.listing([item])
    assert "\x1b" not in text and "\r" not in text
    assert "\\x1b" in text
    assert all(len(line) <= 40 for line in text.splitlines()[1:])


def test_a_direction_character_in_a_command_refuses_the_item(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "gates:\n  - id: bad\n    phase: static\n    kind: command\n"
        '    blocking: true\n    command: ["echo", "a\\u202eb"]\n',
    )
    item = _ship(tmp_path)
    assert item.refused
    assert "‮" not in trust.listing([item])


def test_a_hostile_gate_id_is_shown_escaped_as_unreadable(tmp_path: Path) -> None:
    _write(
        tmp_path,
        'gates:\n  - id: "a\\u001bb\\u202e"\n    phase: static\n'
        "    kind: builtin\n    blocking: true\n",
    )
    text = trust.listing([_ship(tmp_path)])
    assert "\x1b" not in text and "‮" not in text
    assert "not readable" in text


def test_an_unreadable_manifest_is_shown_as_such(tmp_path: Path) -> None:
    _write(tmp_path, "gates: [unclosed\n")
    item = _ship(tmp_path)
    text = trust.listing([item])
    assert "not readable" in text and "ract ship check will refuse it" in text


def test_the_shown_lines_do_not_change_the_trust_digest(tmp_path: Path) -> None:
    _write(tmp_path, "gates:\n" + _gate("secrets", "static", "builtin", "false"))
    item = _ship(tmp_path)
    assert item.detail.startswith("the gates ract ship check runs (sha256 ")
    assert item.shown
    bare = trust.ship_item(item.detail.rsplit(" ", 1)[1].rstrip(")"))
    assert trust.digest(tmp_path, [item]) == trust.digest(tmp_path, [bare])


def test_long_manifests_list_a_bounded_number_of_gates(tmp_path: Path) -> None:
    gates = "".join(
        _gate(f"c{n}", "static", "command", "false", "    command: [echo]\n")
        for n in range(60)
    )
    _write(tmp_path, "gates:\n" + gates)
    text = trust.listing([_ship(tmp_path)])
    assert "60 gates, 60 not blocking" in text
    assert "20 more gates not listed" in text
