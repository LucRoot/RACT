"""`ract ship report`, `ract ship approve` and `ract ship verify` (v0.7 WP6, V7-24).

The report (schema ``ract.ship/1``) is a record of the checks listed, not a
security audit; it is identified by its digest and carries ``signature:
unsigned`` (ADR-0052 D5: the report is unsigned, the approval is the signed
object). The approval (``ract.ship.approval/1``) is terminal-only: it refuses
a report with a blocking failure, a report for a commit that is not HEAD, or
a dirty tree, and it is refused headless. ``ract ship verify`` checks the
digest, the commit and, with ``--require-approval``, that an approval of that
digest exists and verifies; it exits 0, 1 or 3.
"""

from __future__ import annotations

import json
import os
import sys
import subprocess
from pathlib import Path


from ract import ship_report
from ract.ship_manifest import MANIFEST_NAME

_CLEAN_MANIFEST = """\
gates:
  - id: workflow-pins
    phase: static
    kind: builtin
    blocking: true
"""


def _repo(tmp_path: Path, *, manifest: str = _CLEAN_MANIFEST) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    (root / MANIFEST_NAME).write_text(manifest, encoding="utf-8", newline="\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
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
            "first",
        ],
        cwd=root,
        check=True,
    )
    return root


def _state(tmp_path: Path) -> Path:
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    return state


def _run_report(root: Path, state: Path) -> Path:
    out = ship_report.report(root, state_dir=state, trust_project=True)
    assert out.returncode == 0
    return out.report_path


# ------------------------------------------------------------------ report


