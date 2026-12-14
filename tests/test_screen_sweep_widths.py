"""The new and changed screens at 80, 60 and 40 columns, plain text.

Each screen here printed a line wider than a 40 or 60 column terminal, cut a
question short on a narrow screen, or differed from its written screen spec
(docs/ux/v07/SCREEN_SPEC_*.md and the goldens beside them). The fixes are in
wording and wrapping only: what each command does is unchanged.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from ract import redaction, ship_report
from ract.trace import run_trace, sink
from ract.trace.cli_trace import _trace_command

REPO = Path(__file__).resolve().parents[1]
GOLDEN = REPO / "docs" / "ux" / "v07" / "golden"
WIDTHS = (80, 60, 40)
RUN = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def _homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Every home and state folder points into this test's own folder."""
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        folder = tmp_path / "homes" / name.lower()
        folder.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(folder))
    monkeypatch.delenv("NO_COLOR", raising=False)
    sink.clear_writer()
    yield
    sink.clear_writer()
    redaction.clear_known()


def _fits(text: str, width: int) -> None:
    wide = [line for line in text.splitlines() if len(line) > width]
    assert not wide, wide
    assert "\x1b" not in text


# ------------------------------------------------------------ trace anchor


def _trace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "a repository with a rather long folder name"
    repo.mkdir()
    (repo / "ract.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    with run_trace.run_trace(repo, RUN) as writer:
        for index in range(3):
            sink.emit("prompt.sent", {"n": index})
    return writer.path


@pytest.mark.parametrize("width", WIDTHS)
def test_the_anchor_screens_fit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    width: int,
) -> None:
    _trace(tmp_path, monkeypatch)
    monkeypatch.setenv("COLUMNS", str(width))
    # Without a person at a terminal the anchor stays in the current folder.
    anchor = Path.cwd() / "anchor.json"
    assert _trace_command(["anchor", RUN, str(anchor)]) == 0
    written = capsys.readouterr()
    assert "unsigned" in written.out and "same disk" in " ".join(written.out.split())
    _fits(written.out + written.err, width)
    # The head is shown whole: the folded parts join back to the 64 characters.
    joined = "".join(written.out.split())
    head = json.loads(anchor.read_text(encoding="utf-8"))["head"]
    assert head in joined

    assert _trace_command(["verify", RUN, "--anchor", str(anchor)]) == 0
    checked = capsys.readouterr()
    assert "not who wrote the file" in " ".join(checked.out.split())
    _fits(checked.out + checked.err, width)

    # A second anchor to the same file is refused, in lines that fit.
    assert _trace_command(["anchor", RUN, str(anchor)]) == 1
    refused = capsys.readouterr()
    assert "nothing was written" in " ".join(refused.err.split())
    _fits(refused.out + refused.err, width)


@pytest.mark.parametrize("width", WIDTHS)
def test_an_export_refusal_fits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    width: int,
) -> None:
    _trace(tmp_path, monkeypatch)
    monkeypatch.setenv("COLUMNS", str(width))
    # A file inside the workspace is refused; the refusal names the folder.
    assert _trace_command(["export", RUN, "--otel", "inside.json"]) == 2
    refused = capsys.readouterr()
    assert "not written" in " ".join(refused.err.split())
    _fits(refused.out + refused.err, width)


# ------------------------------------------------------------ ship approve


def _report_file(folder: Path) -> tuple[Path, str]:
    """The golden's sample: three passes, a blocking failure and a not_run."""
    body: dict[str, Any] = {
        "schema": ship_report.REPORT_SCHEMA,
        "commit": "3f2a9c1",
        "gates": [
            {"id": "workflow-pins", "word": "pass", "blocking": True},
            {"id": "hidden-text", "word": "pass", "blocking": True},
            {"id": "lockfile", "word": "fail", "blocking": True},
            {"id": "secrets", "word": "pass", "blocking": True},
            {"id": "coverage", "word": "not_run", "blocking": False},
        ],
        "signature": "unsigned",
    }
    body["report_digest"] = ship_report._report_digest(body)
    path = folder / "report.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path, body["report_digest"]


def test_the_approve_refusal_equals_the_golden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "60")
    path, digest = _report_file(tmp_path)
    out = io.StringIO()
    result = ship_report.approve(
        tmp_path, path, reason="x", state_dir=tmp_path, interactive=True, out=out
    )
    assert result.returncode == 2
    golden = (GOLDEN / "ship_approve_60.txt").read_text(encoding="utf-8")
    assert out.getvalue() == golden.replace("b84e3f01c27d", digest[:12])


