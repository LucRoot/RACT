"""A Ctrl-C reaches an open console question from every handler.

The session, the plain run and the headless run each call
``console_interrupt.cancel_open_read`` on the first press and on the hard
stop, so a stopped turn's question never stays open. Consent reads drop keys
typed before their prompt, and only when a person may answer.
"""

from __future__ import annotations

import _thread
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from ract import cli, console_interrupt, hook_system, turn_context


def _spy(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Record each cancel_open_read call (with whether the turn was cancelled)."""
    calls: list[bool] = []
    monkeypatch.setattr(
        console_interrupt,
        "cancel_open_read",
        lambda: calls.append(turn_context.cancelled()),
    )
    return calls


def test_the_plain_run_first_press_cancels_the_open_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _spy(monkeypatch)

    def work() -> str:
        _thread.interrupt_main()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if turn_context.stop_requested():
                return "stopped"
            time.sleep(0.01)
        return "no stop"

    assert cli._interruptible(work) == "stopped"
    assert len(calls) == 1


def test_the_plain_run_hard_stop_cancels_the_open_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _spy(monkeypatch)
    original = turn_context.CancelSignal.request_stop

    def request_stop(self: Any) -> None:
        original(self)
        _thread.interrupt_main()  # the second press

    monkeypatch.setattr(turn_context.CancelSignal, "request_stop", request_stop)

    def work() -> str:
        _thread.interrupt_main()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if turn_context.cancelled():
                return "cancelled"
            time.sleep(0.01)
        return "no hard stop"

    assert cli._interruptible(work) is None
    assert len(calls) == 2


class _Stream:
    def emit(self, *args: Any, **kwargs: Any) -> None:
        pass


class _Done:
    """A done event whose wait is a second Ctrl-C."""

    def wait(self, timeout: float | None = None) -> bool:
        raise KeyboardInterrupt


def test_the_headless_first_press_and_hard_stop_cancel_the_open_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    from ract import headless

    calls = _spy(monkeypatch)
    done = threading.Event()
    done.set()
    assert headless._stop_at_checkpoint(
        _Stream(), turn_context.CancelSignal(), done, threading.Event(), io.StringIO()
    )
    assert len(calls) == 1

    assert not headless._stop_at_checkpoint(
        _Stream(),
        turn_context.CancelSignal(),
        _Done(),  # type: ignore[arg-type]
        threading.Event(),
        io.StringIO(),
    )
    assert len(calls) == 3  # the first press, then the hard stop's own call


def _session(tmp_path: Path) -> Any:
    from ract.repl import ReplSession
    from tests.test_repl import _Console

    session = ReplSession(
        tmp_path / "ract.yaml",
        dispatch=lambda argv: 0,
        read_line=lambda prompt: "",
        console=_Console(),
        verbs=cli.CLI_VERBS,
    )
    session._events = _Stream()
    return session


def test_the_session_first_press_cancels_the_open_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _spy(monkeypatch)
    done = threading.Event()
    done.set()
    _session(tmp_path)._interrupt(done, turn_context.CancelSignal(), 1, 0.0, box={})
    assert len(calls) == 1


def test_the_session_hard_stop_cancels_the_open_read_after_the_cancel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[bool] = []
    cancel = turn_context.CancelSignal()
    monkeypatch.setattr(
        console_interrupt, "cancel_open_read", lambda: calls.append(cancel.is_set())
    )
    done = threading.Event()
    done.set()
    _session(tmp_path)._interrupt(done, cancel, 1, 0.0)
    assert calls == [True]  # the read wakes into a turn already marked stopped


@pytest.mark.parametrize("allowed", [True, False])
def test_read_consent_line_drops_typed_ahead_only_when_allowed(
    monkeypatch: pytest.MonkeyPatch, allowed: bool
) -> None:
    from ract import terminal_gate

    order: list[str] = []
    monkeypatch.setattr(terminal_gate, "console_read_allowed", lambda out=None: allowed)
    monkeypatch.setattr(
        console_interrupt, "read_line", lambda prompt="": order.append("read") or "y"
    )
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: order.append("drop"))
    if allowed:
        assert terminal_gate.read_consent_line("ok? ") == "y"
        assert order == ["drop", "read"]
    else:
        with pytest.raises(EOFError):
            terminal_gate.read_consent_line("ok? ")
        assert order == []


@pytest.mark.parametrize("allowed", [True, False])
def test_read_passphrase_drops_typed_ahead_only_when_allowed(
    monkeypatch: pytest.MonkeyPatch, allowed: bool
) -> None:
    from ract import terminal_gate
    from ract.policy import operator_key

    order: list[str] = []
    monkeypatch.setattr(terminal_gate, "console_read_allowed", lambda out=None: allowed)
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: order.append("drop"))
    monkeypatch.setattr(
        operator_key.getpass, "getpass", lambda prompt="": order.append("read") or "pw"
    )
    if allowed:
        assert operator_key.read_passphrase() == "pw"
        assert order == ["drop", "read"]
    else:
        with pytest.raises(operator_key.PassphraseNeedsTerminal):
            operator_key.read_passphrase()
        assert order == []


def test_setup_questions_drop_typed_ahead_before_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract.setup import wizard

    order: list[str] = []
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: order.append("drop"))
    monkeypatch.setattr(
        wizard, "read_line", lambda prompt="": order.append("read") or "n"
    )
    # The default reader every setup question uses, the guided grant's
    # "write this policy and sign it?" included.
    assert wizard.Io().ask("Let RACT run your tests? [Y/n] ") == "n"
    assert order == ["drop", "read"]