def test_a_report_is_written_outside_the_workspace(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    assert path.is_file() and state in path.parents
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema"] == "ract.ship/1"
    assert data["signature"] == "unsigned"
    assert data["commit"]
    assert data["manifest_digest"]
    assert data["report_digest"]


def test_the_report_digest_changes_with_any_finding(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    clean = json.loads(_run_report(root, state).read_text(encoding="utf-8"))
    (root / "tracked.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    dirty = json.loads(_run_report(root, state).read_text(encoding="utf-8"))
    assert clean["report_digest"] != dirty["report_digest"]
    assert dirty["dirty"] is True


def test_the_report_shows_every_gate_and_the_fixed_sentence(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    import io

    buffer = io.StringIO()
    out = ship_report.report(root, state_dir=state, trust_project=True, out=buffer)
    assert out.returncode == 0
    text = buffer.getvalue()
    for line in (
        "commit:",
        "tree: clean",
        "RACT version:",
        "manifest hash:",
        "gates: 1 pass",
        "findings: none",
        "signature: unsigned",
        "report digest:",
    ):
        assert line in text, line
    # The fixed sentence wraps to the screen width (40 to 80 columns), never cut.
    assert (
        "These checks passed. This is a record of the checks listed, not a security audit."
        in " ".join(text.split())
    )
    assert all(len(line) <= 80 for line in text.splitlines())


def test_a_report_for_a_failing_check_records_the_failure(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        manifest=(
            "gates:\n"
            "  - id: lockfile\n"
            "    phase: dependencies\n"
            "    kind: builtin\n"
            "    blocking: true\n"
        ),
    )
    (root / "pyproject.toml").write_text(
        "[project]\nname = 't'\ndependencies = ['httpx']\n", encoding="utf-8"
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    state = _state(tmp_path)
    out = ship_report.report(root, state_dir=state, trust_project=True)
    assert out.returncode == 1
    data = json.loads(out.report_path.read_text(encoding="utf-8"))
    words = {g["id"]: g["word"] for g in data["gates"]}
    assert words["lockfile"] == "fail"


def test_the_report_refuses_to_write_into_the_workspace_without_out(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    out = ship_report.report(root, state_dir=state, trust_project=True)
    assert out.returncode == 0
    workspace_files = [p.name for p in root.iterdir()]
    assert not any(
        p.endswith(".json") and p.startswith("report") for p in workspace_files
    )


# ---------------------------------------------------------------- approve


def test_approve_refuses_a_stale_commit(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    (root / "tracked.txt").write_text("changed", encoding="utf-8")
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
            "second",
        ],
        cwd=root,
        check=True,
    )
    result = ship_report.approve(
        root, path, reason="ok", state_dir=state, interactive=True
    )
    assert result.returncode == 2


def test_approve_refuses_a_dirty_tree(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    (root / "tracked.txt").write_text("changed", encoding="utf-8")
    result = ship_report.approve(
        root, path, reason="ok", state_dir=state, interactive=True
    )
    assert result.returncode == 2


def test_approve_refuses_a_report_made_on_a_dirty_tree(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    (root / MANIFEST_NAME).write_text(
        _CLEAN_MANIFEST + "# edited\n", encoding="utf-8", newline="\n"
    )
    path = _run_report(root, state)
    assert json.loads(path.read_text(encoding="utf-8"))["dirty"] is True
    subprocess.run(["git", "checkout", "--", MANIFEST_NAME], cwd=root, check=True)
    result = ship_report.approve(
        root, path, reason="ok", state_dir=state, interactive=True
    )
    assert result.returncode == 2
    assert "dirty tree" in result.message
    assert not ship_report.approval_path(path).exists()


def test_approve_is_refused_headless(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    result = ship_report.approve(
        root, path, reason="", state_dir=state, interactive=False
    )
    assert result.returncode == 2


def test_an_approval_records_the_digest_and_the_reason(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    result = ship_report.approve(
        root,
        path,
        reason="reviewed on a quiet machine",
        state_dir=state,
        interactive=True,
    )
    assert result.returncode == 0
    approval_path = ship_report.approval_path(path)
    assert approval_path.is_file()
    data = json.loads(approval_path.read_text(encoding="utf-8"))
    assert data["schema"] == "ract.ship.approval/1"
    assert data["reason"] == "reviewed on a quiet machine"
    report = json.loads(path.read_text(encoding="utf-8"))
    assert data["report_digest"] == report["report_digest"]


def test_approve_refuses_a_report_with_a_blocking_failure(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    (root / "pyproject.toml").write_text(
        "[project]\nname = 't'\ndependencies = ['httpx']\n", encoding="utf-8"
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    (root / MANIFEST_NAME).write_text(
        "gates:\n"
        "  - id: lockfile\n"
        "    phase: dependencies\n"
        "    kind: builtin\n"
        "    blocking: true\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    failing = ship_report.report(root, state_dir=state, trust_project=True)
    assert failing.returncode == 1
    result = ship_report.approve(
        root, failing.report_path, reason="no", state_dir=state, interactive=True
    )
    assert result.returncode == 2


# ----------------------------------------------------------------- verify


def test_verify_exit_3_when_approval_is_missing(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    result = ship_report.verify(root, path, require_approval=True, state_dir=state)
    assert result.returncode == 3


def test_verify_passes_without_the_approval_requirement(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    approved = ship_report.approve(
        root, path, reason="ok", state_dir=state, interactive=True
    )
    assert approved.returncode == 0
    result = ship_report.verify(root, path, require_approval=False, state_dir=state)
    assert result.returncode == 0


def test_verify_exit_0_with_a_signed_approval(tmp_path: Path, monkeypatch) -> None:
    """With an operator key, approve signs and verify --require-approval accepts."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
    )

    import ract.policy.operator_key as operator_key

    test_key = Ed25519PrivateKey.generate()
    public_bytes = test_key.public_key().public_bytes_raw()
    pk = operator_key.PublicKey(
        key_id=operator_key.key_id(public_bytes), public_key=public_bytes
    )
    monkeypatch.setattr(operator_key, "load_public", lambda config=None: pk)
    monkeypatch.setattr(operator_key, "pinned", lambda config=None: pk)
    monkeypatch.setattr(
        operator_key, "unlock", lambda passphrase, config=None: test_key
    )
    monkeypatch.setattr(
        operator_key, "read_passphrase", lambda prompt="", confirm=False: "test"
    )

    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    approved = ship_report.approve(
        root, path, reason="signed for the test", state_dir=state, interactive=True
    )
    assert approved.returncode == 0
    data = json.loads(ship_report.approval_path(path).read_text(encoding="utf-8"))
    assert data["signature"] != "unsigned"
    result = ship_report.verify(root, path, require_approval=True, state_dir=state)
    assert result.returncode == 0


def test_verify_does_not_read_the_working_tree(tmp_path: Path) -> None:
    """A change made after the checks, and not committed, still gives exit 0."""
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    (root / "tracked.txt").write_text("changed after the checks", encoding="utf-8")
    (root / "new_untracked.txt").write_text("also new", encoding="utf-8")
    result = ship_report.verify(root, path, require_approval=False, state_dir=state)
    assert result.returncode == 0


def test_verify_names_a_stale_commit(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    (root / "tracked.txt").write_text("changed", encoding="utf-8")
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
            "second",
        ],
        cwd=root,
        check=True,
    )
    result = ship_report.verify(root, path, require_approval=False, state_dir=state)
    assert result.returncode == 1


def test_verify_accepts_a_named_commit(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    result = ship_report.verify(
        root, path, require_approval=False, state_dir=state, commit=head
    )
    assert result.returncode == 0


def test_verify_fails_on_a_tampered_report(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["commit"] = "0" * 40
    path.write_text(json.dumps(data), encoding="utf-8")
    result = ship_report.verify(root, path, require_approval=False, state_dir=state)
    assert result.returncode == 1


def test_verify_exit_3_when_the_only_approval_is_unsigned(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    approved = ship_report.approve(
        root, path, reason="ok", state_dir=state, interactive=True
    )
    assert approved.returncode == 0
    data = json.loads(ship_report.approval_path(path).read_text(encoding="utf-8"))
    assert data["signature"] == "unsigned"  # no operator key in the test environment
    result = ship_report.verify(root, path, require_approval=True, state_dir=state)
    assert result.returncode == 3


# ------------------------------------------------------- the command line


def _cli(tmp_path: Path, root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    state = tmp_path / "cli-state"
    state.mkdir(exist_ok=True)
    for key in (
        "LOCALAPPDATA",
        "APPDATA",
        "HOME",
        "USERPROFILE",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
    ):
        env[key] = str(state)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", "ship", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def test_the_ship_verbs_work_end_to_end(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    check = _cli(tmp_path, root, "check", "--trust-project")
    assert check.returncode == 0, check.stdout + check.stderr
    report = _cli(tmp_path, root, "report", "--trust-project")
    assert report.returncode == 0, report.stdout + report.stderr
    verify = _cli(tmp_path, root, "verify")
    assert verify.returncode == 0, verify.stdout + verify.stderr
    need = _cli(tmp_path, root, "verify", "--require-approval")
    assert need.returncode == 3
    approve = _cli(tmp_path, root, "approve", "--reason", "reviewed")
    assert approve.returncode == 2  # headless: approving needs a person at a terminal


def test_ship_verify_json_is_one_document(tmp_path: Path) -> None:
    import json as json_module

    root = _repo(tmp_path)
    report = _cli(tmp_path, root, "report", "--trust-project")
    assert report.returncode == 0
    verify = _cli(tmp_path, root, "verify", "--json")
    assert verify.returncode == 0
    document = json_module.loads(verify.stdout)
    assert document["schema"] == "ract.ship.verify/1"


def test_verify_fails_a_report_whose_blocking_gate_did_not_pass(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    (root / "pyproject.toml").write_text(
        "[project]\nname = 't'\ndependencies = ['httpx']\n", encoding="utf-8"
    )
    (root / MANIFEST_NAME).write_text(
        "gates:\n"
        "  - id: lockfile\n    phase: dependencies\n    kind: builtin\n    blocking: true\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    failing = ship_report.report(root, state_dir=state, trust_project=True)
    assert failing.returncode == 1
    result = ship_report.verify(
        root, failing.report_path, require_approval=False, state_dir=state
    )
    assert result.returncode == 1


def test_verify_exit_2_on_an_unreadable_report(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = state / "not-a-report.json"
    path.write_text("{ not json", encoding="utf-8")
    result = ship_report.verify(root, path, require_approval=False, state_dir=state)
    assert result.returncode == 2


def test_verify_refuses_a_report_with_a_hostile_number_without_a_traceback(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["time"] = float("nan")
    path.write_text(json.dumps(data), encoding="utf-8")
    result = ship_report.verify(root, path, require_approval=False, state_dir=state)
    assert result.returncode == 1


def test_approve_refuses_a_report_whose_digest_does_not_hold(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["gates"][0]["word"] = "fail"
    path.write_text(json.dumps(data), encoding="utf-8")
    result = ship_report.approve(
        root, path, reason="no", state_dir=state, interactive=True
    )
    assert result.returncode == 2
    assert "digest" in result.message


def test_the_report_names_each_gate_network_fact(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    data = json.loads(path.read_text(encoding="utf-8"))
    gate = data["gates"][0]
    assert "network" in gate
    assert "none" in gate["network"]


def test_the_approval_is_written_to_the_state_folder(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    state = _state(tmp_path)
    path = _run_report(root, state)
    result = ship_report.approve(
        root, path, reason="ok", state_dir=state, interactive=True
    )
    assert result.returncode == 0
    folder = ship_report.approvals_folder(state, root)
    assert any(p.suffix == ".json" for p in folder.iterdir())