@pytest.mark.parametrize("width", WIDTHS)
def test_the_approve_refusal_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    monkeypatch.setenv("COLUMNS", str(width))
    path, _digest = _report_file(tmp_path)
    out = io.StringIO()
    ship_report.approve(
        tmp_path, path, reason="x", state_dir=tmp_path, interactive=True, out=out
    )
    _fits(out.getvalue(), width)
    assert "approval is refused" in " ".join(out.getvalue().split())


def _clean_report(tmp_path: Path) -> tuple[Path, Path, Path]:
    import subprocess

    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    (root / "ract.ship.yaml").write_text(
        "gates:\n  - id: workflow-pins\n    phase: static\n"
        "    kind: builtin\n    blocking: true\n",
        encoding="utf-8",
        newline="\n",
    )
    for args in (
        ["init", "-q"],
        ["add", "-A"],
        ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    state = tmp_path / "state"
    state.mkdir()
    made = ship_report.report(root, state_dir=state, trust_project=True)
    assert made.returncode == 0
    return root, state, made.report_path


@pytest.mark.parametrize("width", WIDTHS)
def test_an_unsigned_approval_says_so_in_the_spec_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    root, state, report = _clean_report(tmp_path)
    digest = json.loads(report.read_text(encoding="utf-8"))["report_digest"]
    monkeypatch.setenv("COLUMNS", str(width))
    out = io.StringIO()
    result = ship_report.approve(
        root, report, reason="read it", state_dir=state, interactive=True, out=out
    )
    assert result.returncode == 0
    text = out.getvalue()
    _fits(text, width)
    assert text.splitlines()[0] == f"ship approve: report {digest[:12]}..."
    assert (
        f"approval recorded as a note for report {digest[:12]}...; unsigned; "
        "verify --require-approval will not accept it"
    ) in " ".join(text.split())

    out = io.StringIO()
    assert (
        ship_report.verify(
            root, report, require_approval=True, state_dir=state, out=out
        ).returncode
        == 3
    )
    shown = out.getvalue()
    _fits(shown, width)
    assert shown.splitlines()[0] == f"ship verify: report {digest[:12]}..."
    assert "a note is not proof" in shown


# ------------------------------------------------------------ doctor


@pytest.mark.parametrize("width", WIDTHS)
def test_doctor_sandbox_fits_every_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], width: int
) -> None:
    from ract.cli import _doctor_sandbox

    monkeypatch.setenv("COLUMNS", str(width))
    assert _doctor_sandbox(json_output=False) == 0
    out = capsys.readouterr().out
    assert out.startswith("platform: ") and "grant: " in out
    _fits(out, width)


@pytest.mark.parametrize("width", WIDTHS)
def test_doctor_egress_fits_every_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], width: int
) -> None:
    from ract import cli
    from ract.tui import console

    monkeypatch.setattr(console.console, "width", width)
    monkeypatch.setenv("NO_COLOR", "1")
    assert cli._doctor_egress(json_output=False) == 0
    out = capsys.readouterr().out
    assert "Sent without a secret scan" in " ".join(out.split())
    _fits(out, width)
    assert not [line for line in out.splitlines() if line.endswith(" ")]


@pytest.mark.parametrize("width", WIDTHS)
def test_doctor_tier3_names_what_the_grant_does_not_make_available(width: int) -> None:
    from ract.security.other_backends import NOT_WIRED
    from ract.ui.tier3_report import GrantFacts, Tier3Facts, tier3_report_lines

    facts = Tier3Facts(
        grant=GrantFacts(found=False),
        why_off="no grant",
        key_present=False,
        key_location="keys",
        key_protection="none",
        window="locked",
        sandbox_backend="none",
        sandbox_confines="nothing",
        sandbox_does_not="process limits",
        entry_point_record="none",
        session_mode="ask",
        tools_unavailable=("git_push (tier 3 is off)", "web_fetch (tier 3 is off)"),
        notes=[f"backend wsl2: {NOT_WIRED['wsl2']}"],
    )
    text = "\n".join(tier3_report_lines(facts, width))
    _fits(text, width)
    flat = " ".join(text.split())
    assert "tools it does not make available: git_push (tier 3 is off)" in flat
    assert "row D" not in flat and "operator's" not in flat


