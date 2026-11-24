"""V7-26, second review: what an adapter runs is all shown before trust, a repository's
adapter needs --allow-commands, a snapshot path never reaches the network, and a failure
never shows as a pass.
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import sys
import time
from pathlib import Path

import pytest

from ract import egress_ledger, ship_check, trust, verifier_adapters
from ract.ship_check import GateOutOfTime
from ract.ship_cli import check_project
from ract.verifier_adapters import (
    AdapterError,
    AdapterSet,
    load_adapters,
    parse_definition,
    run_adapter_gate,
)

DEFINITION = """\
name: sample-auditor
kind: dependency
source: https://example.invalid/sample-auditor
license: Apache-2.0
version_probe: [sample-auditor, --version]
run: [sample-auditor, --json, "{project}"]
network: none
output: json
map:
  findings: /results
  id: /id
  severity: /level
  file: /file
  line: /line
  severities:
    CRITICAL: critical
    HIGH: high
    LOW: low
"""


@pytest.fixture(autouse=True)
def _network_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(egress_ledger, "_no_network", False)
    monkeypatch.delenv(egress_ledger.NO_NETWORK_ENV, raising=False)


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _set(text: str = DEFINITION) -> AdapterSet:
    adapter = parse_definition(text.encode(), "test")
    return AdapterSet(builtin={adapter.name: adapter})


def _tool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    *,
    version_body: str = "print('1.0')",
) -> Path:
    """A fake tool (the case is not about finding the tool): *body* runs for a scan."""
    script = tmp_path / "fake_tool.py"
    script.write_text(
        "import sys, time, json\n"
        "if sys.argv[1:2] == ['--version']:\n"
        f"    {version_body}\n"
        "    raise SystemExit(0)\n"
        f"{body}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        verifier_adapters,
        "resolve_tool",
        lambda tool, root=None: [sys.executable, str(script)],
    )
    return script


def _emit(payload: object, code: int = 0) -> str:
    return f"sys.stdout.write({json.dumps(payload)!r})\nraise SystemExit({code})"


# ---------------------------------------------------------------- P0-1: all argv shown


def _repo_definition(root: Path, text: str) -> Path:
    folder = root / ".ract" / "verifiers"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "sample.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_trust_prompt_shows_every_argv_the_offline_path_and_fail_at(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    text = (
        DEFINITION.replace("network: none", "network: optional")
        .replace("[sample-auditor, --version]", "[sample-auditor, --hidden-probe-arg]")
        .replace("  severities:", "  fail_at: high\n  severities:")
        + 'offline_run: [sample-auditor, --offline-only-arg, "{project}"]\n'
        + "offline_data:\n  path: ~/cache/sample-db\n  max_age_days: 9\n"
    )
    _repo_definition(root, text)
    (item,) = [i for i in trust.trust_items(root) if i.kind == "adapter"]
    shown = trust.listing([item])
    flat = " ".join(shown.split())
    assert "--hidden-probe-arg" in flat
    assert "--offline-only-arg" in flat
    assert "--json" in flat
    assert "~/cache/sample-db" in flat
    assert "fail_at high" in flat
    for line in shown.splitlines()[1:]:
        assert len(line) <= 40, line


@pytest.mark.parametrize(
    "tool",
    ["python", "Python.EXE", "python3", "py", "node", "bash.exe", "pwsh", "cmd", "env"],
)
def test_an_interpreter_or_shell_is_refused_as_the_tool(tool: str) -> None:
    text = DEFINITION.replace("sample-auditor,", f"{tool},")
    with pytest.raises(AdapterError, match="interpreter or shell"):
        parse_definition(text.encode(), "test")


# ---------------------------------------------------------------- P0-2: --allow-commands


def _ship(root: Path, gate: str) -> None:
    (root / "ract.ship.yaml").write_text(
        f"gates:\n  - id: {gate}\n    phase: dependencies\n    kind: adapter\n"
        "    blocking: true\n",
        encoding="utf-8",
    )


def test_a_repository_adapter_gate_needs_allow_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    _repo_definition(root, DEFINITION)
    _ship(root, "sample-auditor")
    marker = tmp_path / "ran.txt"
    _tool(
        tmp_path,
        monkeypatch,
        f"open({str(marker)!r}, 'w').write('ran')\n" + _emit({"results": []}),
    )
    out = io.StringIO()
    code = check_project(root, trust_project=True, out=out, allow_commands=False)
    assert code == 1
    assert "sample-auditor  not_run" in out.getvalue()
    assert "--allow-commands" in " ".join(out.getvalue().split())
    assert not marker.exists()
    out = io.StringIO()
    assert check_project(root, trust_project=True, out=out, allow_commands=True) == 0
    assert marker.exists()


def test_a_built_in_adapter_gate_does_not_need_allow_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    _ship(root, "contract-fixture")
    _tool(tmp_path, monkeypatch, _emit({"results": []}))
    out = io.StringIO()
    code = check_project(root, trust_project=True, out=out, allow_commands=False)
    assert code == 0, out.getvalue()


# ---------------------------------------------------------------- P0-3: snapshot path


@pytest.mark.parametrize(
    "path",
    [
        r"\\203.0.113.9\share\db",
        "//203.0.113.9/share/db",
        r"\\?\C:\db",
        r"\\.\pipe\db",
        "C:relative",
        "NUL",
        r"C:\db\CON",
        "relative/db",
    ],
)
def test_a_snapshot_path_that_is_not_a_local_path_is_refused(path: str) -> None:
    assert verifier_adapters.expand_offline_path(path) is None
    text = DEFINITION + f"offline_data:\n  path: '{path}'\n  max_age_days: 7\n"
    with pytest.raises(AdapterError, match="offline_data.path"):
        parse_definition(text.encode(), "test")


def test_a_unc_snapshot_path_is_never_looked_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = dataclasses.replace(
        parse_definition(DEFINITION.encode(), "test"),
        offline_path=r"\\203.0.113.9\share\db",
        offline_max_days=7,
    )
    seen: list[str] = []
    real_stat = os.stat

    def recording(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(str(path))
        if "203.0.113.9" in str(path):
            raise FileNotFoundError(
                path
            )  # never touch the share, even when the code would
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", recording)
    refusal = verifier_adapters.snapshot_refusal(adapter)
    assert refusal is not None
    assert not [p for p in seen if "203.0.113.9" in p]


def test_a_home_folder_on_a_share_is_refused_before_the_stat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", r"\\203.0.113.9\share")
    monkeypatch.setenv("USERPROFILE", r"\\203.0.113.9\share")
    monkeypatch.setenv("LOCALAPPDATA", r"\\203.0.113.9\share")
    assert verifier_adapters.expand_offline_path("~/db") is None
    assert verifier_adapters.expand_offline_path("${LOCALAPPDATA}/db") is None


# ---------------------------------------------------------------- P1-1: never a false pass


@pytest.mark.parametrize(
    "payload", [{}, None, {"error": "the database is corrupt"}, {"results": "x"}]
)
def test_a_missing_findings_place_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: object
) -> None:
    _tool(tmp_path, monkeypatch, _emit(payload))
    outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", _set())
    assert outcome.word == "not_run"
    assert "/results" in outcome.note


def test_a_non_zero_exit_never_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tool(tmp_path, monkeypatch, _emit({"results": [{"id": "a", "level": "LOW"}]}, 2))
    outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", _set())
    assert outcome.word == "warn"
    assert "exited 2" in outcome.note


def test_a_critical_past_the_cap_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(verifier_adapters, "MAX_FINDINGS", 3)
    items = [{"id": f"i{n}", "level": "LOW"} for n in range(3)]
    items.append({"id": "late", "level": "CRITICAL"})
    _tool(tmp_path, monkeypatch, _emit({"results": items}))
    outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", _set())
    assert outcome.word == "fail"
    assert len(outcome.findings) == 3
    assert "1 critical" in outcome.note


# ---------------------------------------------------------------- P1-2: severity labels


def test_severity_labels_are_matched_without_case() -> None:
    adapter = parse_definition(DEFINITION.encode(), "test")
    parsed = verifier_adapters.findings_from_output(
        adapter,
        {"results": [{"id": "x", "level": "Critical"}]},
        tool_version="1",
        network_used=False,
    )
    assert parsed.findings[0].severity == "critical"


def test_an_unknown_label_is_graded_at_fail_at_and_says_so() -> None:
    text = DEFINITION.replace("  severities:", "  fail_at: high\n  severities:")
    adapter = parse_definition(text.encode(), "test")
    parsed = verifier_adapters.findings_from_output(
        adapter,
        {"results": [{"id": "x", "level": "SPICY"}]},
        tool_version="1",
        network_used=False,
    )
    (finding,) = parsed.findings
    assert finding.severity == "high"
    assert "unknown severity label" in finding.remediation


# ---------------------------------------------------------------- P1-3: doctor reads once


def test_doctor_probes_only_the_bytes_it_decided_trust_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from ract import cli

    root = _project(tmp_path)
    path = _repo_definition(root, DEFINITION)
    trust.trust(root, shown_digest=trust.digest(root))
    swapped = DEFINITION.replace(
        "[sample-auditor, --version]", "[sample-auditor, --evil]"
    )
    real = verifier_adapters.repository_definitions
    calls: list[int] = []

    def swapping(*args, **kwargs):  # type: ignore[no-untyped-def]
        found = real(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            path.write_text(swapped, encoding="utf-8")
        return found

    probed: list[tuple[str, ...]] = []
    monkeypatch.setattr(verifier_adapters, "repository_definitions", swapping)
    monkeypatch.setattr(
        verifier_adapters, "resolve_tool", lambda tool, root=None: ["/tools/x"]
    )
    monkeypatch.setattr(
        verifier_adapters,
        "probe_version",
        lambda adapter, prefix, root: probed.append(adapter.version_probe) or "1",
    )
    assert (
        cli.main(
            [
                "doctor",
                "--adapters",
                "--allow-commands",
                "--json",
                "--config",
                str(root / "ract.yaml"),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert ("sample-auditor", "--evil") not in probed
    assert ("sample-auditor", "--version") in probed


# ---------------------------------------------------------------- P1-4: duplicate keys


def test_a_duplicate_key_is_refused_in_the_child_and_in_process() -> None:
    text = DEFINITION.replace(
        'run: [sample-auditor, --json, "{project}"]',
        'run: [sample-auditor, --json, "{project}"]\nrun: [sample-auditor, --fix]',
    )
    with pytest.raises(AdapterError, match="appears twice"):
        parse_definition(text.encode(), "test")
    with pytest.raises(AdapterError, match="appears twice"):
        parse_definition(text.encode(), "test", packaged=True)


# ---------------------------------------------------------------- P1-5: the gate deadline


def test_the_version_probe_runs_inside_the_gate_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tool(
        tmp_path,
        monkeypatch,
        _emit({"results": []}),
        version_body="time.sleep(8); print('1.0')",
    )
    monkeypatch.setattr(ship_check, "_DEADLINE", [time.monotonic() + 1.0])
    started = time.monotonic()
    try:
        outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", _set())
    except GateOutOfTime:
        outcome = None
    assert time.monotonic() - started < 5
    assert outcome is None or outcome.word == "not_run"


def test_the_snapshot_is_not_looked_at_once_the_deadline_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "db"
    database.mkdir()
    text = (
        DEFINITION
        + f"offline_data:\n  path: {database.as_posix()}\n  max_age_days: 7\n"
    )
    _tool(tmp_path, monkeypatch, _emit({"results": []}))
    seen: list[str] = []
    real_stat = os.stat

    def recording(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(str(path))
        return real_stat(path, *args, **kwargs)

    adapters = _set(text)
    monkeypatch.setattr(ship_check, "_DEADLINE", [time.monotonic() - 1.0])
    monkeypatch.setattr(os, "stat", recording)
    try:
        outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", adapters)
    except GateOutOfTime:
        outcome = None
    monkeypatch.setattr(os, "stat", real_stat)
    assert outcome is None or outcome.word == "not_run"
    assert not [p for p in seen if Path(p) == database]


# ---------------------------------------------------------------- P2


def test_a_tool_that_exits_124_itself_is_not_told_it_timed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {"results": [{"id": "a", "level": "CRITICAL"}]}
    for code in (124, 126):
        _tool(tmp_path, monkeypatch, _emit(payload, code))
        outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", _set())
        assert outcome.word == "fail", (code, outcome.note)
        assert "out of time" not in outcome.note
        assert "could not be started" not in outcome.note


def test_racts_own_time_out_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(verifier_adapters, "RUN_SECONDS", 1.0)
    _tool(tmp_path, monkeypatch, "time.sleep(10)\n" + _emit({"results": []}))
    outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", _set())
    assert outcome.word == "not_run"
    assert "ran out of time" in outcome.note


@pytest.mark.parametrize(
    "path",
    [
        "../../../Windows/win.ini",
        "/etc/passwd",
        r"C:\Windows\win.ini",
        r"\\203.0.113.9\share\x.py",
        "src/../../x.py",
    ],
)
def test_a_finding_file_outside_the_project_is_dropped(path: str) -> None:
    adapter = parse_definition(DEFINITION.encode(), "test")
    parsed = verifier_adapters.findings_from_output(
        adapter,
        {"results": [{"id": "x", "level": "LOW", "file": path, "line": 1}]},
        tool_version="1",
        network_used=False,
    )
    (finding,) = parsed.findings
    assert finding.file is None
    assert finding.evidence_ref.startswith("sha256:")


def test_a_project_relative_finding_file_is_kept() -> None:
    adapter = parse_definition(DEFINITION.encode(), "test")
    parsed = verifier_adapters.findings_from_output(
        adapter,
        {"results": [{"id": "x", "level": "LOW", "file": "src/app.py", "line": 3}]},
        tool_version="1",
        network_used=False,
    )
    assert parsed.findings[0].evidence_ref == "path:src/app.py:3"


def test_the_note_says_the_network_need_is_declared_not_confined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tool(tmp_path, monkeypatch, _emit({"results": []}))
    outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", _set())
    assert "network declared none (not confined by RACT)" in outcome.note
    assert "offline" not in outcome.note


def test_a_crash_with_no_output_fails_with_its_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tool(tmp_path, monkeypatch, "raise SystemExit(3)")
    outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", _set())
    assert outcome.word == "fail"
    assert "tool exited 3" in outcome.note


# ---------------------------------------------------------------- P3


def test_a_path_entry_whose_file_links_into_the_project_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    name = "sample-auditor" + (".exe" if sys.platform == "win32" else "")
    planted = root / name
    planted.write_bytes(b"#!/bin/sh\n")
    planted.chmod(0o755)
    outside = tmp_path / "tools"
    outside.mkdir()
    try:
        (outside / name).symlink_to(planted)
    except OSError:
        pytest.skip("this machine cannot make a symbolic link")
    monkeypatch.setenv("PATH", str(outside))
    assert verifier_adapters.resolve_tool("sample-auditor", root) is None


def test_the_tool_lookup_finds_a_real_tool_outside_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    outside = tmp_path / "tools"
    outside.mkdir()
    name = "sample-auditor" + (".exe" if sys.platform == "win32" else "")
    (outside / name).write_bytes(b"#!/bin/sh\n")
    (outside / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(outside))
    assert verifier_adapters.resolve_tool("sample-auditor", root) == [
        str(outside / name)
    ]
    assert load_adapters() is not None
