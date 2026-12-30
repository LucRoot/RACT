"""Tests for the duplication guard."""

from __future__ import annotations


import pytest

from ract.duplication_guard import DuplicationBlockedError, DuplicationGuard


def test_no_duplicates_for_new_symbol(tmp_path):
    # Existing symbol has structure that does not collapse to the new symbol.
    (tmp_path / "existing.py").write_text(
        "def old(x):\n    return x * 2\n", encoding="utf-8"
    )
    guard = DuplicationGuard(tmp_path)
    # Structurally different: no parameter, different return shape.
    matches = guard.check("new.py", "def new_thing():\n    return 'hello'\n")
    assert matches == []


def test_allows_rewrite_of_same_module_symbol(tmp_path):
    """Editing a file in place should not flag its own symbols as duplicates."""
    (tmp_path / "mod.py").write_text("def helper():\n    return 42\n", encoding="utf-8")
    guard = DuplicationGuard(tmp_path)
    duplicate = "def helper():\n    return 42\n"
    matches = guard.check("mod.py", duplicate)
    assert matches == []


def test_detects_cross_module_duplicate_function(tmp_path):
    (tmp_path / "existing.py").write_text(
        "def helper():\n    return 42\n", encoding="utf-8"
    )
    guard = DuplicationGuard(tmp_path)
    duplicate = "def helper():\n    return 42\n"
    matches = guard.check("mod.py", duplicate)
    assert len(matches) == 1
    assert matches[0].name == "helper"
    assert matches[0].similarity >= 0.85


def test_allows_similar_but_not_duplicate_function(tmp_path):
    (tmp_path / "existing.py").write_text(
        "def helper():\n    return 42\n", encoding="utf-8"
    )
    guard = DuplicationGuard(tmp_path)
    different = "def helper():\n    return 'hello world'\n"
    matches = guard.check("mod.py", different)
    assert matches == []


def test_check_and_block_raises_for_cross_module_duplicate(tmp_path):
    (tmp_path / "existing.py").write_text(
        "def helper():\n    return 42\n", encoding="utf-8"
    )
    guard = DuplicationGuard(tmp_path)
    duplicate = "def helper():\n    return 42\n"
    with pytest.raises(DuplicationBlockedError):
        guard.check_and_block("mod.py", duplicate)


def test_respects_custom_threshold(tmp_path):
    (tmp_path / "existing.py").write_text(
        "def helper():\n    return 42\n", encoding="utf-8"
    )
    # With threshold 1.0, only exact duplicates match.
    guard = DuplicationGuard(tmp_path, threshold=1.0)
    almost_same = "def helper():\n    return 43\n"
    matches = guard.check("mod.py", almost_same)
    assert matches == []


def test_handles_invalid_python_gracefully(tmp_path):
    guard = DuplicationGuard(tmp_path)
    matches = guard.check("mod.py", "def broken(:")
    assert matches == []


_ADD_TEST = "def test_add():\n    assert add(1, 2) == 3\n"
_SUB_TEST = "def test_subtract():\n    assert subtract(3, 2) == 1\n"


