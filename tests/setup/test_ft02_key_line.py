"""FT-02: when the key is not set, setup says the command for this machine's shell.

The line is a placeholder ("your key"), never a value. Every Windows process
inherits PSModulePath, so it cannot tell PowerShell from cmd or Git Bash: on
Windows, Git Bash (SHELL or MSYSTEM set) gets the export form and anything else
gets both the PowerShell and the cmd forms, each labelled. Elsewhere SHELL
decides. Each command stands alone on its own indented line so it can be
copied at any width.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ract.setup import wizard
from tests.setup.test_wizard import _io

VAR = "OPENAI_API_KEY"
INHERITED = {"PSModulePath": "C:/Windows/system32"}


def _commands(lines: list[str], *starts: str) -> list[str]:
    """The lines that are a command: indented four spaces, nothing else on them."""
    return [line for line in lines if line.startswith("    ") and line.strip()]


def test_windows_without_a_unix_shell_gets_both_forms_labelled() -> None:
    lines = wizard._key_lines(VAR, INHERITED, "nt")
    assert "  PowerShell:" in lines, lines
    assert "  cmd:" in lines, lines
    assert f"    $env:{VAR} = 'your key'" in lines, lines
    assert f"    set {VAR}=your key" in lines, lines
    assert f'    setx {VAR} "your key"' in lines, lines
    # PSModulePath alone never picks a shell: the cmd form is not dead.
    assert lines == wizard._key_lines(VAR, {}, "nt")


def test_the_cmd_form_says_no_quotes_and_no_trailing_spaces() -> None:
    lines = wizard._key_lines(VAR, INHERITED, "nt")
    at = lines.index(f"    set {VAR}=your key")
    note = " ".join(line.strip() for line in lines[at + 1 : at + 3])
    assert "no quotes" in note and "no trailing spaces" in note, lines
    assert all(len(line) <= 80 for line in lines), lines
    assert all("—" not in line and "–" not in line for line in lines)


def test_the_setx_advice_says_plain_text_and_names_the_safer_choice() -> None:
    lines = wizard._key_lines(VAR, INHERITED, "nt")
    text = " ".join(line.strip() for line in lines)
    assert "plain text" in text, text
    assert "any program you run can read" in text, text
    assert "secret manager" in text, text
    assert "only you can read" in text, text


@pytest.mark.parametrize(
    "environ", [{"SHELL": "/usr/bin/bash"}, {"MSYSTEM": "MINGW64"}]
)
def test_git_bash_on_windows_gets_the_export_form(environ: dict[str, str]) -> None:
    lines = wizard._key_lines(VAR, {**INHERITED, **environ}, "nt")
    text = "\n".join(lines)
    assert f"    export {VAR}='your key'" in lines, lines
    assert "$env:" not in text and "setx" not in text, text
    assert "~/.bashrc" in text, text


@pytest.mark.parametrize(
    ("shell", "command", "profile"),
    [
        ("/bin/bash", f"export {VAR}='your key'", "~/.bashrc"),
        ("/usr/bin/zsh", f"export {VAR}='your key'", "~/.zshrc"),
        ("/usr/bin/fish", f"set -x {VAR} 'your key'", "config.fish"),
        ("/bin/csh", f"setenv {VAR} 'your key'", "~/.cshrc"),
        ("/bin/tcsh", f"setenv {VAR} 'your key'", "~/.cshrc"),
        ("/bin/sh", f"export {VAR}='your key'", "~/.bashrc"),
    ],
)
def test_elsewhere_the_shell_variable_decides(
    shell: str, command: str, profile: str
) -> None:
    lines = wizard._key_lines(VAR, {"SHELL": shell}, "posix")
    text = "\n".join(lines)
    assert f"    {command}" in lines, lines
    assert profile in text, text
    assert "setx" not in text and "$env:" not in text, text


def test_no_shell_variable_elsewhere_still_gets_the_export_form() -> None:
    assert f"    export {VAR}='your key'" in wizard._key_lines(VAR, {}, "posix")


def test_each_command_is_alone_on_its_own_indented_line() -> None:
    for environ, platform in (
        (INHERITED, "nt"),
        ({"SHELL": "/bin/bash"}, "posix"),
        ({"SHELL": "/usr/bin/fish"}, "posix"),
    ):
        lines = wizard._key_lines(VAR, environ, platform)
        found = _commands(lines)
        assert found, lines
        for line in found:
            assert "your key" in line, line
            assert "for this window" not in line and "to keep" not in line, line
            assert len(line) <= 40, line
        # explanatory words never share a line with a command
        for line in lines:
            if "your key" in line:
                assert line.startswith("    "), line


def test_no_line_ever_carries_a_value_from_the_environment() -> None:
    secret = "sk-secret-value-1234567890"
    for environ, platform in (
        ({"PSModulePath": "x", "OTHER": secret}, "nt"),
        ({"OTHER": secret, "SHELL": "/bin/bash"}, "nt"),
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


def test_add_provider_with_the_key_not_set_prints_the_same_lines(
    tmp_path: Path,
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    base = wizard.Answers(provider="cloud", cloud_preset="openai")
    io0, _said0, _ = _io([], [], environ={})
    assert wizard.run(tmp_path, answers=base, interactive=False, io=io0) == 0

    more = wizard.Answers(
        provider="cloud", cloud_preset="anthropic", add_provider=True, check=True
    )
    io, said, _ = _io([], [], environ={})
    assert wizard.run(tmp_path, answers=more, interactive=False, io=io) == 0
    text = "\n".join(said)
    assert "key variable is not set" in text, text
    assert "your key" in text, text
    assert any(line.startswith("    ") and "your key" in line for line in said), said
