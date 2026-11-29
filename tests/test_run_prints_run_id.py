"""A single ``ract run`` ends by naming its run id and the command that
inspects it, on stderr, so stdout keeps what it carried before.

The lines fit 80, 60 and 40 columns and are plain text (no colour codes)
whatever NO_COLOR says. ``ract run --json`` keeps its ract.result/1 object on
stdout unchanged; the object has no field for the trace, so the run id goes
to stderr there too.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ract import cli
from ract.trace import run_trace, sink

NAME = "run-20261128T101500Z-abc123"
HEX = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    sink.clear_writer()
    yield
    sink.clear_writer()


@pytest.mark.parametrize("width", [80, 60, 40])
@pytest.mark.parametrize("run_id", [NAME, HEX])
def test_the_lines_fit_the_width_and_name_the_command(width: int, run_id: str) -> None:
    lines = cli.run_id_lines(run_id, width)
    assert all(len(line) <= width for line in lines), lines
    text = " ".join(line.strip() for line in lines)
    assert f"run id: {run_id}" in text
    assert f"ract trace inspect {run_id}" in text
    assert all("\x1b" not in line for line in lines)


def test_a_hostile_session_name_is_shown_escaped() -> None:
    lines = cli.run_id_lines("x\x1b[31mred", 80)
    assert all("\x1b" not in line for line in lines)


def _workspace(tmp_path: Path, fake_model_server):  # noqa: ANN001, ANN202
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    return _repo(tmp_path, server.base_url)


@pytest.mark.parametrize("no_color", [True, False])
def test_a_finished_run_ends_with_its_run_id_on_stderr(
    tmp_path: Path,
    fake_model_server,  # noqa: ANN001
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    no_color: bool,
) -> None:
    if no_color:
        monkeypatch.setenv("NO_COLOR", "1")
    else:
        monkeypatch.delenv("NO_COLOR", raising=False)
    ws = _workspace(tmp_path, fake_model_server)
    code = cli.main(
        [
            "run",
            "--config",
            str(ws / "ract.yaml"),
            "--dry-run",
            "--session",
            NAME,
            "fix add",
        ]
    )
    out, err = capsys.readouterr()
    assert code == 0, err
    tail = err.rstrip("\n").splitlines()[-2:]
    assert tail == cli.run_id_lines(NAME)
    assert "\x1b" not in "".join(tail)
    assert "run id:" not in out
    # The id it names finds the trace.
    assert run_trace.find_trace(ws, NAME) is not None


def test_a_failed_run_also_ends_with_its_run_id(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import ract_runner
    from ract.rooted import Rooted

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    monkeypatch.setattr(
        ract_runner,
        "_trusted_run",
        lambda *a, **k: Rooted(
            value=None, error="Provider call failed: odd", confidence=0.0
        ),
    )
    code = cli.main(
        ["run", "--config", str(ws / "ract.yaml"), "--dry-run", "--session", NAME, "x"]
    )
    _out, err = capsys.readouterr()
    assert code != 0
    assert err.rstrip("\n").splitlines()[-2:] == cli.run_id_lines(NAME)


def _plain_ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    return ws


def _run_argv(ws: Path) -> list[str]:
    return [
        "run",
        "--config",
        str(ws / "ract.yaml"),
        "--dry-run",
        "--session",
        NAME,
        "x",
    ]


def test_a_run_refused_before_its_trace_names_no_run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract.rooted import Rooted

    ws = _plain_ws(tmp_path)
    monkeypatch.setattr(
        cli,
        "run_ract",
        lambda *a, **k: Rooted(value=None, error="token_budget is bad", confidence=0.0),
    )
    cli.main(_run_argv(ws))
    err = capsys.readouterr().err
    assert "run id:" not in err and "trace inspect" not in err


def test_a_refused_run_names_nothing_even_when_an_older_trace_exists(
    tmp_path: Path,
    fake_model_server,  # noqa: ANN001
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The first run leaves a trace for the session; the second is refused
    (a bad token budget) before it opens its own, and names no run."""
    ws = _workspace(tmp_path, fake_model_server)
    config = str(ws / "ract.yaml")
    first = ["run", "--config", config, "--dry-run", "--session", NAME, "fix add"]
    assert cli.main(first) == 0
    assert run_trace.find_trace(ws, NAME) is not None
    capsys.readouterr()
    second = [
        "run",
        "--config",
        config,
        "--yolo",
        "--session",
        NAME,
        "--resume",
        "--token-budget",
        "-5",
        "fix add",
    ]
    assert cli.main(second) != 0
    err = capsys.readouterr().err
    assert "run id:" not in err and "trace inspect" not in err, err


def test_a_run_that_raises_still_names_its_trace(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import ract_runner

    def boom(*a, **k):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError("something broke")

    ws = _plain_ws(tmp_path)
    monkeypatch.setattr(ract_runner, "_trusted_run", boom)
    with pytest.raises(RuntimeError):
        cli.main(_run_argv(ws))
    err = capsys.readouterr().err
    assert err.rstrip("\n").splitlines()[-2:] == cli.run_id_lines(NAME)


def test_the_hard_stop_names_the_repair_command(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import ract_runner
    from ract.rooted import Rooted

    ws = _plain_ws(tmp_path)
    monkeypatch.setattr(ract_runner, "_trusted_run", lambda *a, **k: Rooted(value="ok"))

    def hard_stop(call, *a, **k):  # noqa: ANN001, ANN002, ANN003, ANN202
        call(*a, **k)  # the run opens its trace, then the second Ctrl-C
        return None

    monkeypatch.setattr(cli, "_interruptible", hard_stop)
    assert cli.main(_run_argv(ws)) == 5
    err = capsys.readouterr().err
    tail = " ".join(line.strip() for line in err.splitlines()[-3:])
    assert f"ract trace repair {NAME} --apply" in tail
    assert all(len(line) <= 80 for line in err.splitlines()[-3:])


def test_ract_run_json_keeps_stdout_one_document_and_names_the_run_on_stderr(
    tmp_path: Path,
    fake_model_server,  # noqa: ANN001
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    from ract.ract_runner import last_trace_id

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    ws = _workspace(tmp_path, fake_model_server)
    cli.main(["run", "--config", str(ws / "ract.yaml"), "--json", "fix add"])
    out, err = capsys.readouterr()
    document = json.loads(out)
    assert document["schema"] == "ract.result/1"
    assert "run id" not in out
    trace_id = last_trace_id()
    assert trace_id is not None
    assert err.rstrip("\n").splitlines()[-2:] == cli.run_id_lines(trace_id)
    assert run_trace.find_trace(ws, trace_id) is not None
