"""V7-16 (spec WP8): a run checkpoint records what the run started on, and resume compares.

``ract.checkpoint/2`` adds a closed ``origin`` (RACT version, source digest,
provider, model, a digest of the provider settings without credentials, the
platform). Resuming on a different minor or major version is refused unless
the operator passes ``--accept-version-change``; a changed provider or model is
named and asked about; a platform change is a notice; a ``/1`` checkpoint
resumes with the notice that there is nothing to compare.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ract import run_checkpoint as rc
from ract.manager import Plan, Step

PLAN = Plan(
    assumption="a",
    confidence=0.9,
    steps=[
        Step(
            action="Create util", provider_hint="local", expected_artifact="src/util.py"
        )
    ],
)


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "state"
    home.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(home))


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    return root


def _origin(**changes: str) -> dict[str, str]:
    origin = {
        "ract_version": "0.7.0",
        "source_digest": "a" * 64,
        "provider": "local_http",
        "model": "small-model",
        "config_digest": "b" * 64,
        "platform": "linux python3.12",
    }
    origin.update(changes)
    return origin


def _saved(ws: Path, origin: dict[str, str]) -> dict:
    checkpoint = rc.RunCheckpoint(ws, "r1", "fix add", origin=origin)
    checkpoint.plan_ready(PLAN)
    loaded = rc.load(ws, "r1")
    assert loaded is not None
    return loaded


def test_a_new_checkpoint_is_v2_with_its_origin(state: None, ws: Path) -> None:
    loaded = _saved(ws, _origin())
    assert loaded["schema"] == "ract.checkpoint/2"
    assert loaded["origin"] == _origin()


def test_the_v2_schema_refuses_an_unknown_key(state: None, ws: Path) -> None:
    _saved(ws, _origin())
    path = rc.checkpoint_path(ws, "r1")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["origin"]["shell"] = "bash"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(rc.CheckpointRefused, match="shell"):
        rc.load(ws, "r1")


def test_the_v2_schema_refuses_a_missing_origin(state: None, ws: Path) -> None:
    _saved(ws, _origin())
    path = rc.checkpoint_path(ws, "r1")
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["origin"]
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(rc.CheckpointRefused, match="origin"):
        rc.load(ws, "r1")


def test_a_v1_checkpoint_still_resumes_with_a_notice(state: None, ws: Path) -> None:
    _saved(ws, _origin())
    path = rc.checkpoint_path(ws, "r1")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["schema"] = "ract.checkpoint/1"
    del data["origin"]
    path.write_text(json.dumps(data), encoding="utf-8")
    loaded = rc.load(ws, "r1")
    assert loaded is not None
    check = rc.resume_check(loaded, _origin(ract_version="0.9.0"))
    assert check.refusal is None and check.question is None
    assert check.notices == (
        "this run started on an older version of RACT; nothing to compare",
    )


def test_resume_refuses_a_minor_version_change_without_the_flag(
    state: None, ws: Path
) -> None:
    loaded = _saved(ws, _origin(ract_version="0.7.0"))
    refused = rc.resume_check(loaded, _origin(ract_version="0.8.0"))
    assert refused.refusal is not None
    assert "0.7.0" in refused.refusal and "0.8.0" in refused.refusal
    assert "--accept-version-change" in refused.refusal
    accepted = rc.resume_check(
        loaded, _origin(ract_version="0.8.0"), accept_version_change=True
    )
    assert accepted.refusal is None
    assert any("version change accepted" in line for line in accepted.notices)


def test_a_major_version_change_is_refused_too(state: None, ws: Path) -> None:
    loaded = _saved(ws, _origin(ract_version="0.7.0"))
    assert rc.resume_check(loaded, _origin(ract_version="1.0.0")).refusal is not None


def test_a_patch_difference_continues_with_a_notice(state: None, ws: Path) -> None:
    loaded = _saved(ws, _origin(ract_version="0.7.0"))
    check = rc.resume_check(loaded, _origin(ract_version="0.7.1"))
    assert check.refusal is None and check.question is None
    assert check.notices == ("this run started on RACT 0.7.0; resuming on 0.7.1",)


def test_resume_names_a_changed_model(state: None, ws: Path) -> None:
    loaded = _saved(ws, _origin(model="small-model"))
    check = rc.resume_check(loaded, _origin(model="other-model"))
    assert check.refusal is None
    assert check.question is not None
    assert "local_http/small-model" in check.question
    assert "local_http/other-model" in check.question
    with_flag = rc.resume_check(
        loaded, _origin(model="other-model"), accept_version_change=True
    )
    assert with_flag.question is None
    assert any("other-model" in line for line in with_flag.notices)


def test_a_platform_change_is_a_notice_only(state: None, ws: Path) -> None:
    loaded = _saved(ws, _origin())
    check = rc.resume_check(loaded, _origin(platform="win32 python3.12"))
    assert check.refusal is None and check.question is None
    assert check.notices == (
        "this run started on linux python3.12; resuming on win32 python3.12",
    )


def test_the_same_origin_resumes_with_no_notice(state: None, ws: Path) -> None:
    loaded = _saved(ws, _origin())
    assert rc.resume_check(loaded, _origin()) == rc.ResumeCheck()


def test_the_settings_digest_leaves_out_every_credential() -> None:
    with_key = {
        "name": "p",
        "model": "m",
        "api_key": "sk-test-1",
        "headers": {"Authorization": "x"},
    }
    other_key = {
        "name": "p",
        "model": "m",
        "api_key": "sk-test-2",
        "headers": {"Authorization": "y"},
    }
    assert rc.config_digest(with_key) == rc.config_digest(other_key)
    assert rc.config_digest(with_key) != rc.config_digest(
        {"name": "p", "model": "other"}
    )


def test_the_origin_text_is_capped(state: None, ws: Path) -> None:
    _saved(ws, _origin())
    path = rc.checkpoint_path(ws, "r1")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["origin"]["model"] = "m" * 300
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(rc.CheckpointRefused, match="model"):
        rc.load(ws, "r1")


def test_a_refused_resume_changes_no_file_and_not_the_checkpoint(
    state: None, ws: Path
) -> None:
    """The check runs before the interrupted step is reset: a refusal leaves everything."""
    from ract import ract_runner
    from tests.security.test_run_checkpoint import _interrupted_run

    _interrupted_run(ws)
    files = {p: p.read_bytes() for p in sorted(ws.rglob("*")) if p.is_file()}
    path = rc.checkpoint_path(ws, "r1")
    checkpoint = path.read_bytes()
    later = rc.origin_for(provider="p", model="m", provider_block={})
    later["ract_version"] = "9.9.0"

    result = ract_runner._resume_checkpoint(ws / "ract.yaml", "r1", origin=later)

    assert not isinstance(result, tuple) and result is not None
    assert "9.9.0" in (result.error or "") and "Nothing was run." in (
        result.error or ""
    )
    assert {p: p.read_bytes() for p in sorted(ws.rglob("*")) if p.is_file()} == files
    assert path.read_bytes() == checkpoint
