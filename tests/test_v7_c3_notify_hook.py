"""Notify hooks: a hook whose ``on`` key names an event.

Such a hook is an observer. It is loaded through ``HookManager._load_hooks``
(a linked hooks folder is not read, a hook that declares no permissions is
not run), runs through the same environment path as every hook, receives
only a kind, a step and a session id (no content), is stopped after the
observer timeout, has its output redacted, and cannot block or approve
anything. A timeout or a command that cannot start is kept in its result
and never raised.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from ract import hook_system, notify_hook
from ract.hook_system import (
    BLOCKING_PHASES,
    NOTIFY,
    OBSERVER_PHASES,
    PHASES,
    HookFileRefused,
    read_hook_file,
)

EVENT = "approval.requested"
DECLARED = {"env": [], "executes": True}


def _write(folder: Path, name: str, command: list[str], **extra: Any) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    hook: dict[str, Any] = {
        "phase": "notify",
        "name": name,
        "command": command,
        "on": EVENT,
        "permissions": DECLARED,
    }
    hook.update(extra)
    hook = {k: v for k, v in hook.items() if v is not None}
    path = folder / f"notify_{name}.json"
    path.write_text(json.dumps(hook), encoding="utf-8")
    return path


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _marker(path: Path) -> list[str]:
    return _py(f"open({str(path)!r}, 'w').write('ran')")


def _notify(folder: Path, **extra: Any) -> list[dict[str, Any]]:
    return notify_hook.notify(
        folder, EVENT, kind="plan", step=2, session_id="s1", **extra
    )


def test_notify_is_an_observer_phase_in_the_phase_model() -> None:
    assert NOTIFY in PHASES
    assert NOTIFY in OBSERVER_PHASES
    assert NOTIFY not in BLOCKING_PHASES


def test_a_notify_hook_receives_kind_step_and_session_only(tmp_path: Path) -> None:
    out = tmp_path / "seen.json"
    code = (
        "import json, os\n"
        "keys = {k: v for k, v in os.environ.items() if k.startswith('RACT_')}\n"
        f"open({str(out)!r}, 'w', encoding='utf-8').write(json.dumps(keys))\n"
    )
    _write(tmp_path / "hooks", "bell", _py(code))
    results = _notify(tmp_path / "hooks", content="SECRET TEXT")
    assert [r["returncode"] for r in results] == [0], results
    seen = json.loads(out.read_text(encoding="utf-8"))
    # The run marker is added last, so a hook is never taken for a person.
    assert seen.pop("RACT_RUN_ID")
    assert seen == {"RACT_KIND": "plan", "RACT_STEP": "2", "RACT_SESSION_ID": "s1"}
    assert "SECRET" not in json.dumps(results)


def test_a_notify_hook_gets_only_the_declared_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOTIFY_TEST_SECRET", "hidden-value")
    monkeypatch.setenv("NOTIFY_TEST_SHOWN", "shown-value")
    out = tmp_path / "env.json"
    code = (
        "import json, os\n"
        f"open({str(out)!r}, 'w').write(json.dumps(dict(os.environ)))\n"
    )
    declared = {"env": ["NOTIFY_TEST_SHOWN"], "executes": True}
    _write(tmp_path / "hooks", "envs", _py(code), permissions=declared)
    _notify(tmp_path / "hooks")
    seen = json.loads(out.read_text(encoding="utf-8"))
    assert seen.get("NOTIFY_TEST_SHOWN") == "shown-value"
    assert "NOTIFY_TEST_SECRET" not in seen


def test_only_hooks_that_name_the_event_run(tmp_path: Path) -> None:
    out = tmp_path / "ran.txt"
    _write(tmp_path / "hooks", "other", _marker(out), on="plan.proposed")
    assert _notify(tmp_path / "hooks") == []
    assert not out.exists()


def test_a_notify_hook_that_asks_to_block_is_refused(tmp_path: Path) -> None:
    out = tmp_path / "ran.txt"
    path = _write(tmp_path / "hooks", "gate", _marker(out), can_block=True)
    with pytest.raises(HookFileRefused, match="observer"):
        read_hook_file(path, NOTIFY)
    results = _notify(tmp_path / "hooks")
    assert [r["returncode"] for r in results] == [-2]
    assert "decision" not in results[0] and not results[0].get("can_block")
    assert not out.exists()


def test_a_notify_hook_with_no_permissions_is_not_run(tmp_path: Path) -> None:
    out = tmp_path / "ran.txt"
    _write(tmp_path / "hooks", "bare", _marker(out), permissions=None)
    results = _notify(tmp_path / "hooks")
    assert [r["returncode"] for r in results] == [-2]
    assert "declares no permissions" in results[0]["stderr"]
    assert not out.exists()


def test_a_notify_hook_must_name_a_plain_event(tmp_path: Path) -> None:
    for bad in (None, "", "Approval Requested", "a..b", 3, EVENT + "\n"):
        path = _write(tmp_path / "hooks", "odd", _py("pass"), on=bad)
        with pytest.raises(HookFileRefused, match="names its event"):
            read_hook_file(path, NOTIFY)


def test_only_a_notify_hook_has_an_on_key(tmp_path: Path) -> None:
    folder = tmp_path / "hooks"
    folder.mkdir()
    path = folder / "post_watch.json"
    path.write_text(
        json.dumps(
            {
                "phase": "post",
                "name": "watch",
                "command": _py("pass"),
                "on": EVENT,
                "permissions": DECLARED,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(HookFileRefused, match="only a notify hook"):
        read_hook_file(path, "post")


def _link_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            pytest.skip("links cannot be made here")


def test_a_linked_hooks_folder_is_not_read(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    out = tmp_path / "ran.txt"
    _write(real, "bell", _marker(out))
    (tmp_path / "project").mkdir()
    link = tmp_path / "project" / "hooks"
    _link_or_skip(link, real)
    results = _notify(link)
    assert [r["returncode"] for r in results] == [-2]
    assert "link" in results[0]["stderr"]
    assert not out.exists()


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows link")
def test_a_dangling_junction_hooks_folder_is_reported(tmp_path: Path) -> None:
    import _winapi

    real = tmp_path / "elsewhere"
    real.mkdir()
    (tmp_path / "project").mkdir()
    link = tmp_path / "project" / "hooks"
    _winapi.CreateJunction(str(real), str(link))
    real.rmdir()
    results = _notify(link)
    assert [r["returncode"] for r in results] == [-2]
    assert "link" in results[0]["stderr"]


def test_a_missing_hooks_folder_runs_nothing_and_is_not_made(tmp_path: Path) -> None:
    folder = tmp_path / "no-hooks"
    assert _notify(folder) == []
    assert not folder.exists()


def test_a_slow_hook_is_stopped_at_the_observer_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook_system, "OBSERVER_TIMEOUT_SECONDS", 0.5)
    _write(tmp_path / "hooks", "slow", _py("import time; time.sleep(30)"))
    results = _notify(tmp_path / "hooks")
    assert [r["returncode"] for r in results] == [-1]
    assert "timed out" in results[0]["failure"]


def test_a_hook_that_cannot_start_is_recorded_not_raised(tmp_path: Path) -> None:
    missing = str(tmp_path / "no-such-program")
    _write(tmp_path / "hooks", "gone", [missing])
    results = _notify(tmp_path / "hooks")
    assert len(results) == 1 and results[0]["returncode"] in (126, 127)
    assert results[0]["failure"]


def test_an_oserror_while_running_is_recorded_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError("the pipe broke")

    monkeypatch.setattr(hook_system, "_run_bounded", broken)
    _write(tmp_path / "hooks", "pipe", _py("pass"))
    results = _notify(tmp_path / "hooks")
    assert [r["returncode"] for r in results] == [126]
    assert "the pipe broke" in results[0]["stderr"]
    assert results[0]["failure"]


def test_the_output_is_redacted(tmp_path: Path) -> None:
    key = "sk-" + "a" * 48
    _write(tmp_path / "hooks", "loud", _py(f"print({key!r})"))
    results = _notify(tmp_path / "hooks")
    assert results[0]["returncode"] == 0
    assert "sk-aaaa" not in results[0]["stdout"]


def test_the_notify_module_has_no_network_client() -> None:
    text = Path(notify_hook.__file__).read_text(encoding="utf-8")
    for name in ("urllib", "http.client", "requests", "socket", "httpx"):
        assert name not in text