def test_new_test_file_may_resemble_an_existing_test(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_calc.py").write_text(_ADD_TEST, encoding="utf-8")
    guard = DuplicationGuard(tmp_path)
    assert guard.check("tests/test_subtract.py", _SUB_TEST) == []
    guard.check_and_block("tests/test_subtract.py", _SUB_TEST)


def test_source_copy_in_a_second_source_file_is_still_refused(tmp_path):
    body = "def add(a, b):\n    return a + b\n"
    (tmp_path / "calc.py").write_text(body, encoding="utf-8")
    guard = DuplicationGuard(tmp_path)
    matches = guard.check("other.py", body)
    assert [m.name for m in matches] == ["add"]
    with pytest.raises(DuplicationBlockedError) as err:
        guard.check_and_block("other.py", body)
    assert "reuse or extend add in calc.py instead of writing a copy" in str(err.value)


def test_source_write_is_not_compared_with_test_functions(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_calc.py").write_text(_ADD_TEST, encoding="utf-8")
    guard = DuplicationGuard(tmp_path)
    assert guard.check("src/checks.py", _SUB_TEST) == []


@pytest.mark.parametrize(
    "path",
    [
        "tests/x.py",
        "test/x.py",
        "src/test_x.py",
        "src/x_test.py",
        "tests/conftest.py",
        "tests\\test_x.py",
        "TESTS/test_X.py",
        "tests/sub/helpers.py",
    ],
)
def test_these_paths_are_test_files(tmp_path, path):
    from ract.duplication_guard import is_test_file

    assert is_test_file(path, tmp_path)


@pytest.mark.parametrize(
    "path",
    [
        "src/testing_utils.py",
        "src/contest.py",
        "conftest.py",
        "src/conftest.py",
        "src/tests/helpers.py",
        "src/pkg/test/helpers.py",
        "tests/../src/a.py",
        "tests/data.txt",
        "src/a.test.py",
        "__tests__/a.py",
        "noxfile.py",
    ],
)
def test_these_paths_are_not_test_files(tmp_path, path):
    from ract.duplication_guard import is_test_file

    assert not is_test_file(path, tmp_path)


def test_an_absolute_path_is_judged_inside_the_project(tmp_path):
    from ract.duplication_guard import is_test_file

    assert is_test_file(str(tmp_path / "tests" / "x.py"), tmp_path)
    assert not is_test_file(str(tmp_path / "src" / "a.py"), tmp_path)


def test_a_project_under_a_tests_folder_keeps_its_source_guarded(tmp_path):
    from ract.duplication_guard import is_test_file

    project = tmp_path / "tests" / "proj"
    (project / "src").mkdir(parents=True)
    assert not is_test_file(str(project / "src" / "a.py"), project)
    body = "def add(a, b):\n    return a + b\n"
    (project / "calc.py").write_text(body, encoding="utf-8")
    guard = DuplicationGuard(project)
    assert guard.check(str(project / "src" / "a.py"), body)


def test_a_path_outside_the_project_is_not_a_test_file(tmp_path):
    from ract.duplication_guard import is_test_file

    project = tmp_path / "proj"
    project.mkdir()
    assert not is_test_file(str(tmp_path / "tests" / "x.py"), project)
    assert not is_test_file("../tests/x.py", project)


def test_the_way_out_line_escapes_control_characters(tmp_path):
    from ract.duplication_guard import DuplicationMatch, way_out

    match = DuplicationMatch("m.f", "f\x1b[2J", "m\x07", "function", 0.9)
    line = way_out(match)
    assert "\x1b" not in line
    assert "\x07" not in line


def test_uses_provided_historian(tmp_path):
    from ract.codebase_historian import CodebaseHistorian

    (tmp_path / "existing.py").write_text("def helper(): pass\n", encoding="utf-8")
    historian = CodebaseHistorian(tmp_path).build()
    guard = DuplicationGuard(tmp_path, historian=historian)
    matches = guard.check("mod.py", "def helper(): pass\n")
    assert len(matches) == 1


def test_detects_renamed_clone(tmp_path):
    """AST normalization catches duplication even when every identifier is renamed."""
    (tmp_path / "existing.py").write_text(
        "def helper(a, b):\n    return a + b\n", encoding="utf-8"
    )
    guard = DuplicationGuard(tmp_path)
    # Same structure but all identifiers renamed.
    renamed_clone = "def compute(x, y):\n    return x + y\n"
    matches = guard.check("mod.py", renamed_clone)
    assert len(matches) == 1
    assert matches[0].similarity >= 0.85


def test_detects_renamed_clone_with_different_docstring(tmp_path):
    """Stripping docstrings means a copy-paste with renamed identifiers is still caught."""
    (tmp_path / "existing.py").write_text(
        '"""A helper module."""\n'
        "def helper(a, b):\n"
        '    """Adds two things."""\n'
        "    return a + b\n",
        encoding="utf-8",
    )
    guard = DuplicationGuard(tmp_path)
    renamed_clone = (
        '"""A compute module."""\n'
        "def compute(x, y):\n"
        '    """Computes a sum."""\n'
        "    return x + y\n"
    )
    matches = guard.check("mod.py", renamed_clone)
    assert len(matches) == 1
    assert matches[0].similarity >= 0.85


# RACT v0.7.2 - Evidence and Replay
