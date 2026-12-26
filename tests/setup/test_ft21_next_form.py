"""FT-21: the Next line suggests the ask command in the form that works here.

With no terminal on stdin, ``ract -p`` would read it, so the suggestion
carries --no-stdin (src/ract/headless.py, the --no-stdin flag). At a terminal
the plain form is right. The choice is made on sys.stdin.isatty().
"""

from __future__ import annotations

import sys

from ract.setup import wizard

PLAIN = 'ract -p --ask "what does this project do?"'
NO_STDIN = 'ract -p --no-stdin --ask "what does this project do?"'


def test_at_a_terminal_the_ask_form_is_plain(monkeypatch) -> None:
    monkeypatch.setattr(wizard, "_stdin_is_terminal", lambda: True)
    assert wizard._ask_form() == PLAIN


def test_without_a_terminal_the_ask_form_says_no_stdin(monkeypatch) -> None:
    monkeypatch.setattr(wizard, "_stdin_is_terminal", lambda: False)
    assert wizard._ask_form() == NO_STDIN


class _Stream:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_the_terminal_check_reads_stdin(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdin", _Stream(tty=True))
    assert wizard._stdin_is_terminal() is True
    assert wizard._ask_form() == PLAIN
    monkeypatch.setattr(sys, "stdin", _Stream(tty=False))
    assert wizard._stdin_is_terminal() is False
    assert wizard._ask_form() == NO_STDIN


def test_no_stdin_at_all_counts_as_no_terminal(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdin", None)
    assert wizard._stdin_is_terminal() is False
    assert wizard._ask_form() == NO_STDIN
