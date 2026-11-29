"""Construction-site tests for what docs/TRACE.md, docs/SHIP.md and the walk-through say does not happen.

Two real runs are made against the scripted fake server, in a temporary project
with a temporary user state folder (the second run keeps its prompts). Each
test then runs a verb the documents describe and fails if that verb starts to
do something the documents say it does not: change a file of a run, open a
socket, keep a body nobody asked for, or record an approval with no reason.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.docs.walkthrough_captures import TWO_RUNS, Session  # noqa: E402

STATE_KEYS = {
    "LOCALAPPDATA": "state",
    "XDG_STATE_HOME": "state",
    "APPDATA": "config",
    "XDG_CONFIG_HOME": "config",
    "HOME": "home",
    "USERPROFILE": "home",
}


class Runs:
    def __init__(self, session: Session, a: str, b: str, server) -> None:  # noqa: ANN001
        self.session = session
        self.a = a
        self.b = b
        self.server = server

    @property
    def state(self) -> Path:
        return self.session.state


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Runs]:
    from tests.fixtures.fake_model_server import FakeModelServer

    tmp = tmp_path_factory.mktemp("trace-docs").resolve()
    with FakeModelServer(TWO_RUNS) as server:
        session = Session(tmp, server.base_url)
        assert session.ract("run", "fix add", "--yolo") == 0, "\n".join(session.lines)
        session.git("add", "-A")
        session.git("commit", "-q", "-m", "first run")
        assert session.ract("run", "fix add", "--yolo", "--keep-prompts") == 0, (
            "\n".join(session.lines)
        )
        a, b = session.runs()[:2]
        yield Runs(session, a, b, server)


@pytest.fixture()
def in_state(runs: Runs, monkeypatch: pytest.MonkeyPatch) -> Runs:
    """This process reads the runs' state folder, from the runs' project folder."""
    for key, sub in STATE_KEYS.items():
        monkeypatch.setenv(key, str(runs.session.tmp / sub))
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.chdir(runs.session.ws)
    return runs


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def _main(*args: str) -> int:
    from ract.cli import main

    try:
        return main(list(args)) or 0
    except SystemExit as exc:
        return int(exc.code or 0)


def _step_hex(r: Runs) -> str:
    """A step id the second run's trace really holds (the inspect screen shows none)."""
    from ract.trace.writer import EventReader

    [trace] = list((r.state / "runs").glob(f"*/{r.b}/events.jsonl"))
    for event in EventReader.read_all_events(trace):
        if event.kind == "step.started" and event.step_id:
            return bytes(event.step_id).hex()
    raise AssertionError("the run has no step.started event")


def _read_verbs(r: Runs) -> list[tuple[str, ...]]:
    return [
        ("trace", "inspect", r.b),
        ("trace", "inspect", r.b, "--model-view", "1"),
        ("trace", "inspect", r.a, "--model-view", "1", "--json"),
        ("eval", "compare", r.a, r.b),
        ("eval", "compare", r.a, r.b, "--json"),
        ("trace", "replay", r.b),
        ("trace", "diff", r.a, r.b),
        (
            "trace",
            "fork",
            r.b,
            "--at",
            f"step:{_step_hex(r)}",
            "--with",
            "another task",
        ),
        ("doctor",),
        ("doctor", "--json"),
    ]


def test_a_run_writes_its_trace_in_the_state_folder_and_none_in_the_project(
    runs: Runs,
) -> None:
    folders = [p for p in (runs.state / "runs").glob("*/*") if p.is_dir()]
    assert {p.name for p in folders} == {runs.a, runs.b}
    for folder in folders:
        assert (folder / "events.jsonl").is_file()
    assert not list(runs.session.ws.rglob("events.jsonl"))
    assert not list(runs.session.ws.rglob("*.verify.json"))


def test_a_run_without_keep_prompts_keeps_no_body(runs: Runs) -> None:
    kept = {p.name for p in (runs.state / "prompts").iterdir()}
    assert kept == {runs.b}
    assert len(list((runs.state / "prompts" / runs.b).glob("*.json"))) == 2


def test_the_item_key_is_kept_in_the_state_folder_beside_the_runs(runs: Runs) -> None:
    [repo] = [p.name for p in (runs.state / "runs").iterdir() if p.is_dir()]
    assert (runs.state / "keys" / repo / "trace" / "items.key").is_file()
    assert not list(runs.session.ws.rglob("items.key"))


