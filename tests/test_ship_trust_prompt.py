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
    assert "no gate blocks: never fails" in text


def test_a_strict_manifest_shows_blocking_and_no_warning(tmp_path: Path) -> None:
    _write(tmp_path, "gates:\n" + _gate("secrets", "static", "builtin", "true"))
    text = trust.listing([_ship(tmp_path)])
    assert "secrets (static): blocking" in text
    assert "never fails" not in text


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
    assert "runs (ract.yaml) pytest --cov" in trust.listing([_ship(tmp_path)])


def test_an_adapter_gate_without_a_repository_definition_is_said_so(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "gates:\n" + _gate("nothing-here", "static", "adapter", "true"))
    text = trust.listing([_ship(tmp_path)])
    assert "nothing-here (static): blocking" in text
    assert "no repository adapter by this name" in text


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
    assert "\u202e" not in trust.listing([item])


def test_a_hostile_gate_id_is_shown_escaped_as_unreadable(tmp_path: Path) -> None:
    _write(
        tmp_path,
        'gates:\n  - id: "a\\u001bb\\u202e"\n    phase: static\n'
        "    kind: builtin\n    blocking: true\n",
    )
    text = trust.listing([_ship(tmp_path)])
    assert "\x1b" not in text and "\u202e" not in text
    assert "not readable" in text


def test_an_unreadable_manifest_is_shown_as_such(tmp_path: Path) -> None:
    _write(tmp_path, "gates: [unclosed\n")
    item = _ship(tmp_path)
    text = trust.listing([item])
    assert "not readable" in text and "ract ship check refuses it" in text


def test_the_shown_lines_do_not_change_the_trust_digest(tmp_path: Path) -> None:
    _write(tmp_path, "gates:\n" + _gate("secrets", "static", "builtin", "false"))
    item = _ship(tmp_path)
    assert item.detail.startswith("the gates ract ship check runs (sha256 ")
    assert item.shown
    bare = trust.ship_item(item.detail.rsplit(" ", 1)[1].rstrip(")"))
    assert trust.digest(tmp_path, [item]) == trust.digest(tmp_path, [bare])


def _many(count: int) -> str:
    return "gates:\n" + "".join(
        _gate(f"c{n}", "static", "command", "false", "    command: [echo]\n")
        for n in range(count)
    )


def test_forty_gates_are_all_shown(tmp_path: Path) -> None:
    _write(tmp_path, _many(40))
    item = _ship(tmp_path)
    text = trust.listing([item])
    assert not item.refused
    assert "40 gates, 40 not blocking" in text
    assert "c0 (static)" in text and "c39 (static)" in text


def test_more_than_forty_gates_refuse_the_item_and_hide_none(tmp_path: Path) -> None:
    _write(tmp_path, _many(41))
    item = _ship(tmp_path)
    assert item.refused
    assert "too many gates" in item.detail
    assert item.shown == ()


def test_a_coverage_command_is_shown_only_when_the_gate_would_run_it(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "gates:\n" + _gate("coverage", "test", "builtin", "true"))
    for config in (
        "coverage_gate:\n  enabled: false\n  command: [pytest, --cov]\n",
        "coverage_gate:\n  command: [pytest, --cov]\n",
        "coverage_gate:\n  enabled: true\n  command: [pytest, 5]\n",
        "coverage_gate:\n  enabled: true\n  command: pytest --cov\n",
    ):
        (tmp_path / "ract.yaml").write_text(config, encoding="utf-8")
        assert "(ract.yaml)" not in trust.listing([_ship(tmp_path)]), config
    (tmp_path / "ract.yaml").write_text(
        "coverage_gate:\n  enabled: true\n  command: [pytest, --cov]\n",
        encoding="utf-8",
    )
    assert "(ract.yaml) pytest --cov" in trust.listing([_ship(tmp_path)])


def test_every_shown_line_fits_forty_columns(tmp_path: Path) -> None:
    long_id = "a" * 60
    _write(
        tmp_path,
        "gates:\n"
        + _gate(long_id, "static", "command", "false", "    command: [echo]\n")
        + _gate("b" * 64, "test", "adapter", "true"),
    )
    lines = trust.listing([_ship(tmp_path)]).splitlines()[1:]
    assert lines and all(len(line) <= 40 for line in lines), lines
    _write(tmp_path, "gates: [" + "x" * 400 + "\n")
    lines = trust.listing([_ship(tmp_path)]).splitlines()[1:]
    assert lines and all(len(line) <= 40 for line in lines), lines
    _write(tmp_path, "gates: []\n")
    lines = trust.listing([_ship(tmp_path)]).splitlines()[1:]
    assert all(len(line) <= 40 for line in lines), lines


