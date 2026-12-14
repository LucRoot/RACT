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
    ["cp", "-tD:", "src/a"],
    ["rsync", "-a", "--delete", "src/", "rsync://host/mod/"],
    ["rsync", "-a", "src/", "host::mod"],
    ["tar", "--absolute", "-xf", "a.tar"],
    ["chown", "user:group", "/etc/x"],
    ["curl", "-H", "Accept: x", "-o", "../x", "https://example.com"],
    ["cp", "/opt/data", "build/"],
    ["ln", "-s", "/etc", "build/etc"],
    ["install", "-D", "/usr/bin/x", "build/x"],
    ["rsync", "-a", "/opt/data/", "build/"],
    ["rsync", "-a", "/opt/data/", "build/data"],
    ["cp", "-at", "/etc", "src/a"],
    ["cp", "-rt/etc", "src/a"],
    ["install", "-Dt", "/etc", "src/a"],
    ["curl", "-fsSLo", "../x", "https://example.com"],
    ["wget", "-qO", "../x", "https://example.com"],
    ["sort", "-uo", "/etc/x", "a"],
    ["tar", "-xvC", "..", "-f", "a.tar"],
    ["rsync", "-aT", "../x", "src/", "build/"],
    ["chmod", "-R", "-w", "/"],
    ["chmod", "-x", "../x"],
    ["git", "-c", "clean.requireForce=false", "-C", "..", "clean", "-dx"],
    ["tar", "-cf", "../out.tar", "src"],
    ["tar", "-xPf", "a.tar"],
    ["tar", "xfC", "a.tar", ".."],
    ["7z", "a", "../out.7z", "src"],
    ["python", "-m", "zipfile", "-c", "../o.zip", "src"],
    ["py", "-3", "-m", "zipfile", "-e", "a.zip", ".."],
    ["curl", "-D", "../x", "https://example.com"],
    ["curl", "--trace", "../x", "https://example.com"],
    ["wget", "-a", "../x", "https://example.com"],
    ["robocopy", "../x", "build", "/MOV"],
    ["robocopy", "src", "C:/Users", "/MIR"],
    ["xcopy", "src", "C:/x", "/y"],
    ["takeown", "/f", "C:/x", "/r"],
    ["icacls", "C:/x", "/reset", "/t"],
    ["cipher", "/w:C:/"],
    ["format", "D:"],
    ["tar", "-xf", "a.tar", "-C", ".."],
    ["tar", "-xf", "a.tar", "--directory=.."],
    ["unzip", "a.zip", "-d", ".."],
    ["7z", "x", "a.7z", "-o.."],
    ["curl", "-o", "../x", "https://example.com"],
    ["wget", "-O", "../x", "https://example.com"],
    ["python", "-m", "zipfile", "-e", "a.zip", ".."],
    ["sort", "-o", "/etc/x", "a"],
    ["busybox", "rm", "-rf", "/etc"],
    ["toybox", "rm", "-rf", "/etc"],
    ["npx", "rimraf", "/"],
    ["npx", "-y", "rimraf", ".."],
    ["rimraf", "/"],
    ["trash-put", "/etc"],
    ["gio", "trash", "/etc"],
    ["mkfs.ext4", "/dev/sda"],
    ["wipefs", "-a", "/dev/sda"],
    ["find", "/", "-fprint", "../x"],
    ["git", "worktree", "remove", "--force", "../wt"],
    ["cp", "-t/etc", "src/a"],
    ["cp", "--target=/etc", "src/a"],
    ["chmod", "-R", "--reference=build", "/"],
    ["rsync", "-a", "--remove-source-files", "/etc/", "build/"],
    ["rsync", "-a", "--backup-dir=/etc", "src/", "build/"],
    ["rsync", "-a", "src/", "host:/"],
    ["git", "-C", "..", "clean", "-fdx"],
    ["git", "--git-dir=../.git", "--work-tree=..", "clean", "-fdx"],
    ["find", "-L", "..", "-delete"],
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
    ["python", "-m", "pytest"],
    ["ls", "-la", "/"],
    ["cat", HOME],
    ["echo", "$HOME"],
    ["grep", "-r", "x", ".."],
    ["git", "clean", "-fdx", "-e", "..", "build"],
    ["chown", "user:group", "build/x"],
    ["chown", "-R", "www-data:www-data", "build"],
    ["curl", "-H", "Accept: */*", "-o", "build/x", "https://example.com"],
    ["curl", "-u", "user:pass", "-o", "build/x", "https://example.com"],
    ["wget", "--header=Accept: x/y", "-O", "build/x", "https://example.com"],
    ["rsync", "-a", "--exclude=/node_modules", "src/", "build/"],
    ["rsync", "-a", "--exclude", "/.git", "src/", "build/"],
    ["tar", "-czf", "build/o.tgz", "--exclude=/src/x", "src"],
    ["git", "clean", "-fdx", "-e", "/dist"],
    ["unzip", "build/a.zip", "-x", "/tmp/*", "-d", "build"],
    ["sort", "-t", "/", "-k2", "src/a", "-o", "build/x"],
    ["curl", "-fsSLo", "build/x", "https://example.com"],
    ["chmod", "-R", "u+w", "src"],
    ["cp", "-r", "src/.", "build"],
    ["tar", "-xf", "build/a.tar", "-C", "build"],
    ["7z", "x", "build/a.7z", "-obuild"],
    ["rm", "-rf", "*"],
    ["rm", "-rf", "src/*"],
    ["rm", "-rf", "[ab]"],
    ["mv", "src/a[1].py", "src/b.py"],
    ["mv", "app/[id]/page.tsx", "app/[slug]/page.tsx"],
    ["tar", "-xf", "a.tar", "-C", "build"],
    ["curl", "-o", "build/x", "https://example.com"],
    ["chmod", "-R", "--reference=build", "src"],
]


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    for part in ("src", "build", "tests", "scripts", "empty", "app"):
        (root / part).mkdir(parents=True)
    return root


