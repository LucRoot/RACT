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
    parts = text.split("Project instructions and the request context:", 1)
    assert len(parts) == 2, "the QUICKSTART has no request-context paragraph"
    return re.sub(r"\s+", " ", parts[1].split("\n\n", 1)[0])


def test_the_size_cap_and_default_budget_match_the_code() -> None:
    paragraph = _paragraph()
    assert f"files over {harness.CONTEXT_MAX_FILE_BYTES} bytes" in paragraph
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
