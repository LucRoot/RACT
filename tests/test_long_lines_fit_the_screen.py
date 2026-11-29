"""Long lines of ``ract verify``, ``ract trace verify`` and ``ract ship verify``
fit 80, 60 and 40 columns.

The trace line and the closing statement of ``ract verify``, the "kept bodies:
not verified" line of ``ract trace verify`` and the blocking-gate message of
``ract ship verify`` are folded with the screens' wrap helpers; nothing is cut.
"""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

WIDTHS = (80, 60, 40)


def _flat(text: str) -> str:
    return " ".join(line.strip() for line in text.splitlines() if line.strip())


@pytest.mark.parametrize("width", WIDTHS)
def test_ract_verify_report_lines_fit(width: int) -> None:
    from ract.verify_cli import CLOSE_STATEMENT, FileVerdict, VerifyReport

    trace = (
        "valid (12 events; status VALID); kept bodies: request 3 does not match "
        "its record; request 4 does not match its record; request 5 does not "
        "match its record"
    )
    report = VerifyReport(
        range_expr="HEAD~3..HEAD",
        run_id="run-20261128T101500Z-abc123",
        files=[
            FileVerdict(
                "M",
                "src/some/deeply/nested/package/module_with_a_long_name.py",
                "ok: written by a recorded step and its Rootknot verifies",
                "ok",
            )
        ],
        trace_line=trace,
        could_not_check=[
            "3 command records carry an output digest; the outputs are not "
            "stored, so the digests could not be recomputed"
        ],
    )
    text = report.render(width)
    assert all(len(line) <= width for line in text.splitlines()), text
    assert _flat(text).endswith(CLOSE_STATEMENT)
    assert f"trace: {trace}" in _flat(text)


@pytest.mark.parametrize("width", WIDTHS)
def test_ract_verify_screen_takes_the_terminal_width(
    width: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.verify_cli import CLOSE_STATEMENT, VerifyReport

    monkeypatch.setenv("COLUMNS", str(width))
    text = VerifyReport(trace_line="x " * 100).render()
    assert all(len(line) <= width for line in text.splitlines())
    assert _flat(text).endswith(CLOSE_STATEMENT)


@pytest.mark.parametrize("width", WIDTHS)
def test_trace_verify_kept_bodies_line_fits(
    width: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:  # noqa: ANN001
    from ract.trace import cli_trace

    monkeypatch.setenv("COLUMNS", str(width))
    problems = [
        "request 3 does not match its record",
        "request 4: its kept body could not be read",
    ]
    cli_trace._print_kept_bodies(problems, ["request 7 (no key for this run)"])
    out = capsys.readouterr().out
    assert all(len(line) <= width for line in out.splitlines()), out
    flat = _flat(out)
    assert f"kept bodies: not verified ({'; '.join(problems)})" in flat
    assert "kept bodies not checked: request 7 (no key for this run)" in flat


def _committed(root: Path) -> None:
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-qm",
            "c",
        ],
        cwd=root,
        check=True,
    )


@pytest.mark.parametrize("width", WIDTHS)
def test_ship_verify_blocking_gate_message_fits(
    width: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import ship_report

    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        "[project]\nname = 't'\ndependencies = ['httpx']\n", encoding="utf-8"
    )
    (root / "ract.ship.yaml").write_text(
        "gates:\n"
        "  - id: lockfile\n    phase: dependencies\n    kind: builtin\n    blocking: true\n",
        encoding="utf-8",
        newline="\n",
    )
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    _committed(root)
    state = tmp_path / "state"
    state.mkdir()
    failing = ship_report.report(root, state_dir=state, trust_project=True)
    assert failing.returncode == 1
    body = json.loads(failing.report_path.read_text(encoding="utf-8"))
    assert not body.get("dirty")
    monkeypatch.setenv("COLUMNS", str(width))
    out = io.StringIO()
    result = ship_report.verify(
        root, failing.report_path, require_approval=False, state_dir=state, out=out
    )
    assert result.returncode == 1
    text = out.getvalue()
    assert all(len(line) <= width for line in text.splitlines()), text
    assert (
        "the report shows a blocking gate that did not pass: lockfile; the checks "
        "must pass before the report can hold"
    ) in _flat(text)
