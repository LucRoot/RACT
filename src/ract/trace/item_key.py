"""The key for the message digests of ``context.assembled``.

A plain SHA-256 of a short message (the plan request, a tool result, a
reply) can be guessed offline and the guess confirmed against a trace. The
message items are therefore an HMAC-SHA256 under a key kept for each
project. The key lives where RACT keeps its other per-project keys: in the
user state folder, under ``keys/<project digest>/trace/items.key``
(:func:`ract.key_paths.repo_key_dir`), never inside the project, so a
repository, a backup of it or a model reading the tree cannot carry it
away, and no ignore rule is needed.

The recorder makes the key on first use, 32 bytes from :mod:`secrets`, with
an exclusive create; on POSIX the folder is ``0700`` and the file ``0600``.
On Windows the file has the default rights of the user state folder; no
extra access list is set. A reader only ever reads it: :func:`load` never
makes a key. Nothing here prints the key or returns it to a caller that
writes it anywhere: only digests made with it and its id leave this module.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from pathlib import Path

from ract.workspace_path import _is_link_or_junction as _is_link

ALG = "hmac-sha256/v1"
KEY_BYTES = 32
KEY_KIND = "trace"
KEY_FILE = "items.key"
_KEY_ID_LABEL = b"ract.trace.item-key-id/v1"


class ItemKeyUnavailable(Exception):
    """The item key cannot be made or read, in words (never the key itself)."""


def key_path(workspace_root: Path | str) -> Path:
    """Where the item key of the project at *workspace_root* is kept."""
    from ract.key_paths import repo_key_dir  # noqa: PLC0415

    return repo_key_dir(workspace_root, KEY_KIND) / KEY_FILE


def _read(path: Path) -> bytes:
    if _is_link(path.parent) or _is_link(path):
        raise ItemKeyUnavailable(
            "the item key or its folder is a link or junction, so it is not read"
        )
    if not path.exists():
        raise ItemKeyUnavailable(
            "no item key for this project in the user state folder"
        )
    if not path.is_file():
        raise ItemKeyUnavailable("the item key is not a regular file")
    try:
        with path.open("rb") as handle:
            data = handle.read(KEY_BYTES + 1)
    except OSError as exc:
        raise ItemKeyUnavailable(
            f"the item key could not be read ({type(exc).__name__})"
        ) from None
    if len(data) != KEY_BYTES:
        raise ItemKeyUnavailable(
            f"the item key is not {KEY_BYTES} bytes long, so it is not used"
        )
    return data


def load(workspace_root: Path | str) -> bytes:
    """The project's item key; :class:`ItemKeyUnavailable` if absent or unreadable."""
    return _read(key_path(workspace_root))


def load_or_create(workspace_root: Path | str) -> bytes:
    """The project's item key, made on first use with secure random bytes."""
    path = key_path(workspace_root)
    folder = path.parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if _is_link(folder):
            raise ItemKeyUnavailable(
                "the item key's folder is a link or junction, so no key is made"
            )
        if os.name != "nt":
            folder.chmod(0o700)
        if not path.exists() and not _is_link(path):
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            try:
                handle = os.open(path, flags, 0o600)
            except FileExistsError:
                # Another process made it first: read that one.
                return _read(path)
            try:
                os.write(handle, secrets.token_bytes(KEY_BYTES))
            finally:
                os.close(handle)
            if os.name != "nt":
                path.chmod(0o600)
    except OSError as exc:
        raise ItemKeyUnavailable(
            f"the item key could not be made ({type(exc).__name__})"
        ) from None
    return _read(path)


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
    "digest",
    "key_id",
    "key_path",
    "load",
    "load_or_create",
    "matches",
]
