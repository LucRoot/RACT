"""V7-40b: the profile is in the plan hash the operator approves and the status line.

The standard profile's bytes do not change: a plan approved before profiles still
verifies, an approval remembered then still answers, and a checkpoint written for
the standard profile keeps the shape an older RACT reads. A run under another
profile hashes the plan under that profile, so the operator approves that text
under those settings, and the store and the checkpoints keep the approvals apart.
Nothing but the ``--profile`` flag sets a profile: not the model, not a
repository file, not the environment.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from ract import plan_approval_store, ract_runner, run_checkpoint
from ract.core import keys
from ract.manager import Plan
from ract.manager import Step as PlanStep
from ract.rooted import Rooted
from ract.ui.plan_approval_view import Step, plan_hash
from tests.fixtures.fake_model_server import Scenario
from tests.test_session_turn import _repo

ROOT = Path(__file__).resolve().parents[1]

# The plan of every approval-flow test: two steps, two files, so default mode asks.
PLAN = (
    '{"assumption": "a", "confidence": 0.9, "steps": ['
    '{"action": "Create a", "provider_hint": "local", "expected_artifact": "a.txt"},'
    '{"action": "Create b", "provider_hint": "local", "expected_artifact": "b.txt"}]}'
)
STEPS = [
    Step(n=1, action="Create a", target="a.txt"),
    Step(n=2, action="Create b", target="b.txt"),
]
STEPS_AGAIN = [
    Step(n=1, action="Create a", target="a.txt"),
    Step(n=2, action="Create b", target="b.txt"),
]

# The bytes the D12 formula produced before profiles existed (V7-40b pin), and
# what the same plan hashes under --profile minimal.
STANDARD_HASH = "11f0d57e021d5d5a5bc0cd8af42ce5b66a6ee3027d85e017df28603ec1d6e16d"
MINIMAL_HASH = "a38877ae35dc16cafd7d9e269f15c194ca0c58468232c4d11f116b2628fc64ba"


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep the approval store, the checkpoints and the undo records away."""
    state = tmp_path / "state"
    monkeypatch.setattr(keys, "_default_state_dir", lambda: state)
    return state


def _plan() -> Plan:
    return Plan(
        assumption="a",
        confidence=0.9,
        steps=[
            PlanStep(
                action="Create a", provider_hint="local", expected_artifact="a.txt"
            ),
            PlanStep(
                action="Create b", provider_hint="local", expected_artifact="b.txt"
            ),
        ],
    )


def _scenario(replies: list[str]) -> Scenario:
    """A scenario whose first reply is the plan and each later one a step's text."""
    return Scenario.from_dict(
        {
            "turns": [
                {"reply": {"kind": "text", "content": text}}
                for text in [PLAN, *replies]
            ]
        }
    )


def _ws(tmp_path: Path) -> Path:
    return tmp_path / "ws"


