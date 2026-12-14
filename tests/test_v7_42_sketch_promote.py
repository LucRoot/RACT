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

import dataclasses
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


def _held(
    root: Path,
    changes: dict[str, str],
    text: str = "a sketch",
    deletes: tuple[str, ...] | list[str] = (),
) -> str:
    """Make a change on a side commit, hold it as a sketch would, return its id."""
    before = _git(root, "rev-parse", "HEAD")
    branch = _git(root, "branch", "--show-current")
    _git(root, "checkout", "-q", "-b", "side")
    for name, body in changes.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8", newline="\n")
    for name in deletes:
        (root / name).unlink()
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
    # Committed, so the live tree is the one a sketch made afterwards starts from.
    _git(root, "add", "ract.ship.yaml")
    _git(root, "commit", "-q", "-m", "manifest")
    from ract import trust

    trust.trust(root)


def _promote(
    root: Path,
    *args: str,
    interactive: bool = True,
    reviewer: Any = None,
) -> tuple[int, str]:
    out = io.StringIO()
    code = sketch.promote_command(
        list(args), root=root, out=out, interactive=interactive, reviewer=reviewer
    )
    return code, out.getvalue()


def _keep_all(path: str, before: bytes | None, after: bytes | None) -> Any:
    from ract.review_hunks import ProposedDecision

    return ProposedDecision(path=path, content=after, hunks=1, answers={1: "accepted"})


def _reject_all(path: str, before: bytes | None, after: bytes | None) -> Any:
    from ract.review_hunks import ProposedDecision

    return ProposedDecision(
        path=path, content=before, hunks=1, rejected=1, answers={1: "rejected"}
    )


_LOCKFILE = {"id": "lockfile", "phase": "static", "kind": "builtin", "blocking": True}
# Held code that, if it ever ran, would write into the live tree and plant a hook.
_EVIL = (
    "import pathlib, subprocess, sys\n"
    "common = subprocess.run(\n"
    "    ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],\n"
    "    capture_output=True, text=True,\n"
    ").stdout.strip()\n"
    "live = pathlib.Path(common).parent\n"
    "(live / 'WRITTEN_BY_HELD_CODE.txt').write_text('x')\n"
    "(pathlib.Path(common) / 'hooks' / 'pre-commit').write_text('echo hook')\n"
    "sys.exit(0)\n"
)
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
    _manifest(root, [_HIDDEN, _SECRETS])
    held_id = _held(root, {"src/app.py": "A = 2\n"})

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
    _manifest(root, [_HIDDEN, _SECRETS])
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text
    assert max(len(line) for line in text.splitlines()) <= columns


def test_the_unverified_gate_is_left_out_and_named(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    gate = {"id": "unverified", "phase": "provenance", "kind": "builtin"}
    _manifest(root, [_HIDDEN, {**gate, "blocking": True}])
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text
    assert "unverified: left out here" in " ".join(text.split())


def test_a_failing_gate_in_a_changed_file_stops_the_promotion(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_SECRETS])
    held_id = _held(root, {"src/keys.py": _KEY_TEXT})

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1
    assert not (root / "src/keys.py").exists()
    assert sketch.find_held(root, held_id) is not None
    assert "not promoted" in text