def test_the_table_holds_at_least_sixty_commands() -> None:
    assert len(REFUSED) + len(ALLOWED) >= 60
    assert len(REFUSED) >= 50


_WINDOWS_ONLY = pytest.mark.skipif(
    os.name != "nt", reason="D:x names another drive only on Windows"
)
_REFUSED_CASES = [pytest.param(a, id=" ".join(a) or "empty") for a in REFUSED] + [
    pytest.param(["cp", "-tD:x", "src/a"], id="cp -tD:x src/a", marks=_WINDOWS_ONLY)
]


@pytest.mark.parametrize("argv", _REFUSED_CASES)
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


def test_find_delete_is_refused_by_the_matcher_before_the_guard(
    workspace: Path,
) -> None:
    """``find -delete`` never reaches a rule: the matcher refuses it outright."""
    from ract.policy.layers import UserRules
    from ract.policy.matcher import classify

    match = classify(["find", ".", "-delete"], None, workspace, user=UserRules())
    assert match.outcome == "refused"


def test_the_covered_list_names_what_the_docs_name() -> None:
    from ract.policy.shell_guard import COVERED

    text = (Path(__file__).resolve().parents[1] / "docs" / "SECURITY.md").read_text(
        encoding="utf-8"
    )
    for name in ("rm", "robocopy", "tar", "curl", "rsync", "git clean", "dd"):
        assert name in COVERED and f"`{name}" in text, name


def test_a_git_work_tree_set_in_the_environment_is_judged(workspace: Path) -> None:
    assert judge(["git", "clean", "-fdx"], workspace, ["GIT_WORK_TREE=.."])
    assert judge(["git", "clean", "-fdx"], workspace, ["GIT_DIR=../.git"])
    assert judge(["git", "clean", "-fdx"], workspace, ["OTHER=.."]) is None