@pytest.mark.parametrize("width", WIDTHS)
def test_doctor_tier3_names_an_unusable_user_configuration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], width: int, monkeypatch
) -> None:
    from ract.cli import _doctor_tier3
    from ract.policy.layers import user_config_file

    path = user_config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("sandbox:\n  strict: maybe\n", encoding="utf-8")
    (tmp_path / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    monkeypatch.setenv("COLUMNS", str(width))
    assert _doctor_tier3(tmp_path / "ract.yaml", json_output=False) == 0
    out = capsys.readouterr().out
    _fits(out, width)
    flat = " ".join(out.split())
    assert "why tier 3 is off: your user configuration" in flat
    assert "why tier 3 is off: no grant" not in flat


# ------------------------------------------------------------ questions


def _answers(
    monkeypatch: pytest.MonkeyPatch, *typed: str, echo: bool = False
) -> list[str]:
    from ract import approval_callback

    prompts: list[str] = []
    queue = list(typed)

    def read(prompt: str) -> str:
        prompts.append(prompt)
        if echo:
            # The prompt as the console shows it, then a mark for the answer.
            print(f"{prompt.rstrip()}\n<asked>")
        if not queue:
            raise EOFError
        return queue.pop(0)

    monkeypatch.setattr(approval_callback, "_read", read)
    return prompts


@pytest.mark.parametrize("width", WIDTHS)
def test_the_whole_plan_question_is_shown_before_the_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], width: int
) -> None:
    from ract import approval_callback, turn_context
    from ract.manager import Plan, Step
    from ract.ui.plan_approval_view import QUESTION

    monkeypatch.setattr(approval_callback, "_terminal_width", lambda: width)
    monkeypatch.setattr(turn_context, "report", lambda kind, data: None)
    plan = Plan(
        "x",
        0.8,
        [
            Step("add a failing test", "coder", "tests/test_calc.py"),
            Step("fix add()", "coder", "src/calc.py"),
        ],
    )
    from ract import question_gate

    real_open = question_gate.open_question

    def open_question() -> None:
        print("<open>")
        real_open()

    monkeypatch.setattr(question_gate, "open_question", open_question)
    prompts = _answers(monkeypatch, "zzz", "cancel", echo=True)
    approval_callback.console_plan_approval(plan)
    out = capsys.readouterr().out
    _fits(out, width)
    assert "[ ] 1." not in out  # the checklist is plan.proposed's to show
    assert len(prompts) == 2
    # Each ask opens the question first (heartbeat lines and type-ahead held),
    # then shows the whole question: its first lines, then the prompt.
    question = " ".join(QUESTION.split())
    for asked in out.split("<asked>")[:2]:
        lines = asked.splitlines()
        start = max(i for i, line in enumerate(lines) if line.startswith("Run it?"))
        assert lines[start - 1] == "<open>" and "<open>" not in lines[start:], lines
        assert " ".join(" ".join(lines[start:]).split()) == question


@pytest.mark.parametrize("width", WIDTHS)
def test_the_tier3_rule_and_notes_wrap_under_their_labels(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], width: int
) -> None:
    from ract import approval_callback

    monkeypatch.setattr(approval_callback, "_terminal_width", lambda: width)
    _answers(monkeypatch, "n")
    approval_callback.console_tier_3_prompt(
        {
            "argv": ["python", "-m", "pytest", "-q"],
            "cwd": "work",
            "network": "off",
            "sandbox": "not enforced",
            "rule": "tests",
            "why": "matched the allow rule's prefix python -m pytest and its folder",
            "follows": "this follows a web_fetch of docs.example.org in this session",
            "external_content": (
                "asked every time: this session holds external content (web_fetch "
                "https://docs.example.org/a/long/path); no allow rule covers it"
            ),
            "notes": ["the allowlist rule was signed a while ago, on the first day"],
        }
    )
    out = capsys.readouterr().out
    _fits(out, width)
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("rule: "))
    heads = ("note: ", "this follows", "asked every time:")
    seen = [line for line in lines[start + 1 :] if line.startswith(heads)]
    assert len(seen) == 3, lines
    for line in lines[start + 1 :]:
        if line.startswith(heads):
            continue
        assert line.startswith("    "), line