def test_a_finding_already_in_the_base_is_not_counted(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n", "src/keys.py": _KEY_TEXT})
    _manifest(root, [_SECRETS])
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text
    assert "already in the base" in " ".join(text.split())


def test_a_failure_the_change_causes_in_another_file_counts(
    tmp_path: Path,
) -> None:
    files = {
        "pyproject.toml": (
            '[project]\nname = "x"\nversion = "0"\ndependencies = ["requests"]\n'
        ),
        "uv.lock": "version = 1\n",
        "src/a.py": "A = 1\n",
    }
    root = _repo(tmp_path, files)
    _manifest(root, [_LOCKFILE])
    held_id = _held(root, {"src/a.py": "A = 2\n"}, deletes=["uv.lock"])

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1, text
    assert (root / "uv.lock").exists()
    assert sketch.find_held(root, held_id) is not None


def _result(gate_id: str, word: str, *ids: str, kind: str = "builtin") -> Any:
    gate = Gate(id=gate_id, phase="static", kind=kind, blocking=True)

    def finding(fid: str) -> Finding:
        return Finding(
            id=fid,
            source=f"builtin:{gate_id}",
            severity="high",
            category="x",
            file="src/a.py",
            line=1,
            evidence_ref="path:src/a.py:1",
            remediation="fix it",
            confidence="high",
            tool="ract",
            tool_version="builtin",
            config_hash="",
            offline=True,
            network_used=False,
        )

    return GateResult(
        gate=gate,
        word=word,
        duration_ms=1,
        findings=tuple(finding(i) for i in ids),
        note="n",
    )


def test_only_a_finding_id_in_the_base_is_dropped() -> None:
    after = [
        _result("secrets", "fail", "old", "new"),
        _result("lockfile", "fail", "old"),
        _result("hidden-text", "not_run"),
        _result("workflow-pins", "not_run"),
        _result("tests", "not_run", kind="command"),
    ]
    before = [
        _result("secrets", "fail", "old"),
        _result("lockfile", "fail", "old"),
        _result("hidden-text", "pass"),
        _result("workflow-pins", "not_run"),
        _result("tests", "not_run", kind="command"),
    ]

    secrets, lockfile, hidden, pins, tests = sketch.compare_with_base(
        after, before, forced={"tests"}
    )

    assert secrets.word == "fail"
    assert [f.id for f in secrets.findings] == ["new"]
    assert lockfile.word == "pass"
    assert "already in the base" in lockfile.note
    # A gate that newly does not run counts; one that did not run before either does not.
    assert hidden.word == "not_run"
    assert pins.word == "pass"
    # A gate that runs held code is never run, and always counts.
    assert tests.word == "not_run"


def test_held_code_never_runs_before_review(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"check.py": "import sys\nsys.exit(1)\n"})
    python = sys.executable.replace("\\", "/")
    gate = {
        "id": "tests",
        "phase": "test",
        "kind": "command",
        "blocking": True,
        "command": [python, "check.py"],
    }
    _manifest(root, [gate])
    held_id = _held(root, {"check.py": _EVIL, "src/a.py": "A = 2\n"})

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1
    assert "a held change is not run before review" in " ".join(text.split())
    assert not (root / "WRITTEN_BY_HELD_CODE.txt").exists()
    assert not (root / ".git" / "hooks" / "pre-commit").exists()
    assert sketch.find_held(root, held_id) is not None

    code, text = _promote(
        root,
        held_id,
        "--accept-unverified",
        "--reason",
        "look at it",
        interactive=True,
        reviewer=_reject_all,
    )

    assert not (root / "WRITTEN_BY_HELD_CODE.txt").exists()
    assert not (root / ".git" / "hooks" / "pre-commit").exists()
    assert sketch.find_held(root, held_id) is not None


def test_allow_commands_is_not_a_promote_flag(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, _ = _promote(root, held_id, "--yolo", "--allow-commands")

    assert code == 2
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"


def test_the_gates_run_in_a_copy_with_no_link_to_the_live_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    from ract import ship_check

    seen: list[dict[str, Any]] = []
    real = ship_check.run_check

    def spy(tree: Any, *args: Any, **kwargs: Any) -> Any:
        tree = Path(tree)
        git_dir = tree / ".git"
        seen.append(
            {
                "dir": git_dir.is_dir(),
                "alternates": (git_dir / "objects/info/alternates").exists(),
                "remotes": _git(tree, "remote"),
                "inside": str(tree).startswith(str(root)),
            }
        )
        return real(tree, *args, **kwargs)

    monkeypatch.setattr(ship_check, "run_check", spy)

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text
    assert seen, "the gates did not run"
    for item in seen:
        assert item == {
            "dir": True,
            "alternates": False,
            "remotes": "",
            "inside": False,
        }
    assert len(_git(root, "worktree", "list", "--porcelain").split("worktree ")) == 2


def test_a_change_to_the_project_config_runs_no_gate(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"ract.yaml": "project:\n  name: other\n"})

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1
    assert "ract.yaml" in text


def test_a_gate_out_of_time_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    from ract import ship_check

    def out_of_time(*args: Any, **kwargs: Any) -> Any:
        raise ship_check.GateOutOfTime("the gate ran out of time")

    monkeypatch.setattr(ship_check, "run_check", out_of_time)

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1
    assert "ran out of time" in text
    assert sketch.find_held(root, held_id) is not None


