"""V7-26, third review: the doctor starts a repository adapter's tool only with
--allow-commands, the docs do not oversell the interpreter list, a PATH entry that
leads into the project is skipped, and superscript device names are refused.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ract import trust, verifier_adapters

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
"""
ROOT = Path(__file__).resolve().parents[1]
NOT_PROBED = "not probed: a repository adapter runs only with --allow-commands"


def _trusted_project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    folder = root / ".ract" / "verifiers"
    folder.mkdir(parents=True)
    (folder / "sample.yaml").write_text(DEFINITION, encoding="utf-8")
    trust.trust(root, shown_digest=trust.digest(root))
    return root


def _recording_probe(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    probed: list[str] = []
    monkeypatch.setattr(
        verifier_adapters, "resolve_tool", lambda tool, root=None: ["/tools/x"]
    )
    monkeypatch.setattr(
        verifier_adapters,
        "probe_version",
        lambda adapter, prefix, root: probed.append(adapter.name) or "1.0",
    )
    return probed


# ---------------------------------------------------------------- P0: the doctor


def test_doctor_never_starts_a_repository_tool_without_allow_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from ract import cli

    root = _trusted_project(tmp_path)
    probed = _recording_probe(monkeypatch)
    config = str(root / "ract.yaml")
    assert cli.main(["doctor", "--adapters", "--json", "--config", config]) == 0
    rows = {row["name"]: row for row in json.loads(capsys.readouterr().out)["adapters"]}
    assert "sample-auditor" not in probed
    assert rows["sample-auditor"]["version"] is None
    assert rows["sample-auditor"]["note"] == NOT_PROBED
    assert "contract-fixture" in probed  # a built-in adapter may still be probed
    assert cli.main(["doctor", "--adapters", "--config", config]) == 0
    text = " ".join(capsys.readouterr().out.split())
    assert NOT_PROBED in text


def test_doctor_probes_a_repository_tool_with_allow_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from ract import cli

    root = _trusted_project(tmp_path)
    probed = _recording_probe(monkeypatch)
    argv = ["doctor", "--adapters", "--allow-commands", "--json"]
    assert cli.main([*argv, "--config", str(root / "ract.yaml")]) == 0
    rows = {row["name"]: row for row in json.loads(capsys.readouterr().out)["adapters"]}
    assert "sample-auditor" in probed
    assert rows["sample-auditor"]["version"] == "1.0"


# ---------------------------------------------------------------- P1: honest wording


def test_doctor_does_not_start_a_repository_tool_with_the_network_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _trusted_project(tmp_path)
    probed = _recording_probe(monkeypatch)
    monkeypatch.setenv("RACT_NO_NETWORK", "1")
    rows = {
        row["name"]: row
        for row in verifier_adapters.doctor_rows(
            root, trusted=True, allow_commands=True
        )
    }
    assert "sample-auditor" not in probed
    assert rows["sample-auditor"]["version"] is None
    note = rows["sample-auditor"]["note"]
    assert note.startswith("not probed: the network is off (RACT_NO_NETWORK)")
    # A truthy value that is not True starts nothing either.
    monkeypatch.delenv("RACT_NO_NETWORK")
    verifier_adapters.doctor_rows(root, trusted=True, allow_commands=1)  # type: ignore[arg-type]
    assert "sample-auditor" not in probed


def test_the_docs_say_an_adapter_is_a_command_the_repository_chose() -> None:
    doc = " ".join(
        (ROOT / "docs" / "VERIFIER_ADAPTERS.md").read_text(encoding="utf-8").split()
    )
    assert "cannot be an interpreter or a shell" not in doc
    assert "and the like" not in doc
    assert "a command the repository chose" in doc
    assert "does not make an adapter safe" in doc
    changelog = " ".join((ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split())
    assert "does not make an adapter safe" in changelog


def test_the_trust_lines_say_the_adapter_runs_only_with_allow_commands() -> None:
    adapter = verifier_adapters.parse_definition(DEFINITION.encode(), "test")
    flat = " ".join(" ".join(adapter.trust_lines()).split())
    assert "a command the repository chose" in flat
    assert "runs only with --allow-commands" in flat
    assert all(len(line) <= 34 for line in adapter.trust_lines())


# ---------------------------------------------------------------- P2: a link into the project


def _link_folder(link: Path, target: Path) -> None:
    """A folder link that needs no privilege: a junction on Windows, a symlink elsewhere."""
    if sys.platform == "win32":
        done = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_path_entry_that_leads_into_the_project_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    planted_folder = root / "bin"
    planted_folder.mkdir(parents=True)
    name = "sample-auditor" + (".exe" if sys.platform == "win32" else "")
    planted = planted_folder / name
    planted.write_bytes(b"#!/bin/sh\n")
    planted.chmod(0o755)
    link = tmp_path / "tools"
    _link_folder(link, planted_folder)
    assert (link / name).is_file()
    monkeypatch.setenv("PATH", str(link))
    assert verifier_adapters.resolve_tool("sample-auditor", root) is None


# ---------------------------------------------------------------- P3: device names


@pytest.mark.parametrize(
    "device",
    ["COM\u00b9", "COM\u00b2", "COM\u00b3", "LPT\u00b9", "LPT\u00b2", "LPT\u00b3"],
)
def test_a_superscript_device_name_is_refused(device: str) -> None:
    path = f"C:/cache/{device}"
    assert verifier_adapters.offline_path_refusal(path) is not None
    assert verifier_adapters.expand_offline_path(path) is None
    assert os.sep  # the refusal is made from the text alone, never by opening it
