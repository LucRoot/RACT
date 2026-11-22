"""One helper owns the hostile-file read rule (v0.7 A5, V7-X1g).

The rule: a file a repository or a run wrote is read through
``ract.untrusted_file.read_untrusted`` -- a link, a path that leaves its
folder, and anything over the size cap is refused BEFORE it is read. The
readers that used to stat-then-read inline (the trust config and hooks, the
ship report and approval records, the verify sidecar) now route through it.
These tests pin the route: when the helper refuses, the caller refuses, and
when the helper is swapped out, the caller is seen calling it.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from ract import trust
from ract.untrusted_file import UntrustedFileRefused, read_untrusted


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return root


def test_the_trust_config_read_routes_through_the_helper(
    tmp_path: Path, monkeypatch
) -> None:
    root = _repo(tmp_path)

    calls: list[Path] = []

    def spy(path, **kwargs):
        calls.append(Path(path))
        return read_untrusted(path, **kwargs)

    monkeypatch.setattr("ract.untrusted_file.read_untrusted", spy)
    trust._load_config(root)
    assert any(p.name == "ract.yaml" for p in calls)


def test_an_over_cap_config_is_refused_before_it_is_read(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "ract.yaml").write_text("x: 1\n" * 40000, encoding="utf-8")
    import io
    import sys

    buffer = io.StringIO()
    old = sys.stderr
    sys.stderr = buffer
    try:
        assert trust._load_config(root) == {}
    finally:
        sys.stderr = old
    assert "not read" in buffer.getvalue()


def test_a_link_at_the_config_path_is_never_read(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    target = tmp_path / "outside.yaml"
    target.write_text("project:\n  name: t\nsecret_hook: true\n", encoding="utf-8")
    link = root / "ract.yaml"
    if hasattr(__import__("os"), "symlink"):
        try:
            link.symlink_to(target)
        except OSError:
            pytest.skip("symlinks are not available here")
        assert trust._load_config(root) == {}


def test_the_ship_report_read_routes_through_the_helper(
    tmp_path: Path, monkeypatch
) -> None:
    from ract import ship_report

    seen: list[bool] = []

    real = read_untrusted

    def spy(path, **kwargs):
        seen.append(True)
        return real(path, **kwargs)

    monkeypatch.setattr("ract.untrusted_file.read_untrusted", spy)
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps({"schema": ship_report.REPORT_SCHEMA, "gates": []}),
        encoding="utf-8",
    )
    assert ship_report._load_report(report_path) is not None
    assert seen


def test_the_verify_sidecar_falls_back_when_the_helper_refuses(
    tmp_path: Path, monkeypatch
) -> None:
    from ract.trace import verify as trace_verify

    def refuse(path, **kwargs):
        raise UntrustedFileRefused(Path(path), "is a link")

    monkeypatch.setattr("ract.untrusted_file.read_untrusted", refuse)
    sidecar = tmp_path / ".events.jsonl.verify.json"
    sidecar.write_text("{}", encoding="utf-8")
    assert (
        trace_verify._read_verify_sidecar(
            sidecar_path=sidecar, expected_run_id_hex="ab" * 16
        )
        is None
    )
