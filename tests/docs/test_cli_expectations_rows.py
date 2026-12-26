"""The QUICKSTART and help sentences for the CLI expectations rows say what the code does.

Each test reads the sentence where a first-time user meets it and checks it
against the code that does the work, so a later change to either side fails here.
"""

from __future__ import annotations

import re
from pathlib import Path

from ract import harness

ROOT = Path(__file__).resolve().parents[2]


def _wrapped(text: str) -> str:
    """The text as a sentence flow: wrapped lines joined, spaces collapsed."""
    return re.sub(r"\s+", " ", text)


def _paragraph(doc: str, opening: str) -> str:
    parts = doc.split(opening, 1)
    assert len(parts) == 2, f"the QUICKSTART has no paragraph opening {opening!r}"
    return _wrapped(parts[1].split("\n\n", 1)[0])


def _quickstart() -> str:
    return (ROOT / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")


def test_the_instruction_files_paragraph_matches_the_context_the_model_gets(
    tmp_path: Path,
) -> None:
    paragraph = _paragraph(_quickstart(), "Project instructions:")
    # Every kind of file the context takes is named, and the budget key.
    for suffix in sorted(harness._CONTEXT_SUFFIXES):
        assert f"`{suffix}`" in paragraph, f"{suffix} is not named"
    assert "context_budget_tokens" in paragraph
    assert "100 KB" in paragraph
    for name in ("AGENTS.md", "CLAUDE.md", "ract.md"):
        assert name in paragraph
    # The code gives a README no first place and reads files at any depth.
    assert "README first" not in paragraph
    assert "at the top level" not in paragraph

    (tmp_path / "README.md").write_text("readme\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "AGENTS.md").write_text("rules\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    shown = [
        line
        for line in harness._curate_context(
            tmp_path, "add a greeting", 4096
        ).splitlines()
        if line.startswith("--- ")
    ]
    assert "--- docs/AGENTS.md ---" in shown
    assert shown[0] == "--- src/a.py ---"


def test_the_git_mode_toggle_is_named_in_the_help_the_flags_table_and_the_error(
    monkeypatch,
) -> None:
    from ract.git_mode import _NOT_ENABLED
    from tests.docs.flags_table import _help_text

    toggle = "git_mode: true"
    assert toggle in _NOT_ENABLED
    for columns in ("80", "60", "40"):
        monkeypatch.setenv("COLUMNS", columns)
        text = _help_text(["run"])
        options = text.split("options:", 1)[1]
        block = options.split("  --mode {default,documentation,git}", 1)[1]
        block = block.split("  --session", 1)[0]
        assert all(len(line) <= int(columns) for line in block.splitlines()), columns
        assert toggle in _wrapped(block), columns
    flags = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    row = next(line for line in flags.splitlines() if line.startswith("| `--mode` |"))
    assert toggle in row


def test_the_troubleshooting_guide_tells_a_timeout_from_a_refusal() -> None:
    import httpx

    from ract.providers.openai_provider import OpenAICompatibleProvider

    guide = (ROOT / "docs" / "troubleshooting.md").read_text(encoding="utf-8")
    section = _wrapped(
        guide.split("## Provider connection failures", 1)[1].split("\n## ", 1)[0]
    )
    request = httpx.Request("POST", "http://x")
    local = OpenAICompatibleProvider(
        {"url": "http://127.0.0.1:9/v1", "model": "m", "timeout": 30}
    )
    remote = OpenAICompatibleProvider(
        {"url": "https://api.example.invalid/v1", "model": "m"}
    )
    said = {
        "refused": local.describe_error(httpx.ConnectError("r", request=request)),
        "silent": local.describe_error(httpx.ConnectTimeout("t", request=request)),
        "slow": local.describe_error(httpx.ReadTimeout("t", request=request)),
        "remote": remote.describe_error(httpx.ConnectError("d", request=request)),
    }
    # The guide quotes each wording with the address written as <url>.
    for name, text in said.items():
        shown = (
            text.replace("http://127.0.0.1:9/v1", "<url>")
            .replace("https://api.example.invalid/v1", "<url>")
            .replace("30 s", "N s")
        )
        assert f"`{shown}`" in section, (name, shown)

    # The doctor probe waits the provider's timeout and names it.
    from ract.providers import capability_probe, openai_provider

    assert "the provider's `timeout`" in section
    assert "`did not answer within N s`" in section
    busy = capability_probe.busy_route_detail(30).replace("30 s", "N s")
    assert f"`{busy}`" in section
    lost = capability_probe.no_connection_detail(30).replace("30 s", "N s")
    assert f"`{lost}`" in section
    assert "15 s" not in section
    half = openai_provider._LOOPBACK_CONNECT_TIMEOUT
    assert half == 0.5 and "within half a second" in section


def test_the_web_fetch_note_says_what_the_tool_refuses() -> None:
    paragraph = _paragraph(_quickstart(), "Fetching web pages is a tier-3 tool")
    for claim in (
        "asks before every fetch",
        "only over https",
        "only to domains a grant names",
        "with no grant it never runs",
        "headless runs and `--yolo` never fetch",
    ):
        assert claim in paragraph, claim
    code = _wrapped(
        (ROOT / "src" / "ract" / "tools" / "web_tools.py").read_text(encoding="utf-8")
    )
    # The same refusal, in the tool's own words. The behaviour itself is tested
    # where the tool runs: test_nobody_to_answer_fetches_nothing in
    # tests/security/redteam/test_web_fetch.py.
    assert "headless runs and --yolo never fetch" in code
    assert 'parts.scheme != "https"' in code