def test_the_never_blocks_notice_fits_forty_columns(tmp_path: Path) -> None:
    _write(tmp_path, "gates:\n" + _gate("secrets", "static", "builtin", "false"))
    lines = trust.listing([_ship(tmp_path)]).splitlines()[1:]
    assert all(len(line) <= 40 for line in lines), lines


def test_an_argv_over_the_cap_refuses_the_item_instead_of_cutting_it(
    tmp_path: Path,
) -> None:
    word = "x" * 300
    _write(
        tmp_path,
        "gates:\n"
        + _gate("big", "static", "command", "true", f"    command: [echo, {word}]\n"),
    )
    item = _ship(tmp_path)
    assert item.refused
    assert "too long" in item.detail
    assert "(cut)" not in trust.listing([item])


def test_argv_words_with_spaces_read_differently_from_separate_words(
    tmp_path: Path,
) -> None:
    def shown(command: str) -> str:
        _write(
            tmp_path,
            "gates:\n"
            + _gate("g", "static", "command", "true", f"    command: {command}\n"),
        )
        return trust.listing([_ship(tmp_path)])

    joined = shown('["echo", "a b"]')
    split = shown('["echo", "a", "b"]')
    quoted = shown('["echo", "it\'s"]')
    assert 'echo "a b"' in joined
    assert "echo a b" in split and '"a b"' not in split
    assert 'echo "it\'s"' in quoted
    assert joined != split


def test_odd_spaces_and_backslashes_never_read_like_something_else(
    tmp_path: Path,
) -> None:
    def shown(command: str) -> str:
        _write(
            tmp_path,
            "gates:\n"
            + _gate("g", "static", "command", "true", f"    command: {command}\n"),
        )
        return trust.listing([_ship(tmp_path)])

    plain = shown('["echo", "a", "b"]')
    nbsp = shown('["echo", "a\\u00a0b"]')
    em = shown('["echo", "a\\u2003b"]')
    double = shown('["echo", "a  b"]')
    single = shown('["echo", "a b"]')
    tab = shown('["echo", "a\\tb"]')
    typed_tab = shown('["echo", "a\\\\tb"]')
    trailing = shown('["echo", "a b\\\\"]')
    # No two of these argvs read the same.
    assert len({plain, nbsp, em, double, single, tab, typed_tab}) == 7
    assert "a\\u00a0b" in nbsp and "a\\u2003b" in em
    assert '"a  b"' in double  # two spaces stay two
    assert "a\\u0009b" in tab and "a\\\\tb" in typed_tab
    assert '"a b\\\\"' in trailing  # a trailing backslash never reads as \"


def test_a_long_word_cut_across_lines_never_reads_like_two_words(
    tmp_path: Path,
) -> None:
    def shown(command: str) -> str:
        _write(
            tmp_path,
            "gates:\n"
            + _gate("g", "static", "command", "true", f"    command: {command}\n"),
        )
        return trust.listing([_ship(tmp_path)])

    one = shown('["echo", "' + "a" * 64 + '"]')
    two = shown('["echo", "' + "a" * 32 + '", "' + "a" * 32 + '"]')
    assert one != two
    # The cut is marked by one backslash at the line's end, never inside an
    # escape, and every line still fits 40 columns.
    escaped = shown('["echo", "' + "\\u00a0" * 20 + '"]')
    for text in (one, escaped):
        # The shown lines (under the item's own line, which names the digest).
        lines = [line for line in text.splitlines() if line.startswith("      ")]
        assert all(len(line) <= 40 for line in lines), lines
        cut = [
            line for line in lines if line.endswith("\\") and not line.endswith("\\\\")
        ]
        assert cut, lines
    assert "\\u00a0" * 3 in escaped


def test_every_shown_line_fits_40_columns_for_words_near_the_line_width(
    tmp_path: Path,
) -> None:
    for size in range(28, 41):
        _write(
            tmp_path,
            "gates:\n"
            + _gate(
                "g",
                "static",
                "command",
                "true",
                f'    command: ["echo", "{"a" * size}", "b"]\n',
            ),
        )
        text = trust.listing([_ship(tmp_path)])
        lines = [line for line in text.splitlines() if line.startswith("      ")]
        assert all(len(line) <= 40 for line in lines), (size, lines)
