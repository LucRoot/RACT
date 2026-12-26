"""P2: a file-lock failure is busy only when it is contention; any other error surfaces.

``lock_exclusive`` is shared by five state files. A real contention error (the
lock is held by another process) is retried, then reported as the caller's busy
error. Any other OSError (a bad descriptor, an invalid argument, a lock table
that is full) must surface with its own reason, not be reported as busy.
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

import pytest

from ract import file_lock


class Busy(Exception):
    def __init__(self, tries: int) -> None:
        super().__init__(f"busy after {tries} tries")
        self.tries = tries


@pytest.fixture
def fd(tmp_path: Path):
    handle = os.open(tmp_path / "state.lock", os.O_RDWR | os.O_CREAT)
    try:
        yield handle
    finally:
        os.close(handle)


def _always(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> list[int]:
    calls: list[int] = []

    def fail(_fd: int) -> None:
        calls.append(1)
        raise error

    monkeypatch.setattr(file_lock, "_try_lock", fail)
    return calls


def test_a_held_lock_is_busy_after_its_retries(
    fd: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _always(monkeypatch, BlockingIOError(errno.EAGAIN, "held"))
    with pytest.raises(Busy) as info:
        file_lock.lock_exclusive(fd, contended=Busy, retries=3, backoff_s=0)
    assert info.value.tries == 3
    assert len(calls) == 3


@pytest.mark.parametrize(
    "code",
    [
        pytest.param(errno.EACCES, id="EACCES"),
        pytest.param(
            getattr(errno, "EDEADLOCK", 36),
            id="EDEADLOCK",
            # msvcrt's EDEADLOCK is Windows-only; elsewhere the number is another errno.
            marks=pytest.mark.skipif(sys.platform != "win32", reason="msvcrt only"),
        ),
    ],
)
def test_a_windows_style_contention_error_is_busy(
    code: int, fd: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _always(monkeypatch, OSError(code, "locked by another process"))
    with pytest.raises(Busy):
        file_lock.lock_exclusive(fd, contended=Busy, retries=3, backoff_s=0)
    assert len(calls) == 3


def test_a_would_block_error_is_busy(fd: int, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _always(monkeypatch, OSError(errno.EWOULDBLOCK, "would block"))
    with pytest.raises(Busy):
        file_lock.lock_exclusive(fd, contended=Busy, retries=3, backoff_s=0)
    assert len(calls) == 3


def test_a_lock_table_that_is_full_surfaces_raw_and_is_not_retried(
    fd: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _always(monkeypatch, OSError(errno.ENOLCK, "No locks available"))
    with pytest.raises(OSError) as info:
        file_lock.lock_exclusive(fd, contended=Busy, retries=3, backoff_s=0)
    assert not isinstance(info.value, Busy)
    assert info.value.errno == errno.ENOLCK
    assert len(calls) == 1


def test_a_bad_descriptor_surfaces_with_its_reason_and_is_not_retried(
    fd: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _always(monkeypatch, OSError(errno.EBADF, "Bad file descriptor"))
    with pytest.raises(OSError) as info:
        file_lock.lock_exclusive(fd, contended=Busy, retries=3, backoff_s=0)
    assert not isinstance(info.value, Busy)
    assert info.value.errno == errno.EBADF
    assert len(calls) == 1


def test_an_invalid_argument_surfaces_with_its_reason(
    fd: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _always(monkeypatch, OSError(errno.EINVAL, "Invalid argument"))
    with pytest.raises(OSError) as info:
        file_lock.lock_exclusive(fd, contended=Busy, retries=3, backoff_s=0)
    assert not isinstance(info.value, Busy)
    assert info.value.errno == errno.EINVAL
    assert len(calls) == 1


def test_a_lock_that_is_taken_on_a_later_try_succeeds(
    fd: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[int] = []

    def flaky(_fd: int) -> None:
        attempts.append(1)
        if len(attempts) < 2:
            raise BlockingIOError(errno.EAGAIN, "held")

    monkeypatch.setattr(file_lock, "_try_lock", flaky)
    file_lock.lock_exclusive(fd, contended=Busy, retries=3, backoff_s=0)
    assert len(attempts) == 2