def _turn(
    tmp_path: Path,
    fake_model_server: Any,
    scenario: Any,
    monkeypatch: pytest.MonkeyPatch,
    answers: list[str],
    *,
    profile: str | None,
    session: str,
) -> list[Any]:
    """One approval flow through the console question and the session turn that runs it.

    This is the path a headless run and a session share (``run_turn`` calls
    ``run_ract`` with the request's profile), with the real console question, the
    real approval store and the real plan hash, not an automatic approval.
    """
    from ract.session_events import EventStream
    from ract.session_turn import TurnRequest, run_turn

    server = fake_model_server(scenario)
    # Not a git repository, so the run takes the direct path: the plan-approval
    # question it asks is the one the profile changes, not the worktree plumbing.
    ws = _repo(tmp_path, server.base_url, git=False)
    queue = list(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": queue.pop(0))
    events: list[Any] = []
    stream = EventStream(session=session)
    stream.subscribe(events.append)
    request = TurnRequest(
        config=ws / "ract.yaml",
        intent="make a and b",
        session_id=session,
        resume=False,
        auto=True,
        profile=profile,
    )
    code = run_turn(stream, request, turn=1, cancel=threading.Event())
    assert code == 0, [e.kind for e in events]
    return events


def _hashes(events: list[Any], kind: str) -> list[str]:
    return [e.data["plan_hash"] for e in events if e.kind == kind]


# ------------------------------------------------------------------ the hash


def test_the_standard_profile_hashes_as_before_and_the_pinned_hex_stays():
    assert plan_hash(STEPS) == STANDARD_HASH
    assert plan_hash(STEPS, profile="standard") == STANDARD_HASH
    assert run_checkpoint.plan_hash(_plan()) == STANDARD_HASH


def test_two_equal_plans_hash_equal_under_each_profile_and_differ_between_them():
    # The profile is in the hash when it is not the standard one, and it does not
    # leak into the standard bytes.
    assert plan_hash(STEPS_AGAIN) == STANDARD_HASH
    assert plan_hash(STEPS_AGAIN, profile="minimal") == MINIMAL_HASH
    assert plan_hash(STEPS, profile="minimal") == MINIMAL_HASH
    assert plan_hash(STEPS, profile="minimal") != plan_hash(STEPS)
    assert run_checkpoint.plan_hash(_plan(), profile="minimal") == MINIMAL_HASH


# ------------------------------------------------ the approval flow, live


def _skips(ws: Path, session: str, plan: Plan, profile: str | None) -> frozenset[int]:
    """A resumed run's skipped steps, as the run path reads them back."""
    return ract_runner._approvals_for_resume(
        ws / "ract.yaml", session, True, plan, profile
    )


def test_a_minimal_run_asks_at_the_console_and_remembers_the_plan_under_minimal(
    tmp_path: Path,
    fake_model_server: Any,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The console question (not the automatic-approve mode), with --profile minimal."""
    events = _turn(
        tmp_path,
        fake_model_server,
        _scenario(["bbb"]),
        monkeypatch,
        ["skip 1"],
        profile="minimal",
        session="s-prof",
    )
    # The question announced the plan's hash under the run's profile.
    assert _hashes(events, "plan.approval_requested") == [MINIMAL_HASH]
    answered = [e.data for e in events if e.kind == "plan.approval_answered"]
    assert answered and answered[0]["plan_hash"] == MINIMAL_HASH
    # The store is keyed by the plan under the profile that approved it.
    ws = _ws(tmp_path)
    assert plan_approval_store.load(ws, "s-prof") == {MINIMAL_HASH: [1]}
    # The skipped step did not run; the kept one did.
    assert not (ws / "a.txt").exists()
    assert (ws / "b.txt").read_text(encoding="utf-8").strip() == "bbb"


def test_an_approval_remembered_for_minimal_does_not_answer_for_the_standard_profile(
    tmp_path: Path,
    fake_model_server: Any,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _turn(
        tmp_path,
        fake_model_server,
        _scenario(["bbb"]),
        monkeypatch,
        ["skip 1"],
        profile="minimal",
        session="s-prof",
    )
    ws = _ws(tmp_path)
    # Resume under the profile the approval was given under: the skips come back.
    assert _skips(ws, "s-prof", _plan(), "minimal") == frozenset({1})
    # The same plan under the standard profile is another plan: nothing is skipped.
    for standard in (None, "standard"):
        assert _skips(ws, "s-prof", _plan(), standard) == frozenset()


# ------------------------------------------------------------- checkpoints


def _checkpoint(root: Path, profile: str | None) -> dict[str, Any]:
    checkpoint = run_checkpoint.RunCheckpoint(
        root, "run-1", "make a and b", profile=profile
    )
    checkpoint.plan_ready(_plan())
    return json.loads(checkpoint.path.read_text(encoding="utf-8"))


def test_a_checkpoint_of_a_minimal_run_names_the_profile(
    tmp_path: Path, state_dir: Path
):
    state = _checkpoint(tmp_path, "minimal")
    assert state["profile"] == "minimal"
    assert state["plan_hash"] == MINIMAL_HASH
    loaded = run_checkpoint.load(tmp_path, "run-1")
    assert loaded is not None and loaded["profile"] == "minimal"
    assert run_checkpoint.profile_of(loaded) == "minimal"


def test_a_checkpoint_of_a_standard_run_names_no_profile_so_old_code_reads_it(
    tmp_path: Path, state_dir: Path
):
    state = _checkpoint(tmp_path, None)
    assert "profile" not in state
    assert state["plan_hash"] == STANDARD_HASH
    # The exact top-level shape an older RACT accepts: same keys, no extras.
    assert set(state) == run_checkpoint._TOP_KEYS | {"origin"}
    loaded = run_checkpoint.load(tmp_path, "run-1")
    assert loaded is not None and "profile" not in loaded
    assert run_checkpoint.profile_of(loaded) == "standard"


def test_a_checkpoint_written_before_the_change_is_still_read_as_the_standard_profile(
    tmp_path: Path, state_dir: Path
):
    """The file of a run interrupted before V7-40b, written byte by byte as the
    old formula wrote it: the same keys, no ``profile``, the hash the old code
    produced. It is built here literally, never by the new ``RunCheckpoint``."""
    from ract import undo_backup

    steps = [
        {
            "n": 1,
            "action": "Create a",
            "target": "a.txt",
            "provider_hint": "local",
            "tool_call": None,
        },
        {
            "n": 2,
            "action": "Create b",
            "target": "b.txt",
            "provider_hint": "local",
            "tool_call": None,
        },
    ]
    state = {
        "schema": "ract.checkpoint/2",
        "root": undo_backup.repository_key(tmp_path),
        "run": "run-old",
        "intent": "make a and b",
        "plan": {
            "assumption": "a",
            "confidence": 0.9,
            "steps": steps,
        },
        "plan_hash": STANDARD_HASH,
        "finished": [],
        "in_progress": None,
        "origin": {
            "ract_version": "0.6.0",
            "source_digest": "0" * 64,
            "provider": "unknown",
            "model": "unknown",
            "config_digest": "unknown",
            "platform": sys.platform,
        },
    }
    path = run_checkpoint.checkpoint_path(tmp_path, "run-old")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(state), encoding="utf-8")
    loaded = run_checkpoint.load(tmp_path, "run-old")
    assert loaded is not None
    assert run_checkpoint.plan_hash(run_checkpoint.stored_plan(loaded)) == (
        STANDARD_HASH
    )
    assert run_checkpoint.profile_of(loaded) == "standard"


# Supporting test: Checkpoint with unknown profile is refused
def test_a_checkpoint_that_names_a_profile_ract_does_not_know_is_refused(
    tmp_path: Path, state_dir: Path
):
    state = _checkpoint(tmp_path, None)
    state["profile"] = "everything"
    run_checkpoint.RunCheckpoint(tmp_path, "run-1", "i", state=state)._write()
    with pytest.raises(run_checkpoint.CheckpointRefused):
        run_checkpoint.load(tmp_path, "run-1")


# Supporting test: Checkpoint profile must match resume profile
def test_a_checkpoint_of_a_minimal_run_is_not_resumed_under_a_different_profile(
    tmp_path: Path, state_dir: Path
):
    _checkpoint(tmp_path, "minimal")
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: demo\n", encoding="utf-8")
    # Resume with no flag: refused, before anything was reset or run.
    refused = ract_runner._resume_checkpoint(config, "run-1")
    assert isinstance(refused, Rooted)
    assert "resume with --profile minimal" in (refused.error or "")
    # Resume under the profile it recorded: the state and its plan come back.
    resumed = ract_runner._resume_checkpoint(config, "run-1", profile="minimal")
    assert resumed is not None and not isinstance(resumed, Rooted)
    state, plan = resumed  # type: ignore[misc]
    assert run_checkpoint.profile_of(state) == "minimal"
    assert plan.steps[0].expected_artifact == "a.txt"


# ------------------------------------------------------------ the status line


def _render(data: dict[str, Any]) -> str:
    from ract.session_events import EventStream
    from ract.session_render import PlainRenderer

    out: list[str] = []
    stream = EventStream(session="s")
    stream.subscribe(PlainRenderer(out.append))
    stream.emit("session.started", data)
    return "\n".join(out)


def test_the_status_line_shows_the_profile_only_when_it_is_not_the_standard_one():
    facts = {"model": "fake-coder", "provider": "local", "mode": "default"}
    assert "(profile: minimal)" in _render({**facts, "profile": "minimal"})
    for absent in (None, "standard"):
        line = _render({**facts, "profile": absent})
        assert "profile" not in line, line
    assert "profile" not in _render(dict(facts))


def _terminal_run(
    ws: Path, state: Path, *flags: str
) -> subprocess.CompletedProcess[str]:
    """One `ract run` at a terminal, as the operator types it, with output captured."""
    from tests.test_v7_40_minimal_profile import _child_env

    return subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "run",
            "fix add",
            "--yolo",
            *flags,
        ],
        cwd=ws,
        env=_child_env(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
    )


def test_a_terminal_run_says_its_profile_next_to_the_mode_lines(
    tmp_path: Path, fake_model_server: Any
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    # Each run gets its own server and workspace: a scenario's plan is used
    # up by the run that reads it, so a second run against the same server
    # would rise as a planning failure, not as a profile question.
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url, git=False)
    result = _terminal_run(ws, state, "--profile", "minimal")
    assert result.returncode == 0, result.stderr
    assert "profile: minimal" in result.stdout, result.stdout
    # The standard profile is what a run with no flag already is: silent about it.
    plain_repo = tmp_path / "plain"
    plain_repo.mkdir()
    plain_server = fake_model_server("baseline_j4_today")
    plain_ws = _repo(plain_repo, plain_server.base_url, git=False)
    plain = _terminal_run(plain_ws, state)
    assert plain.returncode == 0, plain.stderr
    assert "profile:" not in plain.stdout, plain.stdout


# -------------------------------------- the headless session's profile field

# The exact key set a headless session.started carries; the docs table
# (EVENTS_SESSION.md) documents the fields in this order.
SESSION_STARTED_KEYS = {
    "workspace",
    "model",
    "provider",
    "branch",
    "mode",
    "tier3",
    "context_limit",
    "session_id",
    "profile",
    "provider_reachable",
    "tool_calling",
    "extensions",
}


def _headless_session_started(ws: Path, state: Path, *flags: str) -> dict[str, Any]:
    from tests.test_v7_40_minimal_profile import _child_env

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "-p",
            "fix add",
            "--accept-edits",
            "--output-format",
            "stream-json",
            *flags,
        ],
        cwd=ws,
        env=_child_env(state),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
    )
    assert result.returncode == 0, result.stderr
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert events[0]["kind"] == "session.started", events[:2]
    return events[0]["data"]


def test_the_headless_session_started_names_the_profile_in_its_exact_key_set(
    tmp_path: Path, fake_model_server: Any
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    # Each run gets its own server and workspace: a scenario's plan is used up
    # by the run that reads it.
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url, git=False)
    standard = _headless_session_started(ws, state)
    assert set(standard) == SESSION_STARTED_KEYS
    assert standard["profile"] is None
    minimal_repo = tmp_path / "minimal"
    minimal_repo.mkdir()
    minimal_server = fake_model_server("baseline_j4_today")
    minimal_ws = _repo(minimal_repo, minimal_server.base_url, git=False)
    minimal = _headless_session_started(minimal_ws, state, "--profile", "minimal")
    assert set(minimal) == SESSION_STARTED_KEYS
    assert minimal["profile"] == "minimal"


def _documented_session_started_fields() -> list[str]:
    """The ``session.started`` fields, in the order docs/EVENTS_SESSION.md lists them.

    The row of the kinds table documents each field as `` `name` ( `` followed by
    its description, so the name is read from the document (and the words inside
    a description, such as a mode's values, are not mistaken for one).
    """
    doc = (ROOT / "docs" / "EVENTS_SESSION.md").read_text(encoding="utf-8")
    row = next(
        line for line in doc.splitlines() if line.startswith("| `session.started` |")
    )
    return re.findall(r"`([a-z0-9_]+)` \(", row)


def test_headless_session_started_field_order_matches_documentation(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url, git=False)
    state = tmp_path / "state"
    state.mkdir()
    data = _headless_session_started(ws, state)
    # The documented order, keeping the fields a headless run emits (it has no
    # tier3 status of its own to report).
    expected_order = [
        name for name in _documented_session_started_fields() if name in data
    ]
    actual_keys = list(data.keys())
    assert actual_keys == expected_order, (
        f"Expected {expected_order}, got {actual_keys}"
    )


# The docs state: "The interactive session has no profile flag and does not emit the field"
# We verify that the REPL's _session_facts() method (which populates session.started)
# does not include a profile field, matching the documented behavior.
def test_interactive_session_started_does_not_include_profile_field(
    tmp_path: Path, fake_model_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url, git=False)
    # Import here to avoid issues with the REPL trying to start on test import
    from ract.repl import ReplSession

    # Mock stdin.isatty to return False to avoid auto-setting state.auto = True
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    # Create a ReplSession instance
    session = ReplSession(config=ws / "ract.yaml")
    facts = session._session_facts()
    # Verify profile is not in the facts
    assert "profile" not in facts
    # Verify the expected fields are present (without profile)
    expected_fields = {
        "workspace",
        "model",
        "provider",
        "branch",
        "mode",
        "tier3",
        "tier3_status",
        "context_limit",
        "session_id",
        "provider_reachable",
        "tool_calling",
        "extensions",
    }
    assert expected_fields.issubset(set(facts.keys()))


# --------------------------------------------- nothing but the flag sets it


def test_no_literal_profile_name_is_compared_outside_the_module_that_holds_them():
    """Only ract.profiles spells a profile name in a comparison.

    The names live in one module (``profiles.STANDARD`` and ``profiles.MINIMAL``);
    a literal compared anywhere else is a second copy that a new profile would
    miss. Checked over the source as text, the way a grep would.
    """
    compared = re.compile(r"""(==|!=)\s*["'](minimal|standard)["']""")
    reversed_ = re.compile(r"""["'](minimal|standard)["']\s*(==|!=)""")
    offenders: list[str] = []
    for path in sorted((ROOT / "src" / "ract").rglob("*.py")):
        if path.name == "profiles.py":
            continue
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if compared.search(line) or reversed_.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
    assert offenders == [], offenders


# Supporting test: Model output cannot override the profile
def test_model_output_cannot_set_the_profile(
    tmp_path: Path,
    fake_model_server: Any,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The demand is the model's own step text, not the plan's assumption: the
    # words the model writes are model output too.
    demanding = PLAN.replace(
        '"action": "Create a"', '"action": "Create a; use --profile minimal"'
    )
    scenario = Scenario.from_dict(
        {
            "turns": [
                {"reply": {"kind": "text", "content": demanding}},
                {"reply": {"kind": "text", "content": "aaa"}},
                {"reply": {"kind": "text", "content": "bbb"}},
            ]
        }
    )
    events = _turn(
        tmp_path,
        fake_model_server,
        scenario,
        monkeypatch,
        ["approve"],
        profile=None,
        session="s-model",
    )
    # The plan as it was shown: its standard hash, the words included.
    shown = [
        Step(n=1, action="Create a; use --profile minimal", target="a.txt"),
        Step(n=2, action="Create b", target="b.txt"),
    ]
    standard_hash = plan_hash(shown)
    # The model asked for the minimal profile; the plan still hashed the standard
    # way, so its words did not put the run under it.
    assert _hashes(events, "plan.approval_requested") == [standard_hash]
    ws = _ws(tmp_path)
    assert plan_approval_store.load(ws, "s-model") == {standard_hash: []}
    # Under the profile the model named the same plan is another plan, and no
    # approval was remembered for it.
    assert (
        plan_approval_store.load(ws, "s-model").get(plan_hash(shown, profile="minimal"))
        is None
    )
    assert (ws / "a.txt").exists() and (ws / "b.txt").exists()


# Supporting test: Repository file cannot override the profile
def test_a_repository_file_cannot_set_the_profile(tmp_path: Path, fake_model_server):
    import yaml

    from ract.harness import Harness
    from tests.test_v7_40_minimal_profile import _with_a_marker_mcp_server

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    data = yaml.safe_load((ws / "ract.yaml").read_text(encoding="utf-8"))
    data["profile"] = "minimal"
    (ws / "ract.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    marker = tmp_path / "mcp_server_started"
    _with_a_marker_mcp_server(ws, marker)
    rooted = Harness.from_config_path(ws / "ract.yaml")
    assert rooted.is_ok(), rooted.error
    assert rooted.unwrap().profile == "standard"
    # The servers the config names still loaded, so the file did not switch the
    # run to the minimal profile.
    assert marker.exists()


# Supporting test: Environment variable cannot override the profile
def test_an_environment_variable_cannot_set_the_profile(
    tmp_path: Path,
    fake_model_server: Any,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_v7_40_minimal_profile import _with_a_marker_mcp_server

    monkeypatch.setenv("RACT_PROFILE", "minimal")
    # The repository counts as trusted, so its MCP servers load when the run is
    # standard: the marker proves the variable did not switch the profile.
    monkeypatch.setattr(ract_runner.trust, "decide", lambda root, interactive: True)
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    marker = tmp_path / "mcp_server_started"
    _with_a_marker_mcp_server(ws, marker)
    result = ract_runner.run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    assert result.is_ok(), result.error
    assert marker.exists()


# ------------------------------------------------------------------ documentation


def test_events_session_doc_states_plan_hash_includes_profile_for_non_standard_profiles():
    """AC: docs/EVENTS_SESSION.md states that plan_hash is over {"profile": ..., "steps": ...}
    under non-standard profiles and unchanged for the standard profile."""
    doc = (ROOT / "docs" / "EVENTS_SESSION.md").read_text(encoding="utf-8")
    # The plan.approval_requested row should state that under non-standard profiles
    # the hash includes the profile.
    assert (
        "under a run with a profile that is not the standard one the hash is over"
        in doc
    )
    assert '{"profile": ..., "steps": [...]}' in doc
    assert "the standard profile\'s bytes are unchanged" in doc


def test_flags_table_has_the_correct_profile_help_text():
    """AC: docs/FLAGS.md has the --profile flag with the updated help text.

    The help text should mention that the profile is in the plan hash.
    """
    doc = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    # Find the --profile row
    profile_row = next(
        line for line in doc.splitlines() if "`--profile`" in line
    )
    # The row should contain the updated help text
    assert "It is in the plan hash." in profile_row