@pytest.mark.parametrize("width", WIDTHS)
def test_a_hunk_heading_with_a_long_path_fits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], width: int
) -> None:
    from ract import approval_callback

    monkeypatch.setattr(approval_callback, "_terminal_width", lambda: width)
    _answers(monkeypatch, "r")
    path = "src/a_package_with_a_long_name/and_a_module_with_a_long_name.py"
    approval_callback.console_proposed_reviewer(path, b"a = 1\n", b"a = 2\n")
    out = capsys.readouterr().out
    _fits(out, width)
    # The whole heading is there, the path unbroken once the folds are joined.
    assert f"Hunk1of1in{path}:" in "".join(out.split())


# ------------------------------------------------------------ run and strict


@pytest.mark.parametrize("width", WIDTHS)
def test_a_strict_refusal_of_the_self_test_fits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], width: int
) -> None:
    from ract import cli
    from ract.security.command_sandbox import StrictRefused

    def refused(self: Any, **_kw: Any) -> Any:
        raise StrictRefused(
            "sandbox.strict is on in your user configuration and the self-test "
            "runs outside any sandbox; nothing ran"
        )

    monkeypatch.setattr(cli.SelfTestBenchmarkMode, "run_tests", refused)
    monkeypatch.setenv("COLUMNS", str(width))
    assert cli.main(["--self-test"]) == 1
    captured = capsys.readouterr()
    _fits(captured.out + captured.err, width)
    assert "nothing ran" in captured.err


@pytest.mark.parametrize("width", WIDTHS)
def test_the_run_hint_after_a_failed_run_fits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    width: int,
) -> None:
    from ract import cli, ract_runner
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
    monkeypatch.setenv("COLUMNS", str(width))
    cli.main(["run", "--config", str(ws / "ract.yaml"), "--dry-run", "x"])
    err = capsys.readouterr().err
    hints = [line for line in err.splitlines() if line.startswith("hint: ")]
    assert hints
    tail = err[err.index("hint: ") :]
    _fits(tail, width)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_failed_line_after_a_run_wraps_with_an_indent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    width: int,
) -> None:
    from ract import cli, ract_runner
    from ract.rooted import Rooted

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    error = (
        "The model did not return a plan, also when asked again; try a larger "
        "model or /model, or say which file and which change you want"
    )
    monkeypatch.setattr(
        ract_runner,
        "_trusted_run",
        lambda *a, **k: Rooted(value=None, error=error, confidence=0.0),
    )
    monkeypatch.setenv("COLUMNS", str(width))
    cli.main(["run", "--config", str(ws / "ract.yaml"), "--dry-run", "x"])
    err = capsys.readouterr().err
    lines = err.splitlines()
    first = next(i for i, line in enumerate(lines) if "failed: The model" in line)
    block = lines[first : lines.index(next(x for x in lines if x.startswith("hint: ")))]
    assert len(block) > 1
    _fits("\n".join(block), width)
    assert not [line for line in block if line.endswith(" ")]
    assert all(line.startswith("  ") for line in block[1:]), block
    assert " ".join(error.split()) in " ".join(" ".join(block).split())


# ------------------------------------------------------------ second round


