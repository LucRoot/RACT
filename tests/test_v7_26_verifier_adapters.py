"""V7-26 (WP7): verifier adapters are data, their output is hostile evidence, and a gate that
could not run is not_run.

The contract tests run the built-in fixture adapter end to end against a tiny fake tool: a
Python script started through the adapter's own bounded runner, with RACT's tool lookup
pointed at it.
"""

from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path

import pytest

from ract import egress_ledger, ship_check, trust, verifier_adapters
from ract.ship_cli import check_project
from ract.ship_manifest import Gate, Manifest, ManifestError, parse_manifest
from ract.verifier_adapters import (
    AdapterError,
    AdapterSet,
    load_adapters,
    parse_definition,
    run_adapter_gate,
)

FIXTURE = "contract-fixture"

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
  severities:
    HIGH: high
    LOW: low
"""


def _definition(text: str = DEFINITION, **changes: str) -> bytes:
    for old, new in changes.items():
        text = text.replace(old, new)
    return text.encode("utf-8")


@pytest.fixture(autouse=True)
def _network_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(egress_ledger, "_no_network", False)
    monkeypatch.delenv(egress_ledger.NO_NETWORK_ENV, raising=False)


def _fake_tool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    output: str,
    *,
    exit_code: int = 0,
    version: str = "fixture 1.2.3",
) -> Path:
    """A fake tool on the lookup: prints *output* and exits *exit_code*."""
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


def _results(*items: dict) -> str:
    return json.dumps({"results": list(items)})


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------------------------------------------------------------- the schema


def test_adapter_definition_with_an_unknown_key_is_refused() -> None:
    with pytest.raises(AdapterError, match="unknown key install"):
        parse_definition(
            _definition(DEFINITION + "install: [pip, install, x]\n"), "test"
        )
    with pytest.raises(AdapterError, match="map: unknown key evaluate"):
        parse_definition(_definition(DEFINITION + "  evaluate: /x\n"), "test")


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"network: none": "network: sometimes"}, "network must be one of"),
        ({"kind: dependency": "kind: shell"}, "kind must be one of"),
        ({"output: json": "output: xml"}, "output must be one of"),
        (
            {
                'run: [sample-auditor, --json, "{project}"]': 'run: "sample-auditor {project}"'
            },
            "never a string",
        ),
        ({"run: [sample-auditor,": "run: [./sample-auditor,"}, "never a path"),
        ({'"{project}"]': '"{home}"]'}, "braces are not allowed"),
        (
            {"version_probe: [sample-auditor,": "version_probe: [other-tool,"},
            "same tool",
        ),
        ({"HIGH: high": "HIGH: severe"}, "a level is one of"),
        ({"name: sample-auditor": "name: Sample Auditor"}, "name must be"),
        ({"  findings: /results": "  findings: results"}, "must start with /"),
        ({"  id: /id": "  id: /items/*/id"}, "only in the findings place"),
        ({"network: none": "network: optional"}, "needs offline_run"),
    ],
)
def test_a_bad_definition_is_refused_and_named(change: dict, named: str) -> None:
    with pytest.raises(AdapterError, match=named):
        parse_definition(_definition(**change), "test")


def test_a_definition_with_a_hidden_character_is_refused() -> None:
    with pytest.raises(AdapterError, match="hidden character"):
        parse_definition(
            _definition(**{"license: Apache-2.0": "license: Apache‮-2.0"}), "t"
        )


def test_a_definition_over_the_cap_is_refused_before_parsing() -> None:
    big = DEFINITION + "#" + "x" * verifier_adapters.MAX_DEFINITION_BYTES + "\n"
    with pytest.raises(AdapterError, match="over"):
        parse_definition(big.encode(), "test")


def test_the_built_in_definitions_are_the_fixture_and_two_tools() -> None:
    builtin = verifier_adapters.builtin_definitions()
    assert sorted(builtin) == ["bandit", FIXTURE, "zizmor"]
    fixture = builtin[FIXTURE]
    assert fixture.network == "none"
    assert "fixture" in fixture.source


# ---------------------------------------------------------------- the output


def test_adapter_output_is_size_and_depth_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    deep = "[" * 40 + "]" * 40
    _fake_tool(tmp_path, monkeypatch, json.dumps({"results": json.loads(deep)}))
    outcome = run_adapter_gate(root, FIXTURE, load_adapters())
    assert outcome.word == "not_run"
    assert "nested deeper than 32" in outcome.note

    monkeypatch.setattr(verifier_adapters, "MAX_OUTPUT_BYTES", 64)
    _fake_tool(tmp_path, monkeypatch, _results({"id": "x" * 200, "level": "HIGH"}))
    outcome = run_adapter_gate(root, FIXTURE, load_adapters())
    assert outcome.word == "not_run"
    assert "passed the 64-byte cap" in outcome.note
    assert not outcome.findings


def test_unknown_severity_maps_to_medium_with_a_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_tool(
        tmp_path,
        monkeypatch,
        _results(
            {"id": "A-1", "level": "SPICY", "rule": "pinning"},
            {"id": "A-2", "level": "LOW"},
        ),
    )
    outcome = run_adapter_gate(_project(tmp_path), FIXTURE, load_adapters())
    by_id = {f.id: f for f in outcome.findings}
    assert by_id["contract-fixture:A-1"].severity == "medium"
    assert by_id["contract-fixture:A-2"].severity == "low"
    # The fixture's fail_at is medium: an unknown label is graded at fail_at.
    assert "1 unknown severity labels graded at medium (first: 'SPICY')" in outcome.note
    assert "unknown severity label 'SPICY'" in by_id["contract-fixture:A-1"].remediation
    assert outcome.word == "fail"


def test_findings_go_through_the_finding_schema_and_strings_are_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_tool(
        tmp_path,
        monkeypatch,
        _results(
            {
                "id": "B-1\x1b[31m",
                "level": "HIGH",
                "rule": "evil‮rule",
                "location": {"path": "src/app.py", "line": 7},
                "advice": "upgrade\r\nnow" + "!" * 500,
            },
            {"id": "B-2", "level": "NOTE", "location": {"path": "x.py"}},
        ),
    )
    outcome = run_adapter_gate(_project(tmp_path), FIXTURE, load_adapters())
    first, second = outcome.findings
    assert "\x1b" not in first.id and "‮" not in first.category
    assert first.file == "src/app.py" and first.line == 7
    assert first.evidence_ref == "path:src/app.py:7"
    assert "\n" not in first.remediation and len(first.remediation) < 260
    assert first.tool == FIXTURE and first.tool_version == "fixture 1.2.3"
    assert first.offline is True and first.network_used is False
    assert second.severity == "info"
    assert second.evidence_ref.startswith(
        "sha256:"
    )  # no line: a digest, never the value
    assert outcome.word == "fail"


def test_the_field_map_walks_nested_lists_and_reads_one_level_up() -> None:
    adapter = parse_definition(
        _definition(
            **{
                "  findings: /results": "  findings: /deps/*/vulns",
                "  id: /id": "  id: /id\n  category: ^/name",
            }
        ),
        "test",
    )
    data = {
        "deps": [
            {"name": "alpha", "vulns": [{"id": "V-1", "level": "HIGH"}]},
            {"name": "beta", "vulns": [{"id": "V-2", "level": "LOW"}]},
        ]
    }
    parsed = verifier_adapters.findings_from_output(
        adapter, data, tool_version="1", network_used=False
    )
    assert [(f.id, f.category, f.severity) for f in parsed.findings] == [
        ("sample-auditor:V-1", "alpha", "high"),
        ("sample-auditor:V-2", "beta", "low"),
    ]


def test_a_tool_that_exits_non_zero_with_no_parsable_output_fails_with_its_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_tool(tmp_path, monkeypatch, "Traceback: boom", exit_code=3)
    outcome = run_adapter_gate(_project(tmp_path), FIXTURE, load_adapters())
    assert outcome.word == "fail"
    (finding,) = outcome.findings
    assert finding.id == "contract-fixture:exit:3"
    assert finding.evidence_ref.startswith("sha256:")
    assert "tool exited 3" in outcome.note
    assert "boom" not in outcome.note


def test_unparsable_output_with_exit_zero_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_tool(tmp_path, monkeypatch, "")
    outcome = run_adapter_gate(_project(tmp_path), FIXTURE, load_adapters())
    assert outcome.word == "not_run"


def test_a_non_zero_exit_with_no_findings_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_tool(tmp_path, monkeypatch, json.dumps({"error": "db"}), exit_code=2)
    outcome = run_adapter_gate(_project(tmp_path), FIXTURE, load_adapters())
    assert outcome.word == "not_run"
    assert "exited 2" in outcome.note


def test_a_clean_run_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_tool(tmp_path, monkeypatch, _results())
    outcome = run_adapter_gate(_project(tmp_path), FIXTURE, load_adapters())
    assert outcome.word == "pass"
    assert outcome.network == "none"


# ---------------------------------------------------------------- network and tools


def _with(adapter_text: bytes) -> AdapterSet:
    adapter = parse_definition(adapter_text, "test")
    return AdapterSet(builtin={adapter.name: adapter})


NETWORKED = DEFINITION.replace("network: none", "network: required")
OPTIONAL = DEFINITION.replace("network: none", "network: optional") + (
    'offline_run: [sample-auditor, --offline, "{project}"]\n'
)


def test_network_required_adapter_does_not_run_without_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _fake_tool(tmp_path, monkeypatch, _results())
    adapters = _with(NETWORKED.encode())
    outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", adapters)
    assert outcome.word == "not_run"
    assert "--allow-network sample-auditor" in outcome.note
    assert outcome.network == "refused"
    assert script.exists()
    outcome = run_adapter_gate(
        _project(tmp_path / "b"), "sample-auditor", adapters, ["sample-auditor"]
    )
    assert outcome.word == "pass"
    assert outcome.network == "used"
    assert "network used (--allow-network sample-auditor)" in outcome.note
    records = [r for r in egress_ledger.read() if r.get("kind") == "verifier"]
    assert records and records[-1]["purpose"] == "verifier sample-auditor"


def test_no_network_beats_allow_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_tool(tmp_path, monkeypatch, _results({"id": "N-1", "level": "LOW"}))
    monkeypatch.setattr(egress_ledger, "_no_network", True)
    outcome = run_adapter_gate(
        _project(tmp_path),
        "sample-auditor",
        _with(NETWORKED.encode()),
        ["sample-auditor"],
    )
    assert outcome.word == "not_run"
    assert "--no-network wins over --allow-network" in outcome.note
    # An optional adapter runs offline instead, and its findings say so.
    outcome = run_adapter_gate(
        _project(tmp_path / "b"),
        "sample-auditor",
        _with(OPTIONAL.encode()),
        ["sample-auditor"],
    )
    assert outcome.network == "none"
    assert all(f.network_used is False and f.offline for f in outcome.findings)
    assert "--no-network wins" in outcome.note


def test_an_optional_adapter_uses_its_offline_argv_without_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "argv_tool.py"
    script.write_text(
        "import json, sys\n"
        "if sys.argv[1:2] == ['--version']:\n"
        "    print('1')\n"
        "    raise SystemExit(0)\n"
        "print(json.dumps({'results': [{'id': sys.argv[1], 'level': 'LOW'}]}))\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        verifier_adapters,
        "resolve_tool",
        lambda tool, root=None: [sys.executable, str(script)],
    )
    outcome = run_adapter_gate(
        _project(tmp_path), "sample-auditor", _with(OPTIONAL.encode())
    )
    assert [f.id for f in outcome.findings] == ["sample-auditor:--offline"]
    outcome = run_adapter_gate(
        _project(tmp_path / "b"),
        "sample-auditor",
        _with(OPTIONAL.encode()),
        ["sample-auditor"],
    )
    assert [f.id for f in outcome.findings] == ["sample-auditor:--json"]
    assert outcome.findings[0].network_used is True


def test_missing_tool_is_not_run_not_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    outcome = run_adapter_gate(_project(tmp_path), FIXTURE, load_adapters())
    assert outcome.word == "not_run"
    assert "not on PATH" in outcome.note and "never installs" in outcome.note
    outcome = run_adapter_gate(_project(tmp_path), "no-such-adapter", load_adapters())
    assert outcome.word == "not_run"


def test_the_tool_lookup_skips_the_project_and_relative_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    planted = root / "bin"
    planted.mkdir()
    name = "sample-auditor" + (".exe" if sys.platform == "win32" else "")
    tool = planted / name
    tool.write_bytes(b"#!/bin/sh\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(planted), "bin", "."]))
    monkeypatch.chdir(root)
    assert verifier_adapters.resolve_tool("sample-auditor", root) is None
    outside = tmp_path / "tools"
    outside.mkdir()
    (outside / name).write_bytes(b"#!/bin/sh\n")
    (outside / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(outside))
    assert verifier_adapters.resolve_tool("sample-auditor", root) == [
        str(outside / name)
    ]


def test_an_old_or_missing_offline_snapshot_is_refused_in_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "db"
    text = DEFINITION + (
        f"offline_data:\n  path: {database.as_posix()}\n  max_age_days: 7\n"
    )
    adapters = _with(text.encode())
    _fake_tool(tmp_path, monkeypatch, _results())
    outcome = run_adapter_gate(_project(tmp_path), "sample-auditor", adapters)
    assert outcome.word == "not_run"
    assert "no local database" in outcome.note and "never downloads" in outcome.note
    database.mkdir()
    old = time.time() - 30 * 86400
    os.utime(database, (old, old))
    outcome = run_adapter_gate(_project(tmp_path / "b"), "sample-auditor", adapters)
    assert outcome.word == "not_run"
    assert "30 days old" in outcome.note and "allows 7" in outcome.note
    os.utime(database, None)
    outcome = run_adapter_gate(_project(tmp_path / "c"), "sample-auditor", adapters)
    assert outcome.word == "pass"


# ---------------------------------------------------------------- trust and the manifest


def _repo_adapter(root: Path, text: bytes = DEFINITION.encode()) -> Path:
    folder = root / ".ract" / "verifiers"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "sample.yaml"
    path.write_bytes(text)
    return path


def test_a_repository_definition_is_a_trust_item_over_its_bytes(tmp_path: Path) -> None:
    root = _project(tmp_path)
    path = _repo_adapter(root)
    items = [i for i in trust.trust_items(root) if i.kind == "adapter"]
    assert len(items) == 1 and items[0].name == "sample-auditor"
    assert "network none" in items[0].detail and "Apache-2.0" in items[0].detail
    before = trust.digest(root)
    path.write_bytes(DEFINITION.replace("LOW: low", "LOW: info").encode())
    assert trust.digest(root) != before


def test_a_refused_repository_definition_refuses_the_repository(tmp_path: Path) -> None:
    root = _project(tmp_path)
    _repo_adapter(root, (DEFINITION + "install: yes\n").encode())
    items = [i for i in trust.trust_items(root) if i.kind == "adapter"]
    assert items and items[0].refused
    assert "unknown key install" in items[0].detail
    assert not trust.is_trusted(root)


def test_a_repository_cannot_shadow_a_built_in_adapter(tmp_path: Path) -> None:
    root = _project(tmp_path)
    _repo_adapter(root, _definition(**{"sample-auditor": FIXTURE}))
    (definition,) = verifier_adapters.repository_definitions(
        root, verifier_adapters.builtin_definitions()
    )
    assert definition.adapter is None and "already named" in (definition.refusal or "")


def test_an_adapter_gate_is_accepted_by_the_manifest() -> None:
    text = b"gates:\n  - id: contract-fixture\n    phase: dependencies\n    kind: adapter\n    blocking: true\n"
    manifest = parse_manifest(text, Path("ract.ship.yaml"), frozenset())
    assert manifest.gates[0].kind == "adapter"
    with pytest.raises(ManifestError, match="adapter's name"):
        parse_manifest(
            text.replace(b"contract-fixture", b"Bad.Name"), Path("x"), frozenset()
        )


def _ship_project(tmp_path: Path, gate: str = FIXTURE) -> Path:
    root = _project(tmp_path)
    (root / "ract.ship.yaml").write_text(
        f"gates:\n  - id: {gate}\n    phase: dependencies\n    kind: adapter\n"
        "    blocking: true\n",
        encoding="utf-8",
    )
    return root


def test_ship_check_runs_a_declared_adapter_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_tool(tmp_path, monkeypatch, _results({"id": "C-1", "level": "HIGH"}))
    out = io.StringIO()
    code = check_project(_ship_project(tmp_path), trust_project=True, out=out, width=60)
    text = out.getvalue()
    assert code == 1
    assert "phase dependencies\n  contract-fixture  fail\n" in text
    assert all(len(line) <= 60 for line in text.splitlines())


def test_ship_check_refuses_an_untrusted_repository_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ship_project(tmp_path, "sample-auditor")
    _repo_adapter(root)
    out = io.StringIO()
    assert check_project(root, trust_project=False, out=out) == 2
    assert "manifest: untrusted (exit 2)" in out.getvalue()


def test_ship_check_uses_a_trusted_repository_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ship_project(tmp_path, "sample-auditor")
    _repo_adapter(root)
    _fake_tool(tmp_path, monkeypatch, _results())
    out = io.StringIO()
    assert check_project(root, trust_project=True, out=out, allow_commands=True) == 0, (
        out.getvalue()
    )


def test_run_check_without_adapters_knows_only_the_built_in_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    _repo_adapter(root)
    manifest = Manifest(
        path=root / "ract.ship.yaml",
        digest="0" * 64,
        gates=(Gate("sample-auditor", "dependencies", "adapter", True),),
    )
    result = ship_check.run_check(root, manifest)
    assert result.results[0].word == "not_run"
    assert result.exit_code == ship_check.EXIT_FAILED


# ---------------------------------------------------------------- doctor


def test_doctor_lists_each_adapter_without_starting_an_untrusted_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    _repo_adapter(root)
    started: list[str] = []
    monkeypatch.setattr(
        verifier_adapters, "resolve_tool", lambda tool, root=None: [f"/tools/{tool}"]
    )
    monkeypatch.setattr(
        verifier_adapters,
        "probe_version",
        lambda adapter, prefix, root: started.append(adapter.name) or "9.9",
    )
    rows = verifier_adapters.doctor_rows(root, trusted=False)
    by_name = {row["name"]: row for row in rows}
    assert by_name[FIXTURE]["version"] == "9.9"
    assert by_name["sample-auditor"]["version"] is None
    assert "not trusted" in by_name["sample-auditor"]["note"]
    assert sorted(started) == ["bandit", FIXTURE, "zizmor"]
    assert by_name["sample-auditor"]["license"] == "Apache-2.0"
    assert by_name["sample-auditor"]["network"] == "none"
    for width in (80, 60, 40):
        lines = verifier_adapters.doctor_lines(rows, width)
        assert all(len(line) <= width for line in lines)


def test_doctor_adapters_flag_prints_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from ract import cli

    root = _project(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert cli.main(["doctor", "--adapters", "--config", str(root / "ract.yaml")]) == 0
    text = capsys.readouterr().out
    assert "contract-fixture: not found" in text
    assert (
        cli.main(
            ["doctor", "--adapters", "--json", "--config", str(root / "ract.yaml")]
        )
        == 0
    )
    rows = json.loads(capsys.readouterr().out)["adapters"]
    by_name = {row["name"]: row for row in rows}
    assert by_name[FIXTURE]["found"] is False