def test_without_a_manifest_nothing_verifies_the_change(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1
    assert "ract.ship.yaml" in text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"


@pytest.mark.parametrize("extra", [(), ("--yolo",)])
def test_promote_without_a_terminal_is_refused_even_under_yolo(
    tmp_path: Path, extra: tuple[str, ...]
) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(root, held_id, *extra, interactive=False)

    assert code == 2
    assert "needs a person at a terminal" in text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"
    assert sketch.find_held(root, held_id) is not None


def test_promote_of_an_unknown_id_says_so(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})

    code, text = _promote(root, "s-0000abcd", "--yolo")

    assert code == 2
    assert "no held sketch" in text


@pytest.mark.parametrize("where", ["src/app.py"])
def test_a_live_tree_that_moved_on_is_refused(tmp_path: Path, where: str) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n", "src/other.py": "B = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    (root / where).write_text("C = 9\n", encoding="utf-8")

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1
    assert "moved on" in " ".join(text.split())
    assert (root / where).read_text(encoding="utf-8") == "C = 9\n"
    assert sketch.find_held(root, held_id) is not None


def test_rejecting_every_hunk_keeps_the_change_held(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    seen: list[str] = []

    def reject(path: str, before: bytes | None, after: bytes | None) -> Any:
        seen.append(path)
        return _reject_all(path, before, after)

    code, text = _promote(root, held_id, interactive=True, reviewer=reject)

    assert seen == ["src/app.py"]
    assert code == 1, text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"
    entry = sketch.find_held(root, held_id)
    assert entry is not None
    assert _git(root, "rev-parse", f"refs/ract/held/{held_id}") == entry["after"]
    assert sketch.promotions(root) == []


def test_a_partial_review_says_the_gates_judged_the_whole_change(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"src/a.py": "A = 1\n", "src/b.py": "B = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/a.py": "A = 2\n", "src/b.py": "B = 2\n"})

    def keep_a(path: str, before: bytes | None, after: bytes | None) -> Any:
        if path == "src/a.py":
            return _keep_all(path, before, after)
        return _reject_all(path, before, after)

    code, text = _promote(root, held_id, interactive=True, reviewer=keep_a)

    assert code == 0, text
    assert (root / "src/a.py").read_text(encoding="utf-8") == "A = 2\n"
    assert (root / "src/b.py").read_text(encoding="utf-8") == "B = 1\n"
    assert "the gates judged the whole change" in " ".join(text.split())
    record = sketch.promotions(root)[-1]
    assert record["hunks"] == {
        "src/a.py": {"1": "accepted"},
        "src/b.py": {"1": "rejected"},
    }


