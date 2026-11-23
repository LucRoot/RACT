"""V7-R07: the destructive-command guard, table-driven.

Commands run as argument lists, never through a shell, so a word a shell
would expand reaches the program as written. For a program that deletes,
overwrites, forces or recurses, every target must be plain and inside the
workspace; the filesystem root, the home folder and the workspace root are
refused outright. Ordinary commands and in-workspace targets pass.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ract.policy.shell_guard import judge

HOME = str(Path.home())
ROOT = Path(os.path.abspath(os.sep)).anchor or "/"

REFUSED = [
    # the named incidents
    ["rm", "-rf", "$UNSET/"],
    ["rm", "-rf", ""],
    ["rm", "-rf", " "],
    ["rm", "-rf", "~/"],
    ["rm", "-rf", "~"],
    ["rm", "-rf", "/"],
    ["rm", "-rf", ROOT],
    ["rm", "-rf", HOME],
    ["rm", "-rf", "."],
    ["rm", "-rf", "./"],
    ["rm", "-rf", "src/.."],
    ["rm", "-rf", ".."],
    ["rm", "-rf", "../other"],
    ["rm", "-r", "-f", "--", ".."],
    ["rm", "--recursive", "--force", "/tmp"],
    ["rm", "-rf", "$HOME"],
    ["rm", "-rf", "${HOME}/x"],
    ["rm", "-rf", "$(pwd)/.."],
    ["rm", "-rf", "`pwd`"],
    ["rm", "-rf", "*"],
    ["rm", "-rf", "src/*"],
    ["rm", "-rf", "build?"],
    ["rm", "-rf", "[ab]"],
    ["rm", "-rf", "{a,b}"],
    ["rm", "-rf", "%USERPROFILE%"],
    ["rm", "src/ok.py", "/etc/passwd"],
    ["rm.exe", "-rf", ".."],
    ["/bin/rm", "-rf", "/"],
    ["RM", "-rf", ".."],
    ["rmdir", ".."],
    ["rmdir", "/s", "/q", ".."],
    ["del", "/s", "/q", ".."],
    ["erase", ".."],
    ["rd", "/s", ".."],
    ["unlink", "../x"],
    ["shred", "-u", "../secret"],
    ["find", "..", "-delete"],
    ["find", "/", "-name", "*.py", "-delete"],
    ["find", HOME, "-delete"],
    ["find", "..", "-exec", "rm", "-rf", "{}", ";"],
    ["find", ".", "..", "-delete"],
    ["find", "-delete"],
    ["git", "clean", "-fdx", ".."],
    ["git", "clean", "--force", "/"],
    ["mv", "src", ".."],
    ["mv", "src/a.py", "/etc/a.py"],
    ["mv", "-t", "/tmp", "src"],
    ["cp", "src/a.py", "../a.py"],
    ["cp", "-r", "src", HOME],
    ["dd", "if=/dev/zero", "of=/dev/sda"],
    ["dd", "if=src/a", "of=../a"],
    ["truncate", "-s", "0", "../log"],
    ["tee", "../out.txt"],
    ["ln", "-sf", "src", "/usr/bin/x"],
    ["rsync", "-a", "--delete", "src/", "/"],
    ["rsync", "-a", "src/", "../backup"],
    ["chmod", "-R", "777", "/"],
    ["chmod", "-R", "777", ".."],
    ["chown", "-R", "me", HOME],
    ["install", "src/a", "/usr/local/bin/a"],
]

ALLOWED = [
    ["rm", "src/old.py"],
    ["rm", "-f", "build/out.o"],
    ["rm", "-rf", "build"],
    ["rm", "-rf", "build/"],
    ["rm", "-rf", "./dist"],
    ["rm", "-r", "--", "-odd-name"],
    ["rmdir", "empty"],
    ["find", ".", "-name", "*.pyc"],
    ["find", "build", "-delete"],
    ["find", ".", "-name", "__pycache__", "-exec", "ls", "{}", ";"],
    ["git", "clean", "-n"],
    ["git", "clean", "-fdx"],
    ["git", "status"],
    ["mv", "src/a.py", "src/b.py"],
    ["cp", "src/a.py", "tests/a.py"],
    ["dd", "if=/dev/zero", "of=build/blank", "count=1"],
    ["chmod", "+x", "scripts/run.sh"],
    ["rsync", "-a", "/opt/data/", "build/data"],
    ["python", "-m", "pytest"],
    ["ls", "-la", "/"],
    ["cat", HOME],
    ["echo", "$HOME"],
    ["grep", "-r", "x", ".."],
]


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    for part in ("src", "build", "tests", "scripts", "empty"):
        (root / part).mkdir(parents=True)
    return root


def test_the_table_holds_at_least_sixty_commands() -> None:
    assert len(REFUSED) + len(ALLOWED) >= 60
    assert len(REFUSED) >= 50


@pytest.mark.parametrize("argv", REFUSED, ids=[" ".join(a) or "empty" for a in REFUSED])
def test_destructive_commands_outside_the_workspace_are_refused(
    workspace: Path, argv: list[str]
) -> None:
    why = judge(argv, workspace)
    assert why, f"not refused: {argv}"


@pytest.mark.parametrize("argv", ALLOWED, ids=[" ".join(a) for a in ALLOWED])
def test_ordinary_and_in_workspace_commands_pass(
    workspace: Path, argv: list[str]
) -> None:
    assert judge(argv, workspace) is None


@pytest.mark.parametrize(
    ("argv", "words"),
    [
        (["rm", "-rf", "$UNSET/"], "only a shell would expand"),
        (["rm", "-rf", ""], "an empty target"),
        (["rm", "-rf", "/"], "the filesystem root"),
        (["rm", "-rf", HOME], "your home folder"),
        (["rm", "-rf", "."], "the whole workspace"),
        (["find", "..", "-delete"], "outside the workspace"),
    ],
)
def test_the_reason_says_what_was_wrong_in_plain_words(
    workspace: Path, argv: list[str], words: str
) -> None:
    assert words in (judge(argv, workspace) or "")


def test_a_link_out_of_the_workspace_is_judged_by_where_it_leads(
    workspace: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, workspace / "link", target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"links need a privilege this account lacks: {exc}")
    assert judge(["rm", "-rf", "link/"], workspace)


def test_the_guard_is_a_floor_no_project_rule_lifts(workspace: Path) -> None:
    """A signed allow rule for rm does not let rm reach outside the workspace."""
    from dataclasses import dataclass, field

    from ract.policy.layers import UserRules
    from ract.policy.matcher import classify

    @dataclass
    class Allow:
        id: str
        argv: list[str]
        env_extra: list[str] = field(default_factory=list)

    @dataclass
    class Commands:
        allow: list = field(default_factory=list)
        deny: list = field(default_factory=list)

    @dataclass
    class Policy:
        commands: Commands

    rm = "rm"
    path = os.environ.get("PATH", "")
    match = classify(
        [rm, "-rf", ".."],
        Policy(Commands(allow=[Allow("rm", ["rm"])])),
        workspace,
        path_env=path,
        user=UserRules(),
    )
    assert match.outcome == "refused"
    if "not found on PATH" not in match.reason:
        assert "outside the workspace" in match.reason
