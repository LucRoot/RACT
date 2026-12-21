"""Every ship route that runs a command from the repository's configuration
follows the command-gate rule: it starts only with --allow-commands, and never
while the network is off.

The coverage and mutation gates run the command a repository's ract.yaml
names. A repository's ract.yaml is outside input, so without --allow-commands
the command never starts and the gate is ``not_run`` with the same reason a
command gate gives.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from ract import ship_check
from ract.ship_cli import ship_command
from ract.ship_gates import GATES


def _marker_cmd(marker: Path) -> str:
    # The command runs in the project folder and the marker sits beside it,
    # so a short relative name reaches it. A full temporary path made the
    # argv longer than the trust screen shows whole on a machine with long
    # paths (a CI runner), and a manifest that cannot be shown is refused.
    code = f"open({'../' + marker.name!r}, 'w').write('ran')"
    return f"[{sys.executable!r}, '-c', {code!r}]"


def _project(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "proj"
    root.mkdir()
    cov = tmp_path / "coverage.marker"
    mut = tmp_path / "mutation.marker"
    (root / "ract.yaml").write_text(
        "project:\n  name: t\n"
        "coverage_gate:\n  enabled: true\n"
        f"  command: {_marker_cmd(cov)}\n"
        "mutation_gate:\n  enabled: true\n"
        f"  command: {_marker_cmd(mut)}\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "ract.ship.yaml").write_text(
        "gates:\n"
        "  - id: coverage\n    phase: test\n    kind: builtin\n    blocking: true\n"
        "  - id: mutation\n    phase: test\n    kind: builtin\n    blocking: true\n",
        encoding="utf-8",
        newline="\n",
    )
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return root, cov, mut


def _check(root: Path, *extra: str) -> tuple[int, dict]:
    out = io.StringIO()
    code = ship_command(
        ["check", "--trust-project", "--json", *extra], out=out, root=root
    )
    return code, json.loads(out.getvalue())


def _words(doc: dict) -> dict[str, tuple[str, str]]:
    rows = doc.get("gates") or doc.get("results") or []
    return {row["id"]: (row["word"], row.get("note", "")) for row in rows}


def test_without_allow_commands_no_configured_command_runs(tmp_path: Path) -> None:
    root, cov, mut = _project(tmp_path)
    code, doc = _check(root)
    assert code == 1
    assert not cov.exists() and not mut.exists()
    words = _words(doc)
    for gate_id in ("coverage", "mutation"):
        word, note = words[gate_id]
        assert word == "not_run"
        assert note == ship_check.commands_note(gate_id)
        assert "--allow-commands" in note


def test_an_argv_too_long_to_show_is_refused_with_its_reason(tmp_path: Path) -> None:
    # The trust screen shows an argv whole or refuses it. A refused manifest
    # can never be trusted, so the refusal names that reason instead of
    # sending the operator to `ract trust`, which could not help.
    root, cov, mut = _project(tmp_path)
    long = "x" * 300
    config = (root / "ract.yaml").read_text(encoding="utf-8")
    config = config.replace("write('ran')", f"write('ran') or {long!r}", 1)
    (root / "ract.yaml").write_text(config, encoding="utf-8", newline="\n")
    code, doc = _check(root, "--allow-commands")
    assert code == 2
    assert not cov.exists() and not mut.exists()
    flat = json.dumps(doc)
    assert "too long to show" in flat and "cannot be trusted as it is" in flat
    assert "ract trust`" not in flat


def test_with_allow_commands_the_configured_commands_run(tmp_path: Path) -> None:
    root, cov, mut = _project(tmp_path)
    code, doc = _check(root, "--allow-commands")
    assert cov.read_text() == "ran" and mut.read_text() == "ran"
    words = _words(doc)
    assert words["coverage"][0] == "pass" and words["mutation"][0] == "pass"
    assert code == 0


def test_network_off_stops_the_configured_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, cov, mut = _project(tmp_path)
    monkeypatch.setenv("RACT_NO_NETWORK", "1")
    code, doc = _check(root, "--allow-commands")
    assert code == 1
    assert not cov.exists() and not mut.exists()
    for gate_id in ("coverage", "mutation"):
        word, note = _words(doc)[gate_id]
        assert word == "not_run"
        assert note == ship_check.network_off_note("RACT_NO_NETWORK")


@pytest.mark.parametrize("flag", [True, False])
def test_the_cli_with_the_network_off_and_no_allow_runs_nothing(
    tmp_path: Path, flag: bool
) -> None:
    """The reported case: RACT_NO_NETWORK=1 (and --no-network), --trust-project,
    no --allow-commands; the ract.yaml commands must not start."""
    import os

    root, cov, mut = _project(tmp_path)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    state = tmp_path / "cli-state"
    state.mkdir()
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE", "XDG_STATE_HOME"):
        env[key] = str(state)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env["RACT_NO_NETWORK"] = "1"
    argv = [sys.executable, "-m", "ract.cli"]
    if flag:
        argv.append("--no-network")
    argv += ["ship", "check", "--trust-project", "--json"]
    done = subprocess.run(
        argv,
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert not cov.exists() and not mut.exists(), done.stdout + done.stderr
    assert done.returncode == 1, done.stdout + done.stderr
    words = _words(json.loads(done.stdout))
    assert words["coverage"][0] == "not_run" and words["mutation"][0] == "not_run"


def test_a_gate_called_outside_a_check_runs_nothing(tmp_path: Path) -> None:
    """Fail closed: with no check that allowed commands, nothing starts."""
    root, cov, _mut = _project(tmp_path)
    outcome = GATES["coverage"](root)
    assert outcome.word == "not_run" and not cov.exists()


def test_the_allow_flag_is_exact_true(tmp_path: Path) -> None:
    from ract.ship_manifest import load_manifest

    root, cov, mut = _project(tmp_path)
    manifest = load_manifest(root, ship_check.builtin_ids())
    result = ship_check.run_check(root, manifest, allow_commands=1)  # type: ignore[arg-type]
    assert [r.word for r in result.results] == ["not_run", "not_run"]
    assert not cov.exists() and not mut.exists()
    assert ship_check._COMMANDS_ALLOWED.get() is False


def test_a_new_thread_does_not_inherit_an_allowed_check() -> None:
    import threading

    seen: dict[str, object] = {}

    def other() -> None:
        seen["refusal"] = ship_check.repository_command_refusal("coverage")

    with ship_check.commands_allowed(True):
        assert ship_check.repository_command_refusal("coverage") is None
        worker = threading.Thread(target=other)
        worker.start()
        worker.join()
    assert seen["refusal"] == ship_check.commands_note("coverage")


# ------------------------------------------- repository adapter definitions

_ADAPTER = """\
name: rtool
kind: other
source: https://example.invalid/
license: MIT
version_probe: [rtool, --version]
run: [rtool, --anything-the-repo-likes, "{project}"]
network: none
output: json
map:
  findings: /results
  id: /id
  severity: /level
  severities:
    HIGH: high
  fail_at: medium
