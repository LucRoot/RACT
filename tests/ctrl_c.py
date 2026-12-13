"""Deliver a Ctrl-C to the test process without it ever escaping the test.

``_thread.interrupt_main()`` only sets a flag; the main thread raises
``KeyboardInterrupt`` at its next bytecode. On a busy machine that can be
long after the press was sent, and an interrupt that lands after the code
under test has finished is raised in pytest itself and ends the whole
shard (a ``KeyboardInterrupt`` is not a test failure to pytest).

``CtrlC`` makes the delivery bounded and local to one test:

* the pressing thread is started and tracked by the guard, so the guard
  can wait for it to finish (every press has been sent) before the test
  moves on;
* after the last press the guard drains the main thread for a moment so a
  flag still pending is raised *here*, inside the guard, where it is
  caught;
* a ``KeyboardInterrupt`` that escapes the guarded call, or one that
  arrives after the code under test has returned, fails that one test
  with a plain message instead of ending the shard.

It never changes what the product does with the interrupt; the test still
asserts on that. Waits are event based with generous upper limits, so a
slow machine only makes a test slower, not wrong.
"""

from __future__ import annotations

import _thread
import threading
import time
from collections.abc import Callable
from types import TracebackType


class CtrlC:
    """Context manager around the call that is expected to be interrupted."""

    def __init__(self, join_timeout: float = 120.0) -> None:
        self.presses = 0
        self._join_timeout = join_timeout
        self._threads: list[threading.Thread] = []
        self._errors: list[BaseException] = []

    def press(self) -> None:
        """One Ctrl-C into the main thread (call from the pressing thread)."""
        self.presses += 1
        _thread.interrupt_main()

    def start(self, presser: Callable[[], None]) -> None:
        """Run ``presser`` in a thread the guard waits for before it closes."""

        def run() -> None:
            try:
                presser()
            except BaseException as exc:  # noqa: BLE001 -- reported at close
                self._errors.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        self._threads.append(thread)
        thread.start()

    def __enter__(self) -> "CtrlC":
        return self

    def _settle(self) -> int:
        """Wait for the pressers, then let any pending interrupt fire here."""
        stray = 0
        deadline = time.monotonic() + self._join_timeout
        for thread in self._threads:
            while thread.is_alive() and time.monotonic() < deadline:
                try:
                    thread.join(0.05)
                except KeyboardInterrupt:
                    stray += 1
        # interrupt_main has returned for every press by now; a flag still
        # pending is raised at the next bytecode, so give it that chance.
        for _ in range(20):
            try:
                time.sleep(0.01)
            except KeyboardInterrupt:
                stray += 1
        return stray

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        escaped = exc_type is not None and issubclass(exc_type, KeyboardInterrupt)
        stray = self._settle()
        alive = [t for t in self._threads if t.is_alive()]
        if escaped:
            raise AssertionError(
                "a Ctrl-C escaped the call under test (it should have been handled)"
            ) from None
        if exc_type is not None:
            return False  # the test's own failure is the one to report
        if self._errors:
            raise AssertionError(f"the pressing thread failed: {self._errors[0]!r}")
        if alive:
            raise AssertionError("the pressing thread never finished")
        if stray:
            raise AssertionError(
                f"{stray} Ctrl-C landed after the call under test had returned"
            )
        return False


def wait_for(condition: Callable[[], bool], what: str, timeout: float = 60.0) -> None:
    """Poll ``condition`` until true; an upper limit, not an expectation."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.01)