def test_inspect_compare_and_doctor_change_no_file_in_the_state_folder(
    in_state: Runs,
) -> None:
    # The whole temporary tree: the state, the user configuration, the home
    # folder and the project with its .git folder (refs, index, objects).
    whole = in_state.session.tmp
    before = _snapshot(whole)
    assert any(name.startswith("project/.git/refs/") for name in before)
    for args in _read_verbs(in_state):
        assert _main(*args) in (0, 1), args
    after = _snapshot(whole)
    assert sorted(set(after) ^ set(before)) == []
    assert [name for name in before if after[name] != before[name]] == []


def test_verify_adds_only_the_verify_checkpoint_beside_the_trace(
    in_state: Runs,
) -> None:
    whole = in_state.session.tmp
    before = _snapshot(whole)
    assert _main("verify", "--run", in_state.a) == 0
    assert _main("trace", "verify", in_state.b) == 0
    after = _snapshot(whole)
    added = set(after) - set(before)
    changed = {k for k in before if k in after and after[k] != before[k]}
    assert set(before) <= set(after)
    for name in added | changed:
        assert name.endswith(".verify.json"), name
        folder, _, leaf = name.rpartition("/")
        assert leaf == folder.rsplit("/", 1)[-1] + ".verify.json", name
    for name, data in before.items():
        if not name.endswith(".verify.json"):
            assert after[name] == data, name


def test_the_read_verbs_open_no_socket(
    in_state: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[object] = []

    def refuse(self, address):  # noqa: ANN001
        opened.append(address)
        raise OSError("a read verb opened a socket")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: refuse(None, a))
    sent = len(in_state.server.requests)
    for args in [
        *_read_verbs(in_state),
        ("verify", "--run", in_state.b),
        ("trace", "verify", in_state.b),
        ("trace", "verify", in_state.b, "--cold"),
    ]:
        _main(*args)
    assert opened == []
    assert len(in_state.server.requests) == sent


def test_a_single_run_writes_no_end_event_at_this_version(runs: Runs) -> None:
    from ract.trace.writer import EventReader

    for run in (runs.a, runs.b):
        [trace] = list((runs.state / "runs").glob(f"*/{run}/events.jsonl"))
        kinds = {str(e.kind) for e in EventReader.read_all_events(trace)}
        assert not kinds & {"run.completed", "run.aborted"}, kinds


def test_verify_run_with_no_trace_and_no_range_exits_2(
    in_state: Runs, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _main("verify", "--run", "f" * 32) == 2
    assert "trace: none recorded for this run" in capsys.readouterr().out


def test_trace_inspect_reads_the_current_folder_as_the_repository(
    in_state: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At this version inspect takes the current folder as the repository.

    The other trace verbs look up to the nearest ract.yaml; inspect does not,
    so from a subfolder of the project it finds no trace in the state folder.
    """
    assert _main("trace", "inspect", in_state.b) == 0
    monkeypatch.chdir(in_state.session.ws / "src")
    assert _main("trace", "inspect", in_state.b) == 2
    assert _main("trace", "replay", in_state.b) == 0


def test_the_kept_body_is_the_whole_request_with_the_projects_file(
    runs: Runs,
) -> None:
    import json

    texts = []
    for body in (runs.state / "prompts" / runs.b).glob("*.json"):
        record = json.loads(body.read_text(encoding="utf-8"))
        texts.append(record["body"])
    joined = "\n".join(texts)
    assert "fix add" in joined
    assert "return a - b" in joined
    # The plan request names the task as typed; step 1's request is the other
    # body, where that text is absent and the step's Task: line is present.
    [step] = [text for text in texts if "fix add" not in text]
    assert "Task: Fix add() in src/calc.py so it adds" in step


def test_a_sidecar_whose_key_is_not_on_this_machine_fails_the_provenance_gate(
    in_state: Runs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.ship_gates import provenance

    ws = in_state.session.ws
    assert (ws / "src" / ".calc.py.rootknot.json").is_file()
    assert provenance(ws).word == "pass"
    elsewhere = tmp_path / "another-machine"
    elsewhere.mkdir()
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(elsewhere))
    outcome = provenance(ws)
    assert outcome.word == "fail", outcome
    assert outcome.word != "warn"


def test_the_model_view_counts_only_numbered_steps(in_state: Runs) -> None:
    """The plan request belongs to no step: --model-view 1 shows step 1's request."""
    import io
    import json
    from contextlib import redirect_stdout

    buffer = io.StringIO()
    with redirect_stdout(buffer):
        assert _main("trace", "inspect", in_state.b, "--json") == 0
    rows = json.loads(buffer.getvalue())["requests"]
    assert len(rows) == 2
    assert [row["step"] for row in rows].count(1) == 1
    shown = io.StringIO()
    with redirect_stdout(shown):
        assert _main("trace", "inspect", in_state.b, "--model-view", "1") == 0
    assert "request 1 of 1" in shown.getvalue()
    assert _main("trace", "inspect", in_state.b, "--model-view", "0") == 2


def test_an_approval_with_no_reason_records_nothing(tmp_path: Path) -> None:
    from ract import ship_report

    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    (root / "ract.ship.yaml").write_text(
        "gates:\n  - id: hidden-text\n    phase: static\n    kind: builtin\n"
        "    blocking: true\n",
        encoding="utf-8",
        newline="\n",
    )
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "-A"], [*identity, "commit", "-qm", "first"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    state = tmp_path / "state"
    state.mkdir()
    report = ship_report.report(root, state_dir=state, trust_project=True)
    assert report.returncode == 0
    for reason in ("", "   "):
        outcome = ship_report.approve(
            root, report.report_path, reason=reason, state_dir=state, interactive=True
        )
        assert outcome.returncode == 2
        assert "reason" in outcome.message
    assert not list(state.rglob("*.approval.json"))
    assert not ship_report.approval_path(report.report_path).exists()


def test_a_snapshot_lives_in_the_state_folder_and_copies_no_git_ract_or_secret_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from ract import tree_snapshot

    state = tmp_path / "state"
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(state))
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    marks = {
        ".ract/state.json": b"ract-state-mark",
        ".env": b"env-secret-mark",
        "keys/deploy.pem": b"pem-secret-mark",
        ".ssh/id_ed25519": b"ssh-secret-mark",
    }
    for rel, data in marks.items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_bytes(data)
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True, capture_output=True)
    snap = tree_snapshot.take(ws)
    assert snap.taken
    store = tree_snapshot.store_dir(ws)
    assert state in store.parents and store.parent.name == "snapshots"
    assert not (ws / "snapshots").exists()
    [manifest] = list((store / "snaps").glob("*.json"))
    files = set(json.loads(manifest.read_text(encoding="utf-8"))["files"])
    assert files == {"src/a.py"}, files
    stored = b"".join(
        p.read_bytes() for p in (store / "objects").rglob("*") if p.is_file()
    )
    for data in marks.values():
        assert data not in stored
    assert not any(".git" in p.parts for p in store.rglob("*"))