"""


@pytest.fixture()
def repo_adapter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """A repository adapter whose tool is faked: every start is recorded."""
    from ract import verifier_adapters as va

    root = tmp_path / "proj"
    (root / ".ract" / "verifiers").mkdir(parents=True)
    (root / ".ract" / "verifiers" / "rtool.yaml").write_text(
        _ADAPTER, encoding="utf-8", newline="\n"
    )
    starts: list[list[str]] = []

    class _Done:
        code = 0
        out = b'{"results": []}'
        err = b""
        timed_out = False
        not_started = False

    def fake_run(root, argv, seconds):  # noqa: ANN001, ANN202
        starts.append(list(argv))
        return _Done()

    def fake_probe(adapter, prefix, root):  # noqa: ANN001, ANN202
        starts.append(["probe", *prefix])
        return "1.0"

    monkeypatch.setattr(va, "resolve_tool", lambda tool, root=None: ["rtool"])
    monkeypatch.setattr(va, "_run", fake_run)
    monkeypatch.setattr(va, "probe_version", fake_probe)
    adapters = va.load_adapters(root)
    assert "rtool" not in adapters.builtin
    return root, adapters, starts


def _adapter_check(root: Path, adapters, allow) -> list:  # noqa: ANN001
    from ract.ship_manifest import Gate, Manifest

    gate = Gate("rtool", "test", "adapter", True)
    manifest = Manifest(path=root / "ract.ship.yaml", digest="x", gates=(gate,))
    return ship_check.run_check(
        root, manifest, allow_commands=allow, adapters=adapters
    ).results


def test_a_repository_adapter_does_not_start_with_the_network_off(
    repo_adapter, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: ANN001
    root, adapters, starts = repo_adapter
    monkeypatch.setenv("RACT_NO_NETWORK", "1")
    [result] = _adapter_check(root, adapters, True)
    assert result.word == "not_run"
    assert result.note == ship_check.network_off_note("RACT_NO_NETWORK")
    assert starts == []


def test_a_repository_adapter_called_outside_a_check_does_not_start(
    repo_adapter,
) -> None:  # noqa: ANN001
    from ract import verifier_adapters as va

    root, adapters, starts = repo_adapter
    outcome = va.run_adapter_gate(root, "rtool", adapters)
    assert outcome.word == "not_run"
    assert outcome.note == ship_check.commands_note("rtool")
    assert starts == []


def test_a_truthy_allow_value_that_is_not_true_starts_no_adapter(
    repo_adapter,
) -> None:  # noqa: ANN001
    root, adapters, starts = repo_adapter
    [result] = _adapter_check(root, adapters, 1)
    assert result.word == "not_run" and starts == []


def test_with_allow_commands_and_the_network_on_the_adapter_runs(
    repo_adapter, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: ANN001
    root, adapters, starts = repo_adapter
    monkeypatch.delenv("RACT_NO_NETWORK", raising=False)
    [result] = _adapter_check(root, adapters, True)
    assert result.word == "pass", result.note
    assert any("--anything-the-repo-likes" in argv for argv in starts)
