"""ract sketch and ract promote (v0.7 WP10).

A sketch is a run whose change is held, not applied: the operator's files
stay as they are and the change is listed with the label ``unverified``.
``ract promote <id>`` runs the ship gates on the held change, counts only
the findings in the changed files, and applies it through the normal
review. ``--accept-unverified --reason`` applies a change whose gates did
not pass; it works at a terminal only, is recorded, and is refused without
a terminal and under ``--yolo``.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from ract import sketch
from ract.ship_check import GateResult
from ract.ship_finding import Finding
from ract.ship_manifest import Gate
from tests.ux import run_baseline as rb

_ID = ["-c", "user.name=demo", "-c", "user.email=demo@example.invalid"]


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every user folder points into the test's own temporary folder."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    for name in ("APPDATA", "LOCALAPPDATA", "XDG_STATE_HOME", "XDG_CONFIG_HOME"):
        folder = tmp_path / name.lower()
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg_data_home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache_home"))


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *_ID, *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8", newline="\n")
    (root / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _held(root: Path, changes: dict[str, str], text: str = "a sketch") -> str:
    """Make a change on a side commit, hold it as a sketch would, return its id."""
    before = _git(root, "rev-parse", "HEAD")
    branch = _git(root, "branch", "--show-current")
    _git(root, "checkout", "-q", "-b", "side")
    for name, body in changes.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8", newline="\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "change")
    after = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-q", branch)
    _git(root, "branch", "-q", "-D", "side")
    return sketch.hold(root, before=before, after=after, description=text)


def _manifest(root: Path, gates: list[dict[str, Any]]) -> None:
    lines = ["gates:"]
    for gate in gates:
        lines.append(f"  - id: {gate['id']}")
        lines.append(f"    phase: {gate['phase']}")
        lines.append(f"    kind: {gate['kind']}")
        lines.append(f"    blocking: {str(gate['blocking']).lower()}")
        if "command" in gate:
            lines.append(f"    command: {json.dumps(gate['command'])}")
    (root / "ract.ship.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    from ract import trust

    trust.trust(root)


def _promote(
    root: Path,
    *args: str,
    interactive: bool = False,
    reviewer: Any = None,
) -> tuple[int, str]:
    out = io.StringIO()
    code = sketch.promote_command(
        list(args), root=root, out=out, interactive=interactive, reviewer=reviewer
    )
    return code, out.getvalue()


def _keep_all(path: str, before: bytes | None, after: bytes | None) -> Any:
    from ract.review_hunks import ProposedDecision

    return ProposedDecision(path=path, content=after)


_HIDDEN = {"id": "hidden-text", "phase": "static", "kind": "builtin", "blocking": True}
_SECRETS = {"id": "secrets", "phase": "secrets", "kind": "builtin", "blocking": True}
_KEY_TEXT = (
    "KEY = '''-----BEGIN PRIVATE KEY-----\n"
    "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7w2iLQv5oTn0T\n"
    "-----END PRIVATE KEY-----'''\n"
)


# ------------------------------------------------------------ the held record


def test_a_held_change_is_listed_as_unverified_and_fails_the_gate(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    entry = sketch.find_held(root, held_id)
    assert entry is not None
    assert entry["label"] == "unverified"
    assert entry["files"] == ["src/app.py"]
    # The live file is untouched and the commit is kept by a ref.
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"
    assert _git(root, "rev-parse", f"refs/ract/held/{held_id}") == entry["after"]
    from ract.ship_gates import unverified

    outcome = unverified(root)
    assert outcome.word == "fail"
    assert held_id in outcome.note


def test_an_unreadable_held_list_is_reported_never_skipped(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    path = sketch.held_state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe[{torn")

    code, text = _promote(root, "s-0000abcd", "--yolo")

    assert code == 2
    assert "could not be read" in text


# ------------------------------------------------------------------ promote


def test_promote_runs_the_gates_then_applies_the_change(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    _manifest(root, [_HIDDEN, _SECRETS])

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 2\n"
    assert "hidden-text" in text and "secrets" in text
    assert sketch.find_held(root, held_id) is None
    records = sketch.promotions(root)
    assert records[-1]["id"] == held_id
    assert records[-1]["accepted_unverified"] is False
    # The branch and the index are not moved by an apply.
    assert _git(root, "diff", "--cached", "--name-only") == ""


@pytest.mark.parametrize("columns", [40, 60, 80])
def test_the_promote_screen_fits_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, columns: int
) -> None:
    monkeypatch.setenv("COLUMNS", str(columns))
    root = _repo(tmp_path, {"src/app.py": "A = 1\n", "src/keys.py": _KEY_TEXT})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    _manifest(root, [_HIDDEN, _SECRETS])

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text
    assert max(len(line) for line in text.splitlines()) <= columns


def test_promote_reviews_each_hunk_at_a_terminal(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    _manifest(root, [_HIDDEN])
    seen: list[str] = []

    def reject(path: str, before: bytes | None, after: bytes | None) -> Any:
        from ract.review_hunks import ProposedDecision

        seen.append(path)
        return ProposedDecision(
            path=path, content=before, hunks=1, rejected=1, answers={1: "rejected"}
        )

    code, text = _promote(root, held_id, interactive=True, reviewer=reject)

    assert seen == ["src/app.py"]
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"
    assert code == 0, text


def test_the_unverified_gate_is_left_out_and_named(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    gate = {"id": "unverified", "phase": "provenance", "kind": "builtin"}
    _manifest(root, [_HIDDEN, {**gate, "blocking": True}])

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text
    assert "unverified: left out here" in " ".join(text.split())


def test_a_failing_gate_in_a_changed_file_stops_the_promotion(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/keys.py": _KEY_TEXT})
    _manifest(root, [_SECRETS])

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1
    assert not (root / "src/keys.py").exists()
    assert sketch.find_held(root, held_id) is not None
    assert "not promoted" in text


def test_a_finding_outside_the_changed_files_is_not_counted(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n", "src/keys.py": _KEY_TEXT})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    _manifest(root, [_SECRETS])

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text
    assert "outside the changed files" in " ".join(text.split())


def test_scoping_keeps_a_failure_that_names_no_file() -> None:
    gate = Gate(id="tests", phase="test", kind="command", blocking=True)
    failed = GateResult(gate=gate, word="fail", duration_ms=1, note="exited 1")
    not_run = GateResult(gate=gate, word="not_run", duration_ms=1)

    scoped = sketch.scope_results([failed, not_run], {"src/app.py"})

    assert [r.word for r in scoped] == ["fail", "not_run"]


def test_scoping_drops_findings_in_other_files() -> None:
    gate = Gate(id="secrets", phase="secrets", kind="builtin", blocking=True)

    def finding(path: str) -> Finding:
        return Finding(
            id=f"secrets:{path}:1",
            source="builtin:secrets",
            severity="high",
            category="secret",
            file=path,
            line=1,
            evidence_ref=f"path:{path}:1",
            remediation="remove it",
            confidence="high",
            tool="ract",
            tool_version="builtin",
            config_hash="",
            offline=True,
            network_used=False,
        )

    mixed = GateResult(
        gate=gate,
        word="fail",
        duration_ms=1,
        findings=(finding("src/app.py"), finding("src/old.py")),
    )
    outside = GateResult(
        gate=gate, word="fail", duration_ms=1, findings=(finding("src/old.py"),)
    )

    kept, cleared = sketch.scope_results([mixed, outside], {"src/app.py"})

    assert kept.word == "fail"
    assert [f.file for f in kept.findings] == ["src/app.py"]
    assert cleared.word == "pass"
    assert "outside the changed files" in cleared.note


def test_without_a_manifest_nothing_verifies_the_change(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1
    assert "ract.ship.yaml" in text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"


def test_a_command_gate_needs_allow_commands(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    gate = {
        "id": "tests",
        "phase": "test",
        "kind": "command",
        "blocking": True,
        "command": [sys.executable, "-c", "pass"],
    }
    _manifest(root, [gate])

    code, _ = _promote(root, held_id, "--yolo")
    assert code == 1

    code, text = _promote(root, held_id, "--yolo", "--allow-commands")
    assert code == 0, text


def test_a_change_to_the_project_config_runs_no_command_gate(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"ract.yaml": "project:\n  name: other\n"})
    gate = {
        "id": "tests",
        "phase": "test",
        "kind": "command",
        "blocking": True,
        "command": [sys.executable, "-c", "pass"],
    }
    _manifest(root, [gate])

    code, text = _promote(root, held_id, "--yolo", "--allow-commands")

    assert code == 1
    assert "ract.yaml" in text


def test_promote_without_a_terminal_or_yolo_is_refused(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    _manifest(root, [_HIDDEN])

    code, text = _promote(root, held_id)

    assert code == 3
    assert "terminal" in text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"


def test_promote_of_an_unknown_id_says_so(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})

    code, text = _promote(root, "s-0000abcd", "--yolo")

    assert code == 2
    assert "no held sketch" in text


def test_a_live_file_changed_since_the_sketch_is_left_alone(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    _manifest(root, [_HIDDEN])
    (root / "src/app.py").write_text("A = 9\n", encoding="utf-8")

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 9\n"
    assert ".ract/pending" in text


# ----------------------------------------------------- --accept-unverified


def test_accept_unverified_is_refused_without_a_terminal(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(
        root, held_id, "--accept-unverified", "--reason", "a spike", interactive=False
    )

    assert code == 3
    assert "terminal" in text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"
    assert sketch.promotions(root) == []


def test_accept_unverified_is_refused_under_yolo(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(
        root,
        held_id,
        "--yolo",
        "--accept-unverified",
        "--reason",
        "a spike",
        interactive=True,
    )

    assert code == 3
    assert "--yolo" in text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"


def test_accept_unverified_needs_a_reason(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(root, held_id, "--accept-unverified", interactive=True)

    assert code == 2
    assert "--reason" in text


def test_accept_unverified_at_a_terminal_applies_and_is_recorded(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(
        root,
        held_id,
        "--accept-unverified",
        "--reason",
        "a spike to show",
        interactive=True,
        reviewer=_keep_all,
    )

    assert code == 0, text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 2\n"
    record = sketch.promotions(root)[-1]
    assert record["accepted_unverified"] is True
    assert record["reason"] == "a spike to show"
    assert "unverified" in text


# ------------------------------------------------------------- ract sketch


def _ws(tmp_path: Path, server: Any, extra: str = "") -> Path:
    ws = rb._workspace(tmp_path, "ws", git=True, files=rb.CALC_FILES)
    rb._configure(ws, server.base_url, "fake-coder")
    if extra:
        with (ws / "ract.yaml").open("a", encoding="utf-8") as handle:
            handle.write(extra)
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", "config")
    return ws


def _cli(ws: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=ws,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
        env=env,
        stdin=subprocess.DEVNULL,
    )


def test_sketch_holds_the_change_and_leaves_the_files_alone(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _ws(tmp_path, server)
    before = (ws / "src" / "calc.py").read_text(encoding="utf-8")

    result = _cli(ws, "sketch", "--yolo", "make add() add")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (ws / "src" / "calc.py").read_text(encoding="utf-8") == before
    assert _git(ws, "status", "--porcelain", "--untracked-files=no") == ""
    held = sketch.held_changes(ws)
    assert len(held) == 1
    assert held[0]["label"] == "unverified"
    assert held[0]["files"] == ["src/calc.py"]
    text = " ".join(result.stdout.split())
    assert "unverified" in text
    assert f"ract promote {held[0]['id']}" in text
    # The playbook's purpose went to the model with the description.
    assert any(
        "playbook sketch" in json.dumps(r.body).lower() for r in server.chat_requests
    )


def test_sketch_without_a_terminal_or_yolo_is_refused(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _ws(tmp_path, server)

    result = _cli(ws, "sketch", "make add() add")

    assert result.returncode == 3, result.stdout + result.stderr
    assert sketch.held_changes(ws) == []


def test_sketch_never_writes_in_place(tmp_path: Path, fake_model_server: Any) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _ws(tmp_path, server, extra="substrate_loop: false\n")
    before = (ws / "src" / "calc.py").read_text(encoding="utf-8")

    result = _cli(ws, "sketch", "--yolo", "make add() add")

    assert result.returncode != 0
    assert (ws / "src" / "calc.py").read_text(encoding="utf-8") == before
    assert sketch.held_changes(ws) == []


def test_the_two_verbs_are_registered() -> None:
    from ract.cli import CLI_VERBS

    assert "sketch" in CLI_VERBS
    assert "promote" in CLI_VERBS
