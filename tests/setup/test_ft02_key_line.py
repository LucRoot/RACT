"""FT-02: when the key is not set, setup says the one command for this machine's shell.

The line is a placeholder ("your key"), never a value. It says the PowerShell or
cmd form lasts for this window only, and the setx form stays for new terminals.
Simulated shells: PowerShell (PSModulePath present), cmd (Windows without it),
and bash or zsh (SHELL set on POSIX).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from ract.setup import wizard
from tests.setup.test_wizard import _io

VAR = "OPENAI_API_KEY"


def test_powershell_gets_the_env_line_and_the_setx_line() -> None:
    lines = wizard._key_lines(VAR, {"PSModulePath": "x"}, "nt")
    text = "\n".join(lines)
    assert f'$env:{VAR} = "your key"' in text, text
    assert f'setx {VAR} "your key"' in text, text
    assert "this window only" in text, text


def test_cmd_gets_the_set_line_and_no_powershell_form() -> None:
    lines = wizard._key_lines(VAR, {}, "nt")
    text = "\n".join(lines)
    assert f"set {VAR}=your key" in text, text
    assert "$env:" not in text, text


def test_bash_or_zsh_gets_the_export_line() -> None:
    lines = wizard._key_lines(VAR, {"SHELL": "/bin/zsh"}, "posix")
    text = "\n".join(lines)
    assert f'export {VAR}="your key"' in text, text
    assert "setx" not in text and "$env:" not in text, text


def test_no_line_ever_carries_a_value_from_the_environment() -> None:
    secret = "sk-secret-value-1234567890"
    for environ, platform in (
        ({"PSModulePath": "x", "OTHER": secret}, "nt"),
        ({"OTHER": secret}, "nt"),
        ({"SHELL": "/bin/bash", "OTHER": secret}, "posix"),
    ):
        assert secret not in "\n".join(wizard._key_lines(VAR, environ, platform))


def test_the_not_set_branch_of_setup_prints_the_line(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    answers = wizard.Answers(provider="cloud", cloud_preset="openai")
    io, said, _ = _io([], [], environ={})

    assert wizard.run(tmp_path, answers=answers, interactive=False, io=io) == 0
    text = "\n".join(said)
    assert "OPENAI_API_KEY is not set" in text
    assert "your key" in text, text
