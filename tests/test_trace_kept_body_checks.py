"""Kept bodies that cannot be checked are said so, never failed or passed.

A kept body whose digest is keyed is checked under the key of the project
its trace is filed under. When that key is missing or not the run's, or
the trace was copied away from its state folder, the body is "not
checked": the replay checklist says ``unavailable`` with the reason and
``ract verify --run`` lists it under ``could not check``, so the chain's
verdict stands on its own. A body that does not match is still a failure.

The item key's folder is given its protection on first read when an older
build left it without, and a hard link that fails for any reason falls
back to an exclusive rename. Every test points every user folder at a
temporary one.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from ract.trace import sink
from ract.trace.model_record import record_request
from ract.trace.run_trace import prompts_root, run_trace
from ract.trace.writer import read_trace_document

RUN = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    state.mkdir()
    for key in (
        "LOCALAPPDATA",
        "APPDATA",
        "HOME",
        "USERPROFILE",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.setenv(key, str(state))
    sink.clear_writer()
    root = tmp_path / "repo"
    root.mkdir()
    yield root
    sink.clear_writer()


def _record(repo: Path) -> Path:
    messages = [
        {"role": "system", "content": "You plan code changes."},
        {"role": "user", "content": "yes"},
    ]
    body = json.dumps({"model": "m", "messages": messages}).encode("utf-8")
    with run_trace(repo, RUN, keep_prompts=True) as writer:
        record_request(
            provider="p", model="m", adapter="a", body=body, messages=messages
        )
        path = writer.path
    return Path(path)


def _key(trace: Path) -> Path:
    from ract.trace import item_key

    path = item_key.key_path_for_trace(trace)
    assert path is not None
    return path


def _digest_line(trace: Path):
    from ract.trace.checklist import _digest_line

    return _digest_line(trace, list(read_trace_document(trace).events))


def _tamper(trace: Path) -> None:
    [body] = list((prompts_root() / RUN).glob("*.json"))
    record = json.loads(body.read_text(encoding="utf-8"))
    record["body"] = record["body"].replace('"yes"', '"no!"')
    body.write_text(json.dumps(record), encoding="utf-8")


# -- a structured result ------------------------------------------------------


def test_kept_bodies_are_matched_mismatched_or_not_checked(repo: Path) -> None:
    from ract.trace.model_record import check_kept_bodies

    trace = _record(repo)
    clean = check_kept_bodies(trace)
    assert (clean.matched, clean.mismatched, clean.not_checked) == (1, [], [])
    _key(trace).unlink()
    missing = check_kept_bodies(trace)
    assert missing.matched == 0 and missing.mismatched == []
    assert len(missing.not_checked) == 1 and "key" in missing.not_checked[0]


# -- the checklist ---------------------------------------------------------


def test_a_missing_key_is_unavailable_in_the_checklist(repo: Path) -> None:
    trace = _record(repo)
    _key(trace).unlink()
    line = _digest_line(trace)
    assert line.result == "unavailable"
    assert "key" in line.detail
    assert "does not match" not in line.detail


def test_another_key_is_unavailable_in_the_checklist(repo: Path) -> None:
    trace = _record(repo)
    _key(trace).write_bytes(b"\x02" * 32)
    line = _digest_line(trace)
    assert line.result == "unavailable"
    assert "not the one the run used" in line.detail


def test_a_tampered_body_still_fails_the_checklist(repo: Path) -> None:
    trace = _record(repo)
    _tamper(trace)
    line = _digest_line(trace)
    assert line.result == "fail"
    assert "does not match" in line.detail


# -- ract verify --run on a copied trace ---------------------------------------


def _verify(repo: Path, runs_root: Path) -> tuple[int, dict]:
    from ract.verify_cli import verify_command

    out = io.StringIO()
    with redirect_stdout(out):
        code = verify_command(
            [
                "--run",
                RUN,
                "--repo",
                str(repo),
                "--runs-root",
                str(runs_root),
                "--json",
            ]
        )
    return code, json.loads(out.getvalue())


def test_a_copied_trace_lists_its_kept_bodies_as_not_checked(
    repo: Path, tmp_path: Path
) -> None:
    trace = _record(repo)
    copies = tmp_path / "copies"
    (copies / RUN).mkdir(parents=True)
    shutil.copy(trace, copies / RUN / "events.jsonl")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    code, report = _verify(elsewhere, copies)
    assert code == 0
    assert report["trace"].startswith("valid")
    assert "kept bodies" not in report["trace"]
    assert any("kept body" in item for item in report["could_not_check"])


def test_a_copied_trace_on_another_machine_is_not_a_failure(
    repo: Path, tmp_path: Path
) -> None:
    trace = _record(repo)
    copies = tmp_path / "copies"
    (copies / RUN).mkdir(parents=True)
    shutil.copy(trace, copies / RUN / "events.jsonl")
    # Another machine: no body store and no key.
    shutil.rmtree(prompts_root())
    _key(trace).unlink()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    code, report = _verify(elsewhere, copies)
    assert code == 0
    assert report["trace"].startswith("valid")
    assert any("kept body" in item for item in report["could_not_check"])


def test_a_tampered_body_still_fails_verify(repo: Path, tmp_path: Path) -> None:
    _record(repo)
    _tamper(repo)
    code, report = _verify(repo, tmp_path / "none")
    assert code == 1
    assert "does not match" in report["trace"]


# -- the key folder ------------------------------------------------------------


def test_a_hard_link_failure_falls_back_to_a_rename_on_posix(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.trace import item_key

    class _Posix:
        """The os module as item_key sees it on POSIX, with no hard links."""

        name = "posix"

        @staticmethod
        def link(src: object, dst: object) -> None:
            raise PermissionError(1, "hard links are not allowed here")

        def __getattr__(self, attribute: str) -> object:
            return getattr(os, attribute)

    renamed: list[Path] = []

    def no_replace(source: Path, target: Path) -> None:
        # This machine's own rename never replaces; record that it was used.
        renamed.append(target)
        os.rename(source, target)

    path = item_key.key_path(repo)
    monkeypatch.setattr(item_key, "os", _Posix())
    monkeypatch.setattr(item_key, "_protect", lambda path: None)
    monkeypatch.setattr(item_key, "_protect_once", lambda path: None, raising=False)
    monkeypatch.setattr(item_key, "_rename_no_replace", no_replace, raising=False)
    key = item_key.load_or_create(repo)
    assert renamed == [path]
    assert len(key) == 32
    assert path.read_bytes() == key
    assert not [p for p in path.parent.iterdir() if p.suffix == ".tmp"]


def test_the_fallback_rename_never_replaces_a_key(tmp_path: Path) -> None:
    from ract.trace import item_key

    target = tmp_path / "items.key"
    target.write_bytes(b"a" * 32)
    source = tmp_path / "new.tmp"
    source.write_bytes(b"b" * 32)
    with pytest.raises(FileExistsError):
        item_key._rename_no_replace(source, target)
    assert target.read_bytes() == b"a" * 32
    target.unlink()
    item_key._rename_no_replace(source, target)
    assert target.read_bytes() == b"b" * 32


@pytest.mark.skipif(sys.platform != "win32", reason="a Windows access list")
def test_any_error_setting_the_access_list_is_a_note(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import ctypes

    from ract.trace import item_key

    def broken(*args: object, **kwargs: object) -> object:
        raise RuntimeError("no security calls here")

    monkeypatch.setattr(ctypes, "WinDLL", broken)
    key = item_key.load_or_create(repo)
    assert len(key) == 32
    assert "access list" in capsys.readouterr().err


def _sddl(folder: Path) -> str:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    needed = wintypes.DWORD(0)
    advapi32.GetFileSecurityW(str(folder), 4, None, 0, ctypes.byref(needed))
    buffer = ctypes.create_string_buffer(needed.value)
    assert advapi32.GetFileSecurityW(
        str(folder), 4, buffer, needed, ctypes.byref(needed)
    )
    text = wintypes.LPWSTR()
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.c_void_p,
    ]
    assert advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        buffer, 1, 4, ctypes.byref(text), None
    )
    value = text.value or ""
    kernel32.LocalFree(text)
    return value


@pytest.mark.skipif(sys.platform != "win32", reason="a Windows access list")
def test_an_older_key_folder_is_protected_on_first_read(repo: Path) -> None:
    from ract.trace import item_key

    path = item_key.key_path(repo)
    path.parent.mkdir(parents=True)
    path.write_bytes(os.urandom(32))
    assert not _sddl(path.parent).startswith("D:P")
    item_key.load(repo)
    assert _sddl(path.parent).startswith("D:P")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_an_older_key_folder_is_made_owner_only_on_first_read(repo: Path) -> None:
    from ract.trace import item_key

    path = item_key.key_path(repo)
    path.parent.mkdir(parents=True)
    path.write_bytes(os.urandom(32))
    path.parent.chmod(0o755)
    item_key.load(repo)
    assert path.parent.stat().st_mode & 0o777 == 0o700