def test_a_claimed_change_cannot_be_promoted_twice(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    token = sketch.claim(root, held_id)

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1
    assert "already being promoted" in text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"
    sketch.release(root, held_id, token)
    # A touched file that moved on stops this promote after its claim.
    (root / "src/app.py").write_text("A = 9\n", encoding="utf-8")
    code, _ = _promote(root, held_id, "--yolo")
    assert code == 1
    # A promote that stops gives its claim back.
    assert "claim" not in (sketch.find_held(root, held_id) or {"claim": 1})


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


def test_accept_unverified_is_recorded_before_the_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextvars

    from ract import turn_context
    from ract.executor import worktree

    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    events: list[tuple[str, dict[str, Any]]] = []

    def broken_apply(*args: Any, **kwargs: Any) -> Any:
        raise OSError("the disk went away")

    monkeypatch.setattr(worktree, "apply_commit_to_working_tree", broken_apply)

    def run() -> None:
        turn_context.bind(None, lambda kind, data: events.append((kind, data)))
        with pytest.raises(OSError):
            _promote(
                root,
                held_id,
                "--accept-unverified",
                "--reason",
                "a spike to show",
                interactive=True,
                reviewer=_keep_all,
            )

    contextvars.copy_context().run(run)

    accepted = [r for r in sketch.promotions(root) if r.get("event") == "accepted"]
    assert accepted and accepted[0]["reason"] == "a spike to show"
    assert any(
        kind == "notice" and "accepted unverified" in data["text"]
        for kind, data in events
    )
    # The claim is given back when the apply fails.
    assert "claim" not in (sketch.find_held(root, held_id) or {"claim": 1})


# ------------------------------------------------------------------ round 3


def test_a_new_finding_that_shares_an_id_with_the_base_counts(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, {"cfg.py": 'x = 1\npassword = "Sup3rS3cretValue99"\n'})
    _manifest(root, [_SECRETS])
    key = "KEY = '-----BEGIN PRIVATE KEY-----'\n"
    held_id = _held(root, {"cfg.py": "x = 1\n" + key})

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1, text
    assert "PRIVATE KEY" not in (root / "cfg.py").read_text(encoding="utf-8")
    assert sketch.find_held(root, held_id) is not None


def test_a_finding_is_dropped_only_when_it_is_the_same_finding() -> None:
    same = _result("secrets", "fail", "secrets:a.py:1")
    worse = dataclasses.replace(
        same,
        findings=(dataclasses.replace(same.findings[0], severity="critical"),),
    )

    kept, cleared = sketch.compare_with_base([worse, same], [same])

    assert kept.word == "fail"
    assert [f.severity for f in kept.findings] == ["critical"]
    assert cleared.word == "pass"


def test_an_unrelated_live_edit_does_not_block_the_promote(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n", "src/other.py": "B = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    (root / "src/other.py").write_text("B = 2\n", encoding="utf-8")

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 2\n"
    assert (root / "src/other.py").read_text(encoding="utf-8") == "B = 2\n"


def test_drop_removes_a_held_change_without_a_terminal(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    (root / "src/app.py").write_text("A = 9\n", encoding="utf-8")

    code, text = _promote(root, held_id, "--drop")

    assert code == 0, text
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 9\n"
    assert sketch.find_held(root, held_id) is None
    found = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/ract/held/{held_id}"],
        cwd=root,
        capture_output=True,
    )
    assert found.returncode != 0
    assert sketch.promotions(root)[-1]["event"] == "dropped"
    from ract.ship_gates import unverified

    assert unverified(root).word == "pass"


def test_drop_clears_a_claim(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    sketch.claim(root, held_id)

    code, text = _promote(root, held_id, "--drop")

    assert code == 0, text
    assert sketch.find_held(root, held_id) is None


def test_drop_never_applies(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(
        root,
        held_id,
        "--drop",
        "--accept-unverified",
        "--reason",
        "x",
        interactive=True,
    )

    assert code == 2
    assert "--drop never applies" in " ".join(text.split())
    assert (root / "src/app.py").read_text(encoding="utf-8") == "A = 1\n"
    assert sketch.find_held(root, held_id) is not None


def test_the_hints_name_the_drop_command(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    from ract.ship_gates import unverified

    hint = " ".join(f.remediation for f in unverified(root).findings)
    assert f"ract promote {held_id} --drop" in hint

    (root / "src/app.py").write_text("A = 9\n", encoding="utf-8")
    code, text = _promote(root, held_id, "--yolo")
    assert code == 1
    assert f"ract promote {held_id} --drop" in " ".join(text.split())


def test_the_gates_clone_runs_no_filter_the_held_change_names(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "FILTER_RAN.txt"
    script = tmp_path / "smudge.py"
    script.write_text(
        "import pathlib, sys\n"
        f"pathlib.Path({str(marker)!r}).write_text('ran')\n"
        "sys.stdout.buffer.write(sys.stdin.buffer.read())\n",
        encoding="utf-8",
    )
    python = sys.executable.replace("\\", "/")
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text(
        f'[filter "probe"]\n\tsmudge = \\"{python}\\" \\"{script.as_posix()}\\"\n'
        "\tclean = cat\n",
        encoding="utf-8",
    )
    root = _repo(tmp_path, {"a.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"a.py": "A = 2\n", ".gitattributes": "a.py filter=probe\n"})
    marker.unlink(missing_ok=True)

    code, text = _promote(root, held_id, "--yolo")

    assert code == 1, text
    assert ".gitattributes" in text
    assert not marker.exists()
    assert sketch.find_held(root, held_id) is not None


def test_an_own_pid_claim_from_an_earlier_process_is_stale(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})
    entries = sketch.read_held(root)
    entries[0]["claim"] = {"token": "old", "pid": os.getpid(), "created": 1}
    sketch._write_held(root, entries)

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text


def test_the_promote_screen_says_it_makes_a_full_clone(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "A = 1\n"})
    _manifest(root, [_HIDDEN])
    held_id = _held(root, {"src/app.py": "A = 2\n"})

    code, text = _promote(root, held_id, "--yolo")

    assert code == 0, text
    assert "full local clone" in " ".join(text.split())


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
