"""The QUICKSTART's request-context paragraph says what _curate_context does.

The size cap and the default budget are read from the harness constants, the
init budgets from the provider presets, and the order from a real temp project.
"""

from __future__ import annotations

import re
from pathlib import Path

from ract import harness
from ract.harness import _curate_context
from ract.provider_presets import PRESETS

ROOT = Path(__file__).resolve().parents[2]


def _paragraph() -> str:
    text = (ROOT / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")
    parts = text.split("Project instructions:", 1)
    assert len(parts) == 2, "the QUICKSTART has no request-context paragraph"
    return re.sub(r"\s+", " ", parts[1].split("\n\n", 1)[0])


def test_the_size_cap_and_default_budget_match_the_code() -> None:
    paragraph = _paragraph()
    assert f"({harness.CONTEXT_MAX_FILE_BYTES} bytes)" in paragraph
    assert f"{harness.CONTEXT_BUDGET_TOKENS} tokens when it is not set" in paragraph


def test_the_init_budgets_match_the_presets() -> None:
    local = {
        preset["context_budget_tokens"]
        for name, preset in PRESETS.items()
        if preset["providers"][name]["adapter"] == "local_http"
    }
    cloud = {
        preset["context_budget_tokens"]
        for name, preset in PRESETS.items()
        if preset["providers"][name]["adapter"] != "local_http"
    }
    assert len(local) == 1 and len(cloud) == 1
    paragraph = _paragraph()
    assert (
        f"`ract init` writes {local.pop()} for a local server and "
        f"{cloud.pop()} for a cloud one"
    ) in paragraph


def test_the_ignored_folders_are_all_named() -> None:
    paragraph = _paragraph()
    for folder in harness._CONTEXT_IGNORE_DIRS:
        assert f"`{folder}`" in paragraph, folder


def test_every_suffix_and_left_out_name_is_named() -> None:
    paragraph = _paragraph()
    for suffix in harness._CONTEXT_SUFFIXES:
        assert f"`{suffix}`" in paragraph, suffix
    for name in ("`ract.yaml`", "`ract.yml`", "the planning prompt file"):
        assert name in paragraph, name
    # The planning prompt file is named in words, not by its file name.
    for name in harness._CONTEXT_IGNORE_FILES:
        if not name.startswith("ract."):
            assert name not in paragraph, name


def test_each_named_secret_example_is_secret_and_secrets_py_is_not() -> None:
    from ract.tree_snapshot import is_secret_path

    paragraph = _paragraph()
    examples = paragraph.split("(such as ", 1)[1].split(";", 1)[0]
    names = re.findall(r"`([^`]+)`", examples)
    assert len(names) >= 4
    for name in names:
        rel = f"{name}/x" if name.startswith(".") and "." not in name[1:] else name
        assert is_secret_path(rel), name
    assert "`secrets.py` is source and is sent" in paragraph
    assert not is_secret_path("secrets.py")


def test_the_rewind_row_and_secret_rule_name_every_pattern() -> None:
    from ract import tree_snapshot as ts

    text = (ROOT / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if line.startswith("| `/rewind"))
    patterns = [
        *ts._SECRET_NAMES,
        *(g for g in ts._SECRET_GLOBS if not g.startswith(("secrets.", "id_"))),
        *ts._KEY_FILES,
        *ts._DATA_STEMS,
        *ts._DATA_SUFFIXES,
        *ts._TEXT_STEMS,
        *(g.removesuffix(".*") for g in ts._PUBLIC_KEY_GLOBS),
    ]
    for pattern in patterns:
        assert f"`{pattern}`" in row, pattern
        assert pattern in ts.SECRET_RULE, pattern
    assert "folder named `secrets`" in row
    assert "folder named secrets" in ts.SECRET_RULE


def test_only_request_words_longer_than_three_letters_rank(tmp_path: Path) -> None:
    assert "longer than three letters" in _paragraph()
    (tmp_path / "a.md").write_text("A_FIRST\n", encoding="utf-8")
    (tmp_path / "jump.md").write_text("JUMP_NOTES\n", encoding="utf-8")
    (tmp_path / "zzz.md").write_text("ZZZ_NOTES\n", encoding="utf-8")
    # "jump" has four letters and ranks jump.md first; "zzz" has three and
    # gives zzz.md nothing, so it keeps its listed place after a.md.
    context = _curate_context(tmp_path, "jump zzz", 100_000)
    assert context.index("JUMP_NOTES") < context.index("A_FIRST")
    assert context.index("A_FIRST") < context.index("ZZZ_NOTES")


def test_a_file_under_tests_comes_before_a_top_level_py(tmp_path: Path) -> None:
    (tmp_path / "y.py").write_text("TOP_PY = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "x.md").write_text("TESTS_MD\n", encoding="utf-8")
    context = _curate_context(tmp_path, "change it", 100_000)
    assert context.index("TESTS_MD") < context.index("TOP_PY")


def test_the_order_is_the_order_the_paragraph_says(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("README_BODY\n", encoding="utf-8")
    (tmp_path / "widget.md").write_text("WIDGET_NOTES\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("AGENTS_BODY\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "schema.json").write_text('{"SRC_JSON": 1}\n', encoding="utf-8")
    context = _curate_context(tmp_path, "change the widget", 100_000)
    # A name with a request word comes before README.md.
    assert context.index("WIDGET_NOTES") < context.index("README_BODY")
    # A non-.py file under src comes before a top-level .md.
    assert context.index("SRC_JSON") < context.index("README_BODY")
    assert context.index("SRC_JSON") < context.index("AGENTS_BODY")
