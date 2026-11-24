"""`ract release create` consults a verified ship approval.

The key is `release.require_approval` in ract.yaml. It is off by
default. When it is true, `ract release create` runs the same check
as `ract ship verify --require-approval` on the newest ship report
of this repository, and refuses before any GitHub call unless an
approval of that report exists and verifies. A refusal starts no
client, opens no connection, and runs no git push or git tag.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from ract import cli
from ract import ship_report
from ract.core.keys import _default_state_dir
from ract.ship_manifest import MANIFEST_NAME

_MANIFEST = """\
gates:
  - id: workflow-pins
    phase: static
    kind: builtin
    blocking: true
"""

_GITHUB = "github:\n  owner: example\n  repo: example\n"


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every user folder points into the test's own folder."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    for name in (
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_STATE_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        folder = home / name.lower()
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _repo(tmp_path: Path, config: str) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text(config, encoding="utf-8", newline="\n")
    (root / MANIFEST_NAME).write_text(_MANIFEST, encoding="utf-8", newline="\n")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "first")
    return root


def _report(root: Path) -> Path:
    state = _default_state_dir()
    out = ship_report.report(root, state_dir=state, trust_project=True)
    assert out.returncode == 0
    assert out.report_path is not None
    return out.report_path


def _signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
    )

    import ract.policy.operator_key as operator_key

    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes_raw()
    pk = operator_key.PublicKey(key_id=operator_key.key_id(raw), public_key=raw)
    monkeypatch.setattr(operator_key, "load_public", lambda config=None: pk)
    monkeypatch.setattr(operator_key, "pinned", lambda config=None: pk)

    def unlock(passphrase: str, config: Any = None) -> Any:
        return key

    monkeypatch.setattr(operator_key, "unlock", unlock)
    monkeypatch.setattr(
        operator_key,
        "read_passphrase",
        lambda prompt="", confirm=False: "test",
    )


def _approve(root: Path, report: Path) -> dict[str, Any]:
    out = ship_report.approve(
        root,
        report,
        reason="approved for the test",
        state_dir=_default_state_dir(),
        interactive=True,
    )
    assert out.returncode == 0
    path = ship_report.approval_path(report)
    return json.loads(path.read_text(encoding="utf-8"))


class _Watch:
    """Records the GitHub client, the network client and every git run."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.client = MagicMock()
        self.client.create_release.return_value = {
            "id": 1,
            "tag_name": "v1.0.0",
            "html_url": "https://example.invalid/r/1",
        }
        self.client_cls = MagicMock(return_value=self.client)
        monkeypatch.setattr(cli, "GitHubReleaseClient", self.client_cls)
        self.network: list[str] = []

        from ract import egress_ledger

        def no_network(kind: str, **kwargs: Any) -> Any:
            self.network.append(kind)
            raise AssertionError("a network client was opened")

        monkeypatch.setattr(egress_ledger, "client", no_network)
        self.argv: list[list[str]] = []
        real_run = subprocess.run
        real_popen = subprocess.Popen

        def run(args: Any, *a: Any, **k: Any) -> Any:
            self.argv.append([str(x) for x in args])
            return real_run(args, *a, **k)

        class Popen(real_popen):  # type: ignore[misc,valid-type]
            def __init__(inner, args: Any, *a: Any, **k: Any) -> None:
                self.argv.append([str(x) for x in args])
                super().__init__(args, *a, **k)

        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr(subprocess, "Popen", Popen)

    def no_push_or_tag(self) -> None:
        for argv in self.argv:
            words = [w.lower() for w in argv]
            assert "push" not in words, argv
            assert "tag" not in words, argv


def _create() -> int:
    return cli._release_command(["create", "--tag", "v1.0.0", "--name", "One"])


def test_release_approval_is_off_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path, _GITHUB)
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == 0
    watch.client.create_release.assert_called_once()


def test_release_approval_false_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path, _GITHUB + "release:\n  require_approval: false\n")
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == 0
    watch.client.create_release.assert_called_once()


def test_release_refuses_without_a_report_when_the_key_is_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _repo(tmp_path, _GITHUB + "release:\n  require_approval: true\n")
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() != 0
    watch.client_cls.assert_not_called()
    assert watch.network == []
    watch.no_push_or_tag()
    err = " ".join(capsys.readouterr().err.split())
    assert "release refused" in err
    assert "nothing was sent" in err


def test_release_refuses_a_missing_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _repo(tmp_path, _GITHUB + "release:\n  require_approval: true\n")
    _report(root)
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_NO_APPROVAL
    watch.client_cls.assert_not_called()
    assert watch.network == []
    watch.no_push_or_tag()
    err = " ".join(capsys.readouterr().err.split())
    assert "approval is missing" in err
    assert "release refused" in err


def test_release_refuses_an_unsigned_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path, _GITHUB + "release:\n  require_approval: true\n")
    record = _approve(root, _report(root))
    assert record["signature"] == "unsigned"
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_NO_APPROVAL
    watch.client_cls.assert_not_called()


def test_release_refuses_a_report_for_another_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signing_key(monkeypatch)
    root = _repo(tmp_path, _GITHUB + "release:\n  require_approval: true\n")
    _approve(root, _report(root))
    (root / "more.txt").write_text("more", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "second")
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_FAILED
    watch.client_cls.assert_not_called()


def test_release_runs_with_a_signed_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signing_key(monkeypatch)
    root = _repo(tmp_path, _GITHUB + "release:\n  require_approval: true\n")
    record = _approve(root, _report(root))
    assert record["signature"] != "unsigned"
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == 0
    watch.client.create_release.assert_called_once()
    watch.no_push_or_tag()


@pytest.mark.parametrize(
    "value",
    ['"yes"', "1", "[true]", "null"],
)
def test_release_refuses_a_key_that_is_not_true_or_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    config = _GITHUB + f"release:\n  require_approval: {value}\n"
    root = _repo(tmp_path, config)
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == 2
    watch.client_cls.assert_not_called()
    err = " ".join(capsys.readouterr().err.split())
    assert "true or false" in err


def test_release_refuses_a_release_section_that_is_not_a_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path, _GITHUB + "release: true\n")
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == 2
    watch.client_cls.assert_not_called()


def test_release_list_is_not_gated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path, _GITHUB + "release:\n  require_approval: true\n")
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    watch.client.list_releases.return_value = []
    assert cli._release_command(["list"]) == 0
    watch.client.list_releases.assert_called_once()


@pytest.mark.parametrize("width", [40, 60, 80])
def test_the_refusal_fits_the_screen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    width: int,
) -> None:
    monkeypatch.setenv("COLUMNS", str(width))
    root = _repo(tmp_path, _GITHUB + "release:\n  require_approval: true\n")
    _report(root)
    monkeypatch.chdir(root)
    _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_NO_APPROVAL
    err = capsys.readouterr().err
    assert "release refused" in err
    for line in err.splitlines():
        assert len(line) <= width, line