def _git_project(tmp_path: Path, manifest: str) -> Path:
    import subprocess

    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    (root / ".gitignore").write_text(".ract/\n*.json\n", encoding="utf-8")
    (root / "ract.ship.yaml").write_text(manifest, encoding="utf-8", newline="\n")
    for args in (
        ["init", "-q"],
        ["add", "-A"],
        ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    return root


_PINS = (
    "gates:\n  - id: workflow-pins\n    phase: static\n"
    "    kind: builtin\n    blocking: true\n"
)


def test_report_json_with_out_says_the_copy_on_one_stderr_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.ship_cli import ship_command

    root = _git_project(tmp_path, _PINS)
    monkeypatch.setenv("COLUMNS", "40")
    # --out stays in the project folder.
    target = root / "a folder with a long name for the copies" / "report.json"
    printed = io.StringIO()
    argv = ["report", "--trust-project", "--json", "--out", str(target)]
    assert ship_command(argv, out=printed, root=root) == 0
    json.loads(printed.getvalue())  # stdout is the one document
    assert f"report copied to: {target}" in capsys.readouterr().err.splitlines()


@pytest.mark.parametrize("width", WIDTHS)
def test_the_report_names_its_file_and_ends_with_the_closing_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    root = _git_project(tmp_path, _PINS)
    state = tmp_path / "state"
    monkeypatch.setenv("COLUMNS", str(width))
    shown = io.StringIO()
    made = ship_report.report(root, state_dir=state, trust_project=True, out=shown)
    text = shown.getvalue()
    _fits(text, width)
    folded = io.StringIO()
    ship_report._say(folded, f"report file: {made.report_path}")
    assert folded.getvalue() in text
    assert text.index(folded.getvalue()) < text.index("These checks")
    assert " ".join(text.split()).endswith("not a security audit.")


def test_the_doctor_rule_is_plain_when_piped(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items() if k != "NO_COLOR"}
    env["PYTHONPATH"] = str(REPO / "src")
    env["COLUMNS"] = "60"
    (tmp_path / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    plain = subprocess.run(
        [sys.executable, "-m", "ract.cli", "doctor", "--egress"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    no_colour = subprocess.run(
        [sys.executable, "-m", "ract.cli", "doctor", "--egress"],
        cwd=tmp_path,
        env={**env, "NO_COLOR": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert "\u2500" not in plain.stdout
    assert plain.stdout.splitlines()[0] == no_colour.stdout.splitlines()[0]


@pytest.mark.parametrize("width", WIDTHS)
def test_doctor_egress_keeps_the_host_lines_indented(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], width: int
) -> None:
    import os

    from ract import cli, egress_ledger
    from ract.tui import console

    for host in ("models.example.org", "a-much-longer-host-name.example.org"):
        egress_ledger.write(
            {
                "t": egress_ledger.now(),
                "pid": os.getpid(),
                "kind": "model",
                "host": host,
                "purpose": "plan",
                "tokens_in": 1200,
                "tokens_out": 300,
                "bytes_out": 4096,
                "bytes_in": 2048,
            }
        )
    monkeypatch.setattr(console.console, "width", width)
    assert cli._doctor_egress(json_output=False) == 0
    out = capsys.readouterr().out
    _fits(out, width)
    lines = out.splitlines()
    for host in ("models.example.org:", "a-much-longer-host-name.example.org:"):
        line = next(x for x in lines if host in x)
        assert line.startswith("  ") and not line.startswith("   "), line
        # A host line that wraps goes on two spaces further in.
        after = lines[lines.index(line) + 1]
        if not after.lstrip().startswith(("a-much", "model requests")):
            assert after.startswith("    "), after


@pytest.mark.parametrize("width", WIDTHS)
def test_a_multi_line_mutation_error_folds_each_line_and_escapes_the_tails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], width: int
) -> None:
    from ract import cli
    from ract.rooted import Rooted

    error = (
        "the mutation run exited 2\n"
        "stdout tail:\n"
        "  \x1b[31mFAILED\x1b[0m tests/test_a_module_with_a_long_name.py::test_one "
        "and some more words after it\n"
        "stderr tail:\n"
        "  error: nothing collected"
    )
    monkeypatch.setattr(
        cli,
        "run_mutation_tests",
        lambda *a, **k: Rooted(value=None, error=error, confidence=0.0),
    )
    monkeypatch.setenv("COLUMNS", str(width))
    assert cli.main(["mutation", "run"]) == 1
    err = capsys.readouterr().err
    _fits(err, width)
    lines = err.splitlines()
    assert lines[0].startswith("[ract] mutation testing failed:")
    assert "stdout tail:" in lines and "stderr tail:" in lines
    # The tail's escape characters are shown replaced (safe_text), its indent kept.
    assert any(line.startswith("  �[31mFAILED") for line in lines), lines
    assert any(line == "  error: nothing collected" for line in lines), lines


def test_a_long_path_breaks_after_a_separator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "40")
    path = "state\\ract\\ship\\0123456789abcdef\\approvals\\0123456789ab.approval.json"
    out = io.StringIO()
    ship_report._say(out, f"approval: {path}")
    lines = out.getvalue().splitlines()
    _fits(out.getvalue(), 40)
    assert all(line.startswith("  ") for line in lines[1:])
    assert all(line.endswith(("\\", ":")) for line in lines[:-1]), lines
    assert "".join(line.strip() for line in lines) == f"approval:{path}"


@pytest.mark.parametrize("width", WIDTHS)
def test_a_signed_approval_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    root, state, report = _clean_report(tmp_path)
    digest = json.loads(report.read_text(encoding="utf-8"))["report_digest"]

    class Signer:
        key_id = "k-0123456789ab"

        def sign_message(self, message: bytes) -> bytes:
            return b"s" * 64

    monkeypatch.setattr(ship_report, "_operator_key", lambda: Signer())
    monkeypatch.setenv("COLUMNS", str(width))
    out = io.StringIO()
    result = ship_report.approve(
        root, report, reason="read it", state_dir=state, interactive=True, out=out
    )
    assert result.returncode == 0
    text = out.getvalue()
    _fits(text, width)
    assert f"approval signed for report {digest[:12]}..." in " ".join(text.split())
    assert "note" not in text


def _verify_golden(name: str, digest: str, head: str) -> str:
    golden = (GOLDEN / name).read_text(encoding="utf-8")
    return golden.replace("b84e3f01c27d", digest[:12]).replace(
        "3f2a9c1d8e40", head[:12]
    )


def test_the_verify_screens_equal_their_goldens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    root, state, report = _clean_report(tmp_path)
    digest = json.loads(report.read_text(encoding="utf-8"))["report_digest"]
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True
    ).stdout.strip()
    monkeypatch.setenv("COLUMNS", "60")
    out = io.StringIO()
    ship_report.verify(root, report, require_approval=True, state_dir=state, out=out)
    assert out.getvalue() == _verify_golden("ship_verify_60.txt", digest, head)
    ship_report.approve(
        root, report, reason="read it", state_dir=state, interactive=True
    )
    out = io.StringIO()
    ship_report.verify(root, report, require_approval=True, state_dir=state, out=out)
    assert out.getvalue() == _verify_golden("ship_verify_unsigned_60.txt", digest, head)


# ------------------------------------------------------------ third round


@pytest.mark.parametrize("json_mode", [False, True], ids=["screen", "json"])
def test_a_copy_that_cannot_be_written_still_shows_the_report_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    json_mode: bool,
) -> None:
    from ract.ship_check import EXIT_INVALID
    from ract.ship_cli import ship_command

    root = _git_project(tmp_path, _PINS)
    monkeypatch.setenv("COLUMNS", "60")
    target = root / "a folder already there"  # --out stays in the project
    target.mkdir()
    printed = io.StringIO()
    argv = ["report", "--trust-project", "--out", str(target)]
    if json_mode:
        argv.append("--json")
    assert ship_command(argv, out=printed, root=root) == EXIT_INVALID
    err = capsys.readouterr().err
    assert "Traceback" not in err
    flat_err = " ".join(err.split())
    assert f"report copied to: {target}" not in flat_err
    # On the screen form the note is folded; the path is read across lines.
    assert "the copy was not written" in flat_err
    assert "".join(str(target).split()) in "".join(err.split())
    if json_mode:
        document = json.loads(printed.getvalue())
        assert document["schema"] == "ract.ship/1"
    else:
        shown = printed.getvalue()
        assert "report file:" in shown
        assert " ".join(shown.split()).endswith("not a security audit.")


