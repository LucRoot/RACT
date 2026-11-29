"""The key for the digests of a run's model records.

A plain SHA-256 of a short text (the plan request, a tool result, a reply,
or the whole body the internal provider sends, which is the user's last
message) can be guessed offline and the guess confirmed against a trace.
The message items of ``context.assembled``, its template and prefix
digests, and the request, body and response digests of ``model.request``
and ``model.response`` are therefore HMAC-SHA256 under a key kept for each
project.

The key lives where RACT keeps its other per-project keys: in the user
state folder, under ``keys/<project digest>/trace/items.key``. The project
digest is the one the project's trace folder is named by
(``runs/<project digest>/<run id>``), so a reader finds the key from the
trace it reads, never from the current folder. The key is never inside the
project, so a repository, a backup of it or a model reading the tree
cannot carry it away, and no ignore rule is needed.

The recorder makes the key on first use: 32 bytes from :mod:`secrets`,
written to a temporary file in the same folder, flushed to disk, then put
in place with a hard link that fails when a key is already there (or,
where a hard link fails, a rename that refuses to replace), so a key file
is either whole or absent and two creators agree on one key. On POSIX
the folder is ``0700`` and the file ``0600``; on Windows the folder is
given a protected access list that grants only the user of the current
process token, a best effort that says so on stderr when it fails. A key
folder an older build left without this protection gets it the first time
a process reads the key. A reader never makes a key. Every error names the key's path, or the trace's when
no key can be found for it; nothing here prints or returns the key to a
caller that writes it anywhere.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sys
import time
from pathlib import Path

from ract.workspace_path import _is_link_or_junction as _is_link

ALG = "hmac-sha256/v1"
KEY_BYTES = 32
KEY_KIND = "trace"
KEY_FILE = "items.key"
_KEY_ID_LABEL = b"ract.trace.item-key-id/v1"
# A reader that finds a short key waits this long, in steps, before it says so.
_SHORT_RETRIES = 10
_SHORT_WAIT_S = 0.05
_PROJECT_DIGEST = re.compile(r"[0-9a-f]{16}")


class ItemKeyUnavailable(Exception):
    """The item key cannot be made or read, in words with its path (never the key)."""


def _key_file(project_digest: str) -> Path:
    from ract.core.keys import _default_state_dir  # noqa: PLC0415

    return _default_state_dir() / "keys" / project_digest / KEY_KIND / KEY_FILE


def key_path(workspace_root: Path | str) -> Path:
    """Where the item key of the project at *workspace_root* is kept."""
    from ract.key_paths import repo_key_dir  # noqa: PLC0415

    return repo_key_dir(workspace_root, KEY_KIND) / KEY_FILE


def key_path_for_trace(events_path: Path | str) -> Path | None:
    """The item key of the project a trace is filed under; None when it is not filed.

    A trace in the user state folder is ``runs/<project digest>/<run id>/
    events.jsonl``; its key is under the same project digest. A trace
    anywhere else names no project, so no key is guessed for it.
    """
    from ract.trace.run_trace import runs_root  # noqa: PLC0415

    def same(a: Path, b: Path) -> bool:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(
            os.path.realpath(b)
        )

    path = Path(events_path)
    project = path.parent.parent
    if not _PROJECT_DIGEST.fullmatch(project.name):
        return None
    try:
        if not same(project.parent, runs_root()):
            return None
    except OSError:
        return None
    return _key_file(project.name)


def read_key(path: Path) -> bytes:
    """The key at *path*; :class:`ItemKeyUnavailable`, naming the path, if not usable.

    A key shorter than 32 bytes is read again a few times over half a
    second, in case another process is still writing an older kind of key
    file; one still short is refused with how to start a new key.
    """
    if _is_link(path.parent) or _is_link(path):
        raise ItemKeyUnavailable(
            f"the item key at {path} or its folder is a link or junction, so "
            "it is not read"
        )
    if path.parent.is_dir():
        # A folder an older build made without its protection gets it now.
        _protect_once(path.parent)
    data = b""
    for attempt in range(_SHORT_RETRIES):
        if not path.exists():
            raise ItemKeyUnavailable(f"no item key at {path}")
        if not path.is_file():
            raise ItemKeyUnavailable(f"the item key at {path} is not a regular file")
        try:
            with path.open("rb") as handle:
                data = handle.read(KEY_BYTES + 1)
        except OSError as exc:
            raise ItemKeyUnavailable(
                f"the item key at {path} could not be read ({type(exc).__name__})"
            ) from None
        if len(data) >= KEY_BYTES or attempt == _SHORT_RETRIES - 1:
            break
        time.sleep(_SHORT_WAIT_S)
    if len(data) != KEY_BYTES:
        raise ItemKeyUnavailable(
            f"the item key at {path} is {min(len(data), KEY_BYTES + 1)} bytes, "
            f"not {KEY_BYTES}, so it is not used; delete it to start a new "
            "key, and traces keyed with the old key then show unavailable"
        )
    return data


def _note(text: str) -> None:
    print(f"[item_key] {text}", file=sys.stderr, flush=True)


def _protect_windows(path: Path) -> None:
    """Give *path* a protected access list for the current token's user only.

    Best effort: a failure is said on stderr and the key is still used,
    with the rights of the user state folder.
    """
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.ConvertSidToStringSidW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.LPWSTR),
        ]
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
        ]
        advapi32.SetFileSecurityW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        token = wintypes.HANDLE()
        # TOKEN_QUERY
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)
        ):
            raise OSError(ctypes.get_last_error(), "OpenProcessToken")  # type: ignore[attr-defined]
        try:
            size = wintypes.DWORD(0)
            # TokenUser is 1; the first call only asks for the size.
            advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(
                token, 1, buffer, size, ctypes.byref(size)
            ):
                raise OSError(ctypes.get_last_error(), "GetTokenInformation")  # type: ignore[attr-defined]
            # TOKEN_USER starts with SID_AND_ATTRIBUTES, whose first field is the SID.
            sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            text = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
                raise OSError(ctypes.get_last_error(), "ConvertSidToStringSidW")  # type: ignore[attr-defined]
            user = str(text.value)
            kernel32.LocalFree(text)
        finally:
            kernel32.CloseHandle(token)
        if not re.fullmatch(r"S-1-[0-9-]+", user):
            raise OSError(0, "the token's user is not a SID")
        inherit = "OICI" if path.is_dir() else ""
        descriptor = ctypes.c_void_p()
        if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            f"D:P(A;{inherit};FA;;;{user})", 1, ctypes.byref(descriptor), None
        ):
            raise OSError(ctypes.get_last_error(), "the access list")  # type: ignore[attr-defined]
        try:
            # DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION
            if not advapi32.SetFileSecurityW(str(path), 0x80000004, descriptor):
                raise OSError(ctypes.get_last_error(), "SetFileSecurityW")  # type: ignore[attr-defined]
        finally:
            kernel32.LocalFree(descriptor)
    except Exception as exc:  # noqa: BLE001 -- best effort: any failure is a note
        _note(
            f"the access list of {path} was not limited to you "
            f"({type(exc).__name__}: {exc}); it keeps the rights of the user "
            "state folder"
        )


def _protect(path: Path) -> None:
    if os.name == "nt":
        _protect_windows(path)
    else:
        path.chmod(0o700 if path.is_dir() else 0o600)


# The key folders this process has already given their protection.
_PROTECTED: set[str] = set()


def _protect_once(folder: Path) -> None:
    """Protect a key folder an older build left unprotected, once per process.

    Best effort: on POSIX a folder that others can reach is made ``0700``;
    on Windows the protected access list is set once per process. Any
    failure is a note on stderr, and the key is still read.
    """
    name = os.path.normcase(os.path.realpath(folder))
    if name in _PROTECTED:
        return
    _PROTECTED.add(name)
    try:
        if os.name == "nt":
            _protect_windows(folder)
        elif folder.stat().st_mode & 0o077:
            folder.chmod(0o700)
    except Exception as exc:  # noqa: BLE001 -- best effort: any failure is a note
        _note(f"the key folder {folder} was not protected ({type(exc).__name__})")


def _rename_no_replace(source: Path, target: Path) -> None:
    """Move *source* to *target*; :class:`FileExistsError` when *target* is there.

    Windows' rename never replaces. On POSIX the plain rename does, so the
    C library's rename that refuses to replace is used (``renameat2`` with
    ``RENAME_NOREPLACE`` on Linux, ``renamex_np`` with ``RENAME_EXCL`` on
    macOS); where neither exists the key is not made, rather than risk two
    keys.
    """
    if os.name == "nt":
        os.rename(source, target)
        return
    import ctypes  # noqa: PLC0415
    import errno  # noqa: PLC0415

    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(target)
    if hasattr(libc, "renameat2"):
        # AT_FDCWD is -100; RENAME_NOREPLACE is 1.
        result = libc.renameat2(-100, src, -100, dst, 1)
    elif hasattr(libc, "renamex_np"):
        # RENAME_EXCL is 4.
        result = libc.renamex_np(src, dst, 4)
    else:
        raise OSError(errno.ENOSYS, "no rename here refuses to replace a file")
    if result != 0:
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise FileExistsError(code, os.strerror(code))
        raise OSError(code, os.strerror(code))


def create_key(path: Path) -> bytes:
    """The key at *path*, made on first use; whole or absent, never torn."""
    folder = path.parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if _is_link(folder):
            raise ItemKeyUnavailable(
                f"the item key's folder {folder} is a link or junction, so no "
                "key is made"
            )
        if path.exists() or _is_link(path):
            return read_key(path)
        # Before the key is written, so the key file is born under it.
        _protect(folder)
        _PROTECTED.add(os.path.normcase(os.path.realpath(folder)))
        temp = folder / f".{KEY_FILE}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        handle = os.open(temp, flags, 0o600)
        try:
            try:
                data = memoryview(secrets.token_bytes(KEY_BYTES))
                while data:
                    data = data[os.write(handle, data) :]
                os.fsync(handle)
            finally:
                os.close(handle)
            if os.name != "nt":
                temp.chmod(0o600)
            try:
                # A link never replaces: the first whole key wins.
                os.link(temp, path)
            except FileExistsError:
                pass
            except OSError:
                # No hard link here, for any reason: a rename that never
                # replaces, on every platform.
                try:
                    _rename_no_replace(temp, path)
                except FileExistsError:
                    pass
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError as exc:
                _note(f"the temporary key file {temp} was not removed ({exc})")
        if os.name != "nt":
            try:
                directory = os.open(folder, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            except OSError as exc:
                _note(f"the key folder {folder} was not flushed ({exc})")
    except OSError as exc:
        raise ItemKeyUnavailable(
            f"the item key at {path} could not be made ({type(exc).__name__})"
        ) from None
    try:
        return read_key(path)
    except OSError as exc:
        raise ItemKeyUnavailable(
            f"the item key at {path} could not be read ({type(exc).__name__})"
        ) from None


def load(workspace_root: Path | str) -> bytes:
    """The item key of the project at *workspace_root*; never made here."""
    return read_key(key_path(workspace_root))


def load_or_create(workspace_root: Path | str) -> bytes:
    """The item key of the project at *workspace_root*, made on first use."""
    return create_key(key_path(workspace_root))


def load_for_trace(events_path: Path | str) -> bytes:
    """The item key of the project a trace is filed under; never made here."""
    path = key_path_for_trace(events_path)
    if path is None:
        raise ItemKeyUnavailable(
            f"the trace {events_path} is not filed in the user state folder "
            "under a project, so the key of its project cannot be found"
        )
    return read_key(path)


def digest(key: bytes, data: bytes) -> str:
    """The keyed digest of *data*: HMAC-SHA256 under *key*, as hex."""
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def key_id(key: bytes) -> str:
    """A short id that names the key without revealing it.

    The first 16 hex characters of an HMAC of a fixed label, so a reader
    can tell that the key it holds is not the one a run used.
    """
    return hmac.new(key, _KEY_ID_LABEL, hashlib.sha256).hexdigest()[:16]


def matches(key: bytes, data: bytes, recorded: str) -> bool:
    """True when *recorded* is the keyed digest of *data* (a constant-time compare).

    *recorded* comes from a trace, so it may be any text: it is compared
    as UTF-8 bytes, which never raises.
    """
    expected = digest(key, data).encode("ascii")
    return hmac.compare_digest(expected, recorded.encode("utf-8", "replace"))


__all__ = [
    "ALG",
    "ItemKeyUnavailable",
    "create_key",
    "digest",
    "key_id",
    "key_path",
    "key_path_for_trace",
    "load",
    "load_for_trace",
    "load_or_create",
    "matches",
    "read_key",
]