def _ship_project(tmp_path: Path, manifest: str, config: str = "") -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text("project:\n  name: t\n" + config, encoding="utf-8")
    (root / "ract.ship.yaml").write_text(manifest, encoding="utf-8", newline="\n")
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "-A"], [*identity, "commit", "-qm", "first"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    return root


_COVERAGE_MANIFEST = (
    "gates:\n  - id: coverage\n    phase: test\n    kind: builtin\n    blocking: true\n"
)
_COVERAGE_CONFIG = (
    "coverage_gate:\n  enabled: true\n"
    "  command: [\"python\", \"-c\", \"open('ran.txt', 'w').write('x')\"]\n"
)


def test_the_coverage_gate_runs_its_command_without_allow_commands_and_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At this version: --allow-commands and the network switch leave it running.

    Only sandbox.strict stops it (tests/test_v7_r08_sandbox_strict.py).
    """
    from ract.ship_check import run_check
    from ract.ship_gates import GATES
    from ract.ship_manifest import load_manifest

    root = _ship_project(tmp_path, _COVERAGE_MANIFEST, _COVERAGE_CONFIG)
    monkeypatch.setenv("RACT_NO_NETWORK", "1")
    manifest = load_manifest(root, frozenset(GATES))
    result = run_check(root, manifest, allow_commands=False)
    assert [r.word for r in result.results] == ["pass"]
    assert (root / "ran.txt").is_file()


def test_ship_report_json_with_out_writes_no_copy_at_this_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io

    from ract.ship_cli import ship_command

    root = _ship_project(
        tmp_path,
        "gates:\n  - id: hidden-text\n    phase: static\n    kind: builtin\n"
        "    blocking: true\n",
    )
    monkeypatch.chdir(root)
    copy = tmp_path / "copy.json"
    code = ship_command(
        ["report", "--trust-project", "--json", "--out", str(copy)], out=io.StringIO()
    )
    assert code == 0
    assert not copy.exists()
    code = ship_command(
        ["report", "--trust-project", "--out", str(copy)], out=io.StringIO()
    )
    assert code == 0 and copy.is_file()


def test_the_ship_capture_never_holds_the_planted_value() -> None:
    capture = ROOT / "docs" / "ux" / "v07" / "captures" / "ship_walkthrough.txt"
    text = capture.read_text(encoding="utf-8")
    assert "src/settings.py:1" in text
    assert "sk-" not in text
    assert os.sep + "Users" + os.sep not in text
