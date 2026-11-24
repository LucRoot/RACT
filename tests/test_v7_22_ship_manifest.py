"""V7-22 (ADR-0052 D1, D2): ract.ship.yaml is hostile input with a closed key set."""

from __future__ import annotations

from pathlib import Path

import pytest

from ract.ship_manifest import (
    MAX_MANIFEST_BYTES,
    PHASES,
    ManifestError,
    load_manifest,
)

KNOWN = frozenset({"alpha", "beta", "gamma"})


def _write(root: Path, text: str) -> None:
    (root / "ract.ship.yaml").write_text(text, encoding="utf-8")


def _gate(
    gate_id: str, phase: str, *, kind: str = "builtin", blocking: str = "true"
) -> str:
    return f"  - id: {gate_id}\n    phase: {phase}\n    kind: {kind}\n    blocking: {blocking}\n"


def test_no_manifest_is_none(tmp_path: Path) -> None:
    assert load_manifest(tmp_path, KNOWN) is None


def test_gates_run_in_phase_order_then_manifest_order(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "gates:\n"
        + _gate("gamma", "provenance")
        + _gate("alpha", "static")
        + _gate("beta", "static", blocking="false"),
    )
    manifest = load_manifest(tmp_path, KNOWN)
    assert manifest is not None
    assert [g.id for g in manifest.ordered()] == ["alpha", "beta", "gamma"]
    assert manifest.gates[2].blocking is False
    assert len(manifest.digest) == 64
    assert PHASES[0] == "static" and PHASES[-1] == "artifact"


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("gates:\n" + _gate("alpha", "static") + "extra: 1\n", "unknown key extra"),
        (
            "gates:\n  - id: alpha\n    phase: static\n    kind: builtin\n",
            "missing key blocking",
        ),
        (
            "gates:\n" + _gate("alpha", "static") + "    run: rm -rf /\n",
            "unknown key run",
        ),
        ("gates:\n" + _gate("alpha", "nowhere"), "phase must be one of"),
        ("gates:\n" + _gate("alpha", "static", kind="shell"), "kind must be one of"),
        (
            "gates:\n" + _gate("alpha", "static", kind="command"),
            "command must be a non-empty list of words",
        ),
        (
            "gates:\n"
            "  - id: alpha\n    phase: static\n    kind: command\n    blocking: true\n"
            '    command: "echo hi"\n',
            "command must be an argv list of words, never a shell string",
        ),
        (
            "gates:\n" + _gate("Al.pha", "static", kind="adapter"),
            "an adapter gate's id is the adapter's name",
        ),
        ("gates:\n" + _gate("delta", "static"), "no built-in gate is named 'delta'"),
        ("gates:\n" + _gate("alpha", "static", blocking='"yes"'), "true or false"),
        ("gates:\n" + _gate("alpha", "static") + _gate("alpha", "test"), "used twice"),
        ("gates: []\n", "non-empty list"),
        ("- just a list\n", "one YAML mapping"),
        (
            "gates:\n" + _gate("alpha", "static") + "---\ngates: []\n",
            "one YAML mapping",
        ),
        ("gates: [\n", "not valid YAML"),
    ],
)
def test_a_bad_manifest_is_refused_and_named(
    tmp_path: Path, text: str, named: str
) -> None:
    _write(tmp_path, text)
    with pytest.raises(
        ManifestError, match=named.replace("(", r"\(").replace(")", r"\)")
    ):
        load_manifest(tmp_path, KNOWN)


def test_size_is_checked_before_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import yaml

    parsed: list[str] = []
    monkeypatch.setattr(yaml, "load_all", lambda *a, **k: parsed.append(a) or [])
    (tmp_path / "ract.ship.yaml").write_bytes(b"#" * (MAX_MANIFEST_BYTES + 1))
    with pytest.raises(ManifestError, match="larger than"):
        load_manifest(tmp_path, KNOWN)
    assert parsed == []


def test_a_linked_manifest_is_refused(tmp_path: Path) -> None:
    import os

    outside = tmp_path / "outside.yaml"
    outside.write_text("gates:\n" + _gate("alpha", "static"), encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    try:
        os.symlink(outside, project / "ract.ship.yaml")
    except (OSError, NotImplementedError):
        pytest.skip("this machine cannot make a file link")
    with pytest.raises(ManifestError, match="link"):
        load_manifest(project, KNOWN)


def test_not_utf8_is_refused(tmp_path: Path) -> None:
    (tmp_path / "ract.ship.yaml").write_bytes(b"\xff\xfe gates")
    with pytest.raises(ManifestError, match="UTF-8"):
        load_manifest(tmp_path, KNOWN)


def test_the_manifest_is_a_ship_trust_item_and_a_change_untrusts_it(
    tmp_path: Path,
) -> None:
    """D1: untrusted until `ract trust`; a change makes it untrusted again."""
    from ract import trust

    project = tmp_path / "project"
    project.mkdir()
    _write(project, "gates:\n" + _gate("alpha", "static"))
    [item] = [i for i in trust.trust_items(project) if i.kind == "ship"]
    assert item.name == "ract.ship.yaml" and "sha256" in item.detail
    assert not trust.is_trusted(project)
    trust.trust(project)
    assert trust.is_trusted(project)
    _write(project, "gates:\n" + _gate("alpha", "static", blocking="false"))
    assert not trust.is_trusted(project)


def test_an_oversized_manifest_is_shown_as_refused_in_the_trust_list(
    tmp_path: Path,
) -> None:
    from ract import trust

    (tmp_path / "ract.ship.yaml").write_bytes(b"#" * (MAX_MANIFEST_BYTES + 1))
    [item] = [i for i in trust.trust_items(tmp_path) if i.kind == "ship"]
    assert item.detail.startswith("(refused:")


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("gates: " + "[" * 3000 + "]" * 3000 + "\n", "not valid YAML"),
        ("gates: " + "{a: " * 3000 + "1" + "}" * 3000 + "\n", "not valid YAML"),
        ("gates:\n" + _gate("alpha", "static", blocking="1" * 5000), "not valid YAML"),
        (
            "gates:\n" + _gate("alpha", "static") + "    blocking: false\n",
            "appears twice",
        ),
        ("gates:\n" + _gate("alpha", "static") + "gates: []\n", "appears twice"),
        (
            "base: &b {phase: static, kind: builtin, blocking: true}\n"
            "gates:\n  - id: alpha\n    <<: *b\n",
            "alias",
        ),
        ("gates:\n" + _gate("alpha", "static", blocking="yes"), "true or false"),
        ("gates:\n" + _gate("alpha", "static", blocking="On"), "true or false"),
        ("gates:\n" + _gate("alрha", "static"), "letters, digits"),
    ],
    ids=[
        "deep-list",
        "deep-map",
        "huge-int",
        "duplicate-gate-key",
        "duplicate-top-key",
        "merge-and-alias",
        "yes-is-not-a-bool",
        "on-is-not-a-bool",
        "non-ascii-id",
    ],
)
def test_a_hostile_manifest_is_refused_in_words(
    tmp_path: Path, text: str, named: str
) -> None:
    """no traceback, no silent last-value-wins."""
    _write(tmp_path, text)
    with pytest.raises(ManifestError, match=named):
        load_manifest(tmp_path, KNOWN)
