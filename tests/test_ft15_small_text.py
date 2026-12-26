"""FT-15 small text items C8 and C10.

C8: ``ract report`` with no choice says that --last or --session is required.
C10: the doctor's provider block puts ``model:`` on its own line, so a long
URL does not push it across a line break in the middle of the word.
"""

from __future__ import annotations

from types import SimpleNamespace

from ract import cli


def test_report_with_no_choice_says_last_or_session_is_required(capsys) -> None:
    code = cli.main(["report"])
    out = capsys.readouterr().out
    assert code == 1
    assert "Give --last or --session <id>." in out


def _probe(url: str) -> SimpleNamespace:
    return SimpleNamespace(
        name="openai",
        url=url,
        model="gpt-4o-mini",
        repo_named=True,
        findings=[],
    )


def test_the_model_is_on_its_own_line_for_a_long_url(capsys) -> None:
    long_url = "https://" + "a" * 70 + ".example.com/v1"
    cli._print_provider_probe(_probe(long_url))
    lines = capsys.readouterr().out.splitlines()
    model_lines = [line for line in lines if "model:" in line]
    assert model_lines == [
        "  model: gpt-4o-mini  (named by this repository's ract.yaml)"
    ]
    assert not any(line.startswith("provider") and "model:" in line for line in lines)


def test_the_provider_block_lines_fit_in_80_columns_for_a_normal_url(capsys) -> None:
    cli._print_provider_probe(_probe("https://api.openai.com/v1"))
    lines = capsys.readouterr().out.splitlines()
    assert lines, "the provider block printed nothing"
    assert all(len(line) <= 80 for line in lines)
