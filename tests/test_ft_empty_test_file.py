"""A file that exists with no bytes is judged as a new file at that path.

A first loop iteration can leave an empty ``tests/__init__.py``. The next
run used to hold on it as "a test file that exists" (tier 2) and could never
go on. Now an existing file of zero bytes has the tier a new file there has:
an ordinary write for a test file, and tier 2 still for a runner, build, CI,
guidance or control path. A file with content stays as it was. The size is
read again when the write happens, and a size that cannot be read keeps tier
2. No model, no network.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
from pathlib import Path
from typing import Any

import pytest

from ract.core.threat_model import CapabilityTier
from ract.executor.steps import Executor
from ract.manager import Plan, Step
from ract.tools import ToolRefused
from ract.tools import write as write_mod
from ract.tools.write import (
    ApplyPatchArgs,
    EditFileArgs,
    MoveFileArgs,
    WriteFileArgs,
    apply_patch,
    edit_file,
    path_tier,
    write_file,
)

T1 = CapabilityTier.TIER_1_WRITE
T2 = CapabilityTier.TIER_2_ENV


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "tests").mkdir(parents=True)
    return root


def _put(root: Path, rel: str, data: bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_an_empty_existing_test_file_is_tier_1_like_a_new_one(project: Path) -> None:
    assert path_tier(project, "tests/__init__.py") is T1
    _put(project, "tests/__init__.py", b"")
    assert path_tier(project, "tests/__init__.py") is T1


def test_an_empty_existing_test_file_in_a_nested_test_folder(project: Path) -> None:
    _put(project, "tests/unit/test_a.py", b"")
    assert path_tier(project, "tests/unit/test_a.py") is T1


def test_a_test_file_with_content_stays_tier_2(project: Path) -> None:
    _put(project, "tests/test_x.py", b"def test_x():\n    pass\n")
    assert path_tier(project, "tests/test_x.py") is T2
    _put(project, "tests/__init__.py", b"\n")
    assert path_tier(project, "tests/__init__.py") is T2


@pytest.mark.parametrize(
    "rel",
    [
        ".github/workflows/ci.yml",
        "pyproject.toml",
        "conftest.py",
        "tests/conftest.py",
        "pytest.ini",
        "AGENTS.md",
        "ract.yaml",
    ],
)
def test_an_empty_file_that_is_tier_2_when_new_stays_tier_2(
    project: Path, rel: str
) -> None:
    before = path_tier(project, rel)
    assert before is T2
    _put(project, rel, b"")
    assert path_tier(project, rel) is T2


def test_a_new_conftest_is_tier_2_so_an_empty_one_is_too(project: Path) -> None:
    # conftest.py is a runner configuration file: tier 2 even when new.
    assert path_tier(project, "tests/conftest.py") is T2
    _put(project, "tests/conftest.py", b"")
    assert path_tier(project, "tests/conftest.py") is T2


def test_an_unreadable_size_keeps_tier_2(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put(project, "tests/__init__.py", b"")
    real = os.lstat

    def refuse(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path).endswith("__init__.py"):
            raise PermissionError("no")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(write_mod.os, "lstat", refuse)
    assert path_tier(project, "tests/__init__.py") is T2


def test_a_zero_byte_link_is_not_treated_as_empty(project: Path) -> None:
    target = _put(project, "tests/real_empty.txt", b"")
    link = project / "tests" / "test_link.py"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("links are not available here")
    assert path_tier(project, "tests/test_link.py") is T2


def test_a_folder_named_like_a_test_file_stays_tier_2(project: Path) -> None:
    (project / "tests" / "test_dir.py").mkdir()
    assert path_tier(project, "tests/test_dir.py") is T2


def test_a_caller_that_says_the_file_exists_is_believed(project: Path) -> None:
    _put(project, "tests/__init__.py", b"")
    assert path_tier(project, "tests/__init__.py", existed=True) is T2


# ------------------------------------------------------------ the plan guard


def _executor(project: Path) -> Any:
    executor: Any = Executor.__new__(Executor)
    executor.project_dir = project
    executor.tier_2_approver = None
    executor.held_change = None
    return executor


def _plan(*targets: str) -> Plan:
    return Plan(
        assumption="a",
        confidence=0.9,
        steps=[
            Step(action=f"change {t}", provider_hint="local", expected_artifact=t)
            for t in targets
        ],
    )


def test_the_plan_guard_lets_a_plan_write_an_empty_test_file(project: Path) -> None:
    _put(project, "tests/__init__.py", b"")
    _put(project, "src/calc.py", b"x = 1\n")
    held = _executor(project)._hold_unanswerable_plan(
        _plan("src/calc.py", "tests/__init__.py")
    )
    assert held is None


def test_the_plan_guard_still_holds_a_test_file_with_content(project: Path) -> None:
    _put(project, "tests/__init__.py", b"# package\n")
    held = _executor(project)._hold_unanswerable_plan(_plan("tests/__init__.py"))
    assert held is not None and not held.is_ok()


def test_the_plan_guard_still_holds_an_empty_runner_config(project: Path) -> None:
    _put(project, "tests/conftest.py", b"")
    held = _executor(project)._hold_unanswerable_plan(_plan("tests/conftest.py"))
    assert held is not None and not held.is_ok()


# ------------------------------------------------- the same rule at the write


def test_call_tier_of_each_write_tool_on_an_empty_test_file_is_tier_1(
    project: Path,
) -> None:
    from ract.tools import REGISTRY

    _put(project, "tests/__init__.py", b"")
    _put(project, "tests/test_a.py", b"")
    empty = _digest(b"")
    calls = [
        ("write_file", WriteFileArgs(path="tests/__init__.py", content="x\n")),
        (
            "edit_file",
            EditFileArgs(
                path="tests/__init__.py", old="a", new="b", expected_digest=empty
            ),
        ),
        (
            "move_file",
            MoveFileArgs(
                path="tests/test_a.py",
                destination="tests/test_b.py",
                expected_digest=empty,
            ),
        ),
        (
            "apply_patch",
            ApplyPatchArgs(
                patch="--- a/tests/test_a.py\n+++ b/tests/test_a.py\n"
                "@@ -0,0 +1 @@\n+def test_a():\n"
            ),
        ),
    ]
    for name, args in calls:
        assert write_mod.call_tier(REGISTRY[name], args, project) is T1, name


def test_a_move_onto_an_existing_empty_test_file_is_still_refused(
    project: Path,
) -> None:
    _put(project, "src/a.py", b"x = 1\n")
    _put(project, "tests/test_b.py", b"")
    args = MoveFileArgs(
        path="src/a.py",
        destination="tests/test_b.py",
        expected_digest=_digest(b"x = 1\n"),
    )
    with pytest.raises(ToolRefused, match="exists"):
        write_mod.move_file(project, args)


def test_a_patch_gives_an_empty_test_file_its_first_content(project: Path) -> None:
    _put(project, "tests/test_a.py", b"")
    patch = (
        "--- a/tests/test_a.py\n+++ b/tests/test_a.py\n"
        "@@ -0,0 +1,2 @@\n+def test_a():\n+    pass\n"
    )
    with write_mod.approved_tier(T1):
        apply_patch(project, ApplyPatchArgs(patch=patch))
    assert (
        (project / "tests" / "test_a.py")
        .read_text(encoding="utf-8")
        .startswith("def test_a")
    )


def test_a_file_that_gained_content_after_the_check_is_refused_at_write(
    project: Path,
) -> None:
    path = _put(project, "tests/test_a.py", b"")
    assert path_tier(project, "tests/test_a.py") is T1
    # Changed between the check (tier 1) and the write.
    path.write_bytes(b"def test_old():\n    pass\n")
    args = WriteFileArgs(
        path="tests/test_a.py",
        content="def test_new():\n    pass\n",
        expected_digest=_digest(b"def test_old():\n    pass\n"),
    )
    with write_mod.approved_tier(T1):
        with pytest.raises(ToolRefused, match="changed since"):
            write_file(project, args)
    assert path.read_bytes() == b"def test_old():\n    pass\n"


def test_edit_and_patch_also_judge_the_file_at_write_time(project: Path) -> None:
    path = _put(project, "tests/test_a.py", b"def test_old():\n    pass\n")
    digest = _digest(b"def test_old():\n    pass\n")
    with write_mod.approved_tier(T1):
        with pytest.raises(ToolRefused, match="changed since"):
            edit_file(
                project,
                EditFileArgs(
                    path="tests/test_a.py",
                    old="test_old",
                    new="test_new",
                    expected_digest=digest,
                ),
            )
        patch = (
            "--- a/tests/test_a.py\n+++ b/tests/test_a.py\n"
            "@@ -1,2 +1,2 @@\n-def test_old():\n+def test_new():\n     pass\n"
        )
        with pytest.raises(ToolRefused, match="changed since"):
            apply_patch(project, ApplyPatchArgs(patch=patch))
    assert path.read_bytes() == b"def test_old():\n    pass\n"


def test_an_approved_tier_2_call_still_writes_a_test_file(project: Path) -> None:
    path = _put(project, "tests/test_a.py", b"def test_old():\n    pass\n")
    args = WriteFileArgs(
        path="tests/test_a.py",
        content="def test_new():\n    pass\n",
        expected_digest=_digest(b"def test_old():\n    pass\n"),
    )
    with write_mod.approved_tier(T2):
        write_file(project, args)
    assert b"test_new" in path.read_bytes()


def test_the_approved_tier_does_not_leak_out_of_its_block(project: Path) -> None:
    with write_mod.approved_tier(T1):
        pass
    path = _put(project, "tests/test_a.py", b"def test_old():\n    pass\n")
    args = WriteFileArgs(
        path="tests/test_a.py",
        content="def test_new():\n    pass\n",
        expected_digest=_digest(b"def test_old():\n    pass\n"),
    )
    write_file(project, args)  # a direct call has no gate to compare with
    assert b"test_new" in path.read_bytes()


def test_run_tool_sets_the_approved_tier_around_the_write(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import tools
    from ract.tools import REGISTRY, run_tool
    from ract.trace import run_trace

    monkeypatch.setattr(run_trace, "require_trace", lambda: None)
    seen: list[Any] = []
    spec = REGISTRY["write_file"]
    real = spec.run

    def spy(root: Path, args: Any) -> Any:
        seen.append(write_mod.current_approved_tier())
        return real(root, args)

    monkeypatch.setattr(tools, "_record_decision", lambda *a, **k: None)
    monkeypatch.setitem(REGISTRY, "write_file", dataclasses.replace(spec, run=spy))
    _put(project, "tests/__init__.py", b"")
    result = run_tool(
        project,
        "write_file",
        {
            "path": "tests/__init__.py",
            "content": "x = 1\n",
            "expected_digest": _digest(b""),
        },
    )
    assert result.is_ok(), result.error
    assert seen == [T1]
    assert write_mod.current_approved_tier() is None


@pytest.mark.parametrize(
    "spelling",
    ["tests/./test_link.py", "tests//test_link.py", "tests/away/../test_link.py"],
)
def test_a_zero_byte_link_is_not_empty_however_it_is_spelled(
    project: Path, spelling: str
) -> None:
    # ``away`` is a link to a folder elsewhere in the project: ``..`` from it
    # is that folder's parent, where the second link is, as the system opens it.
    target = _put(project, "tests/real_empty.txt", b"")
    other = project / "elsewhere" / "deep"
    other.mkdir(parents=True)
    try:
        (project / "tests" / "test_link.py").symlink_to(target)
        (other.parent / "test_link.py").symlink_to(target)
        (project / "tests" / "away").symlink_to(other, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("links are not available here")
    assert path_tier(project, spelling) is T2


def test_a_zero_byte_link_is_not_empty_even_when_links_are_unavailable(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import stat

    from ract import held_out

    # The link as written resolves to another, regular, empty file: judged
    # by its target alone (the old reading) it would be a new file, tier 1.
    _put(project, "tests/test_link.py", b"")
    _put(project, "tests/test_target.py", b"")
    real_key = held_out.path_key

    def resolve(rel: str, root: Any = None) -> str:
        if root is not None and rel.endswith("test_link.py"):
            return "tests/test_target.py"
        return real_key(rel, root)

    monkeypatch.setattr(held_out, "path_key", resolve)
    real = os.lstat

    class _Link:
        st_mode = stat.S_IFLNK | 0o777
        st_size = 0

    def fake(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path).endswith("test_link.py"):
            return _Link()
        return real(path, *args, **kwargs)

    class _Os:
        """``os`` as the write module sees it, with only ``lstat`` faked.

        Patching ``os.lstat`` itself would also reach ``os.path.realpath``,
        which on POSIX reads every part with it and then fails to read a
        link that is not one.
        """

        lstat = staticmethod(fake)

        def __getattr__(self, name: str) -> Any:
            return getattr(os, name)

    monkeypatch.setattr(write_mod, "os", _Os())
    assert path_tier(project, "tests/test_link.py") is T2


def test_a_file_committed_empty_is_not_counted_as_tracked(project: Path) -> None:
    import subprocess

    from ract.git_run import run_git

    _put(project, "tests/__init__.py", b"")
    _put(project, "tests/test_x.py", b"def test_x():\n    pass\n")
    for args in (
        ("init", "-q"),
        ("add", "-A"),
        (
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-q",
            "-m",
            "start",
        ),
    ):
        done = run_git(*args, cwd=project, timeout=60)
        assert done.returncode == 0, (args, done.stderr)
    executor: Any = Executor.__new__(Executor)
    executor.project_dir = project
    assert executor._was_tracked("tests/__init__.py") is False
    assert executor._was_tracked("tests/test_x.py") is True
    assert isinstance(subprocess.CompletedProcess, type)
