"""Two built-in verifier adapters for real tools, beside the contract fixture.

The two definitions are `zizmor` (a GitHub Actions workflow auditor, MIT)
and `bandit` (a Python security analyser, Apache-2.0). Both are package
data, run without --allow-commands and declare no network need.

The output samples below are NOT recorded from either tool. Neither tool
is installed where these tests were written, and nothing may be installed
or downloaded, so the samples are built by hand from each tool's own
documented output: the SARIF the workflow auditor writes (results under
runs, a rule id, a level, the primary location with a 1-based line) and
the JSON report of the Python analyser (results with a test id, a
severity, a file name and a line number). The live tests at the end run
the real tool and are skipped when it is not on PATH: the live proof is
not done on a machine without the tool.
"""

from __future__ import annotations

import io
import json
import shutil
import sys
from pathlib import Path

import pytest

from ract import egress_ledger, verifier_adapters
from ract.ship_cli import check_project
from ract.verifier_adapters import load_adapters, run_adapter_gate

WORKFLOW = "zizmor"
PYTHON = "bandit"
FIXTURE = "contract-fixture"


@pytest.fixture(autouse=True)
def _private_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Temporary user folders, and the network switch in its default place."""
    home = tmp_path / "home"
    home.mkdir()
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
    ):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setattr(egress_ledger, "_no_network", False)
    monkeypatch.delenv(egress_ledger.NO_NETWORK_ENV, raising=False)


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _fake_tool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    output: str,
    *,
    exit_code: int = 0,
    version: str = "tool 0.0.0",
) -> Path:
    """A stand-in on the lookup: prints *output* and exits *exit_code*."""
    script = tmp_path / "fake_tool.py"
    script.write_text(
        "import sys\n"
        "if sys.argv[1:2] == ['--version']:\n"
        f"    print({version!r})\n"
        "    raise SystemExit(0)\n"
        f"sys.stdout.write({output!r})\n"
        f"raise SystemExit({exit_code})\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        verifier_adapters,
        "resolve_tool",
        lambda tool, root=None: [sys.executable, str(script)],
    )
    return script


# ------------------------------------------------- samples from the documented schemas


def _sarif_result(rule: str, level: str, uri: str, line: int, text: str) -> dict:
    return {
        "ruleId": f"zizmor/{rule}",
        "level": level,
        "kind": "fail",
        "message": {"text": text},
        "locations": [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": uri},
                    "region": {"startLine": line, "startColumn": 1},
                }
            }
        ],
        "properties": {"zizmor/severity": "High", "zizmor/confidence": "High"},
    }


def _sarif(*results: dict) -> str:
    return json.dumps(
        {
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {"driver": {"name": "zizmor", "rules": []}},
                    "results": list(results),
                }
            ],
        }
    )


def _bandit_issue(
    test_id: str, severity: str, filename: str, line: int, text: str = "an issue"
) -> dict:
    return {
        "code": f"{line} x = 1\n",
        "filename": filename,
        "issue_confidence": "HIGH",
        "issue_severity": severity,
        "issue_cwe": {"id": 78, "link": "https://example.invalid/cwe"},
        "issue_text": text,
        "line_number": line,
        "line_range": [line],
        "more_info": "https://example.invalid/more",
        "test_name": "sample_test",
        "test_id": test_id,
    }


def _bandit(*issues: dict, errors: tuple = ()) -> str:
    return json.dumps(
        {
            "errors": list(errors),
            "generated_at": "2026-01-01T00:00:00Z",
            "metrics": {"_totals": {"loc": 3, "nosec": 0}},
            "results": list(issues),
        }
    )


# ------------------------------------------------------------- the definitions


def test_the_built_in_set_is_the_fixture_and_the_two_tools() -> None:
    builtin = verifier_adapters.builtin_definitions()
    assert sorted(builtin) == [PYTHON, FIXTURE, WORKFLOW]


def test_the_workflow_auditor_definition_is_offline_and_minimal() -> None:
    adapter = verifier_adapters.builtin_definitions()[WORKFLOW]
    assert adapter.kind == "workflow"
    assert adapter.license == "MIT"
    assert adapter.network == "none"
    assert adapter.offline_run == ()
    assert adapter.offline_path is None
    assert adapter.version_probe == ("zizmor", "--version")
    assert adapter.run == ("zizmor", "--offline", "--format", "sarif", ".")
    assert adapter.field_map.fail_at == "medium"
    assert adapter.origin == "built-in zizmor.yaml"


def test_the_python_analyser_definition_is_offline_and_minimal() -> None:
    adapter = verifier_adapters.builtin_definitions()[PYTHON]
    assert adapter.kind == "other"
    assert adapter.license == "Apache-2.0"
    assert adapter.network == "none"
    assert adapter.offline_run == ()
    assert adapter.offline_path is None
    assert adapter.version_probe == ("bandit", "--version")
    assert adapter.run == ("bandit", "-f", "json", "-r", ".")
    assert adapter.field_map.fail_at == "medium"
    assert adapter.origin == "built-in bandit.yaml"


# ------------------------------------------------------ the workflow auditor


def test_workflow_auditor_sarif_maps_to_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = _sarif(
        _sarif_result(
            "template-injection", "error", ".github/workflows/ci.yml", 12, "a"
        ),
        _sarif_result("artipacked", "warning", "./.github/workflows/ci.yml", 7, "b"),
        _sarif_result("unpinned-uses", "note", ".github/workflows/ci.yml", 3, "c"),
    )
    _fake_tool(tmp_path, monkeypatch, output, version="zizmor 1.33.1")
    outcome = run_adapter_gate(_project(tmp_path), WORKFLOW, load_adapters())
    assert outcome.word == "fail"
    rows = [(f.id, f.severity, f.file, f.line) for f in outcome.findings]
    assert rows == [
        ("zizmor:zizmor/template-injection", "high", ".github/workflows/ci.yml", 12),
        ("zizmor:zizmor/artipacked", "medium", ".github/workflows/ci.yml", 7),
        ("zizmor:zizmor/unpinned-uses", "low", ".github/workflows/ci.yml", 3),
    ]
    first = outcome.findings[0]
    assert first.category == "workflow"
    assert first.remediation == "a"
    assert first.tool_version == "zizmor 1.33.1"
    assert first.evidence_ref == "path:.github/workflows/ci.yml:12"
    assert first.offline is True and first.network_used is False
    assert "2 at medium or above" in outcome.note


def test_workflow_auditor_with_only_low_findings_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # SARIF mode exits 0 even with findings; the gate grades by fail_at.
    output = _sarif(_sarif_result("unpinned-uses", "note", "a.yml", 1, "c"))
    _fake_tool(tmp_path, monkeypatch, output)
    outcome = run_adapter_gate(_project(tmp_path), WORKFLOW, load_adapters())
    assert outcome.word == "pass"
    assert [f.severity for f in outcome.findings] == ["low"]


def test_workflow_auditor_with_no_inputs_is_never_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exit 3 is the tool's "no inputs were collected".
    _fake_tool(tmp_path, monkeypatch, "", exit_code=3)
    outcome = run_adapter_gate(_project(tmp_path), WORKFLOW, load_adapters())
    assert outcome.word == "fail"
    assert "tool exited 3" in outcome.note
    _fake_tool(tmp_path, monkeypatch, _sarif(), exit_code=3)
    outcome = run_adapter_gate(_project(tmp_path), WORKFLOW, load_adapters())
    assert outcome.word == "not_run"


def test_workflow_auditor_output_without_runs_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_tool(tmp_path, monkeypatch, json.dumps({"version": "2.1.0"}))
    outcome = run_adapter_gate(_project(tmp_path), WORKFLOW, load_adapters())
    assert outcome.word == "not_run"
    assert "/runs/*/results" in outcome.note


def test_workflow_auditor_hostile_paths_and_text_are_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = _sarif(
        _sarif_result("x", "error", "/etc/passwd", 1, "bad\x1b[31m text"),
        _sarif_result("y", "error", "../outside.yml", 2, "b"),
        _sarif_result("z", "SPICY", "C:/Windows/w.yml", 3, "c"),
    )
    _fake_tool(tmp_path, monkeypatch, output)
    outcome = run_adapter_gate(_project(tmp_path), WORKFLOW, load_adapters())
    assert outcome.word == "fail"
    assert [f.file for f in outcome.findings] == [None, None, None]
    assert all(f.evidence_ref.startswith("sha256:") for f in outcome.findings)
    assert "\x1b" not in outcome.findings[0].remediation
    assert outcome.findings[2].severity == "medium"
    assert "unknown severity label 'SPICY'" in outcome.findings[2].remediation


def test_workflow_auditor_is_started_with_its_offline_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []
    real_run = verifier_adapters._run

    def spy(root: Path, argv: list[str], *, seconds: float):  # type: ignore[no-untyped-def]
        started.append(list(argv))
        return real_run(root, argv, seconds=seconds)

    def no_ledger(*args: object, **kwargs: object) -> None:
        raise AssertionError("a network-free adapter wrote to the egress ledger")

    script = _fake_tool(tmp_path, monkeypatch, _sarif())
    monkeypatch.setattr(verifier_adapters, "_run", spy)
    monkeypatch.setattr(verifier_adapters, "_record_network_use", no_ledger)
    monkeypatch.setenv(egress_ledger.NO_NETWORK_ENV, "1")
    outcome = run_adapter_gate(_project(tmp_path), WORKFLOW, load_adapters())
    assert outcome.word == "pass"
    prefix = [sys.executable, str(script)]
    assert started == [
        [*prefix, "--version"],
        [*prefix, "--offline", "--format", "sarif", "."],
    ]


# ------------------------------------------------------- the Python analyser


def test_python_analyser_json_maps_to_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = _bandit(
        _bandit_issue("B602", "HIGH", "./src/app.py", 5, "shell"),
        _bandit_issue("B307", "MEDIUM", "src/app.py", 9),
        _bandit_issue("B101", "LOW", "tests/t.py", 2),
    )
    _fake_tool(tmp_path, monkeypatch, output, exit_code=1, version="bandit 1.9.4")
    outcome = run_adapter_gate(_project(tmp_path), PYTHON, load_adapters())
    assert outcome.word == "fail"
    rows = [(f.id, f.severity, f.file, f.line) for f in outcome.findings]
    assert rows == [
        ("bandit:B602", "high", "src/app.py", 5),
        ("bandit:B307", "medium", "src/app.py", 9),
        ("bandit:B101", "low", "tests/t.py", 2),
    ]
    first = outcome.findings[0]
    assert first.category == "sample_test"
    assert first.remediation == "shell"
    assert first.tool_version == "bandit 1.9.4"
    assert "the tool exited 1" in outcome.note


def test_python_analyser_low_findings_with_exit_one_warn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The tool exits 1 whenever it reports an issue, whatever its level.
    output = _bandit(_bandit_issue("B101", "LOW", "t.py", 2))
    _fake_tool(tmp_path, monkeypatch, output, exit_code=1)
    outcome = run_adapter_gate(_project(tmp_path), PYTHON, load_adapters())
    assert outcome.word == "warn"


def test_python_analyser_clean_report_passes_and_its_errors_are_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A file the tool could not parse is in its own errors list, which RACT
    # does not read: the docs say a pass does not mean every file was read.
    errors = ({"filename": "./broken.py", "reason": "syntax error"},)
    _fake_tool(tmp_path, monkeypatch, _bandit(errors=errors))
    outcome = run_adapter_gate(_project(tmp_path), PYTHON, load_adapters())
    assert outcome.word == "pass"
    assert outcome.findings == ()


def test_python_analyser_crash_fails_with_the_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exit 2 is what the tool gives for two .bandit files in the project.
    _fake_tool(tmp_path, monkeypatch, "", exit_code=2)
    outcome = run_adapter_gate(_project(tmp_path), PYTHON, load_adapters())
    assert outcome.word == "fail"
    assert outcome.findings[0].id == "bandit:exit:2"


def test_python_analyser_error_object_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_tool(tmp_path, monkeypatch, json.dumps({"errors": []}))
    outcome = run_adapter_gate(_project(tmp_path), PYTHON, load_adapters())
    assert outcome.word == "not_run"
    assert "/results is missing" in outcome.note


# ------------------------------------------------------------ ship and doctor


def test_a_built_in_tool_gate_runs_without_allow_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    (root / "ract.ship.yaml").write_text(
        f"gates:\n  - id: {PYTHON}\n    phase: dependencies\n    kind: adapter\n"
        "    blocking: true\n",
        encoding="utf-8",
    )
    output = _bandit(_bandit_issue("B602", "HIGH", "a.py", 1))
    _fake_tool(tmp_path, monkeypatch, output, exit_code=1)
    out = io.StringIO()
    code = check_project(
        root, trust_project=True, out=out, width=40, allow_commands=False
    )
    text = out.getvalue()
    assert code == 1, text
    assert f"  {PYTHON}  fail\n" in text
    assert all(len(line) <= 40 for line in text.splitlines())


def test_doctor_lists_the_two_tools_with_their_licenses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(verifier_adapters, "resolve_tool", lambda tool, root=None: None)
    rows = verifier_adapters.doctor_rows(_project(tmp_path), trusted=False)
    by_name = {row["name"]: row for row in rows}
    assert by_name[WORKFLOW]["license"] == "MIT"
    assert by_name[PYTHON]["license"] == "Apache-2.0"
    assert by_name[WORKFLOW]["network"] == "none"
    assert by_name[PYTHON]["network"] == "none"
    assert by_name[WORKFLOW]["found"] is False
    for width in (80, 60, 40):
        lines = verifier_adapters.doctor_lines(rows, width)
        assert all(len(line) <= width for line in lines)


# ------------------------------------------------------------ live runs

_NOT_LIVE = (
    "live proof not done: {} is not on PATH, and the tests never install "
    "or download a tool"
)


@pytest.mark.skipif(shutil.which(PYTHON) is None, reason=_NOT_LIVE.format(PYTHON))
def test_live_python_analyser_reports_a_shell_call(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "a.py").write_text(
        "import subprocess\n"
        "def run(cmd):\n"
        "    return subprocess.call(cmd, shell=True)\n",
        encoding="utf-8",
    )
    outcome = run_adapter_gate(root, PYTHON, load_adapters())
    assert outcome.word == "fail", outcome.note
    assert any(f.file == "a.py" and f.line == 3 for f in outcome.findings)
    assert outcome.findings[0].tool_version.startswith("bandit")


@pytest.mark.skipif(shutil.which(WORKFLOW) is None, reason=_NOT_LIVE.format(WORKFLOW))
def test_live_workflow_auditor_reports_a_template_injection(tmp_path: Path) -> None:
    root = _project(tmp_path)
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "ci.yml").write_text(
        "on: issues\n"
        "permissions: {}\n"
        "jobs:\n"
        "  echo:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        '      - run: echo "${{ github.event.issue.title }}"\n',
        encoding="utf-8",
    )
    outcome = run_adapter_gate(root, WORKFLOW, load_adapters())
    assert outcome.word == "fail", outcome.note
    assert any(
        f.id.startswith("zizmor:zizmor/template-injection")
        and (f.file or "").endswith("ci.yml")
        for f in outcome.findings
    )