@pytest.mark.parametrize("width", WIDTHS)
def test_the_report_header_folds_a_long_project_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    root = _git_project(tmp_path, _PINS)
    long_root = tmp_path / ("a project with a really long folder name " * 2).strip()
    root.rename(long_root)
    monkeypatch.setenv("COLUMNS", str(width))
    shown = io.StringIO()
    ship_report.report(
        long_root, state_dir=tmp_path / "s", trust_project=True, out=shown
    )
    _fits(shown.getvalue(), width)
    assert shown.getvalue().startswith("ship report: a project")


HOSTILE = "boom \x1b[31mred‮evil\rover\nsecond line of the error that is long"


@pytest.mark.parametrize("width", WIDTHS)
def test_error_folded_escapes_folds_each_line_and_shows_the_tag(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], width: int
) -> None:
    from ract.tui import RactConsole

    monkeypatch.setenv("COLUMNS", str(width))
    monkeypatch.setenv("NO_COLOR", "1")
    RactConsole().error_folded(f"failed: {HOSTILE} " + "word " * 30)
    err = capsys.readouterr().err
    _fits(err, width)
    assert "\x1b" not in err and "‮" not in err and "\r" not in err
    lines = err.splitlines()
    assert "[ract] failed: boom" in lines[0]
    second = next(i for i, x in enumerate(lines) if "second line" in x)
    # The error's own second line starts a line of its own, indented.
    assert lines[second].lstrip().startswith("second line")
    assert lines[second].startswith("   ")
    assert not [x for x in lines if x.endswith(" ")]


def test_console_error_shows_the_tag(capsys: pytest.CaptureFixture[str]) -> None:
    from ract.tui import RactConsole

    RactConsole().error("boom")
    assert "[ract] boom" in capsys.readouterr().err
