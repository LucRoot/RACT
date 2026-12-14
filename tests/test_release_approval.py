"""`ract release create` consults a verified ship approval.

The key is `release.require_approval`, read from the project's
ract.yaml and from the user's own config.yaml; either one set to
true turns the check on, and it is off by default. When it is on,
`ract release create` runs the same check as `ract ship verify
--require-approval` on the newest ship report of the project whose
ract.yaml was loaded, and refuses before any GitHub call unless an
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
def _a_person_at_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Creating a release needs a person at a terminal; these tests are about
    the approval check that follows (the refusal is in tests/security)."""
    monkeypatch.setattr("ract.terminal_gate.person_at_terminal", lambda: True)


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


def _repo(tmp_path: Path, config: str, name: str = "proj") -> Path:
    root = tmp_path / name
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
        # No tag of that name on GitHub unless a test says so.
        self.client.tag_commit.return_value = None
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


# ------------------------------------------- which project is checked

_ON = _GITHUB + "release:\n  require_approval: true\n"
_OTHER_ON = "github:\n  owner: other\n  repo: other\n" + (
    "release:\n  require_approval: true\n"
)


def _create_with(config: Path) -> int:
    return cli._release_command(
        ["create", "--config", str(config), "--tag", "v1.0.0", "--name", "One"]
    )


def _head(root: Path) -> str:
    done = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def _said(capsys: pytest.CaptureFixture[str]) -> str:
    return " ".join(capsys.readouterr().err.split())


def test_another_projects_approval_does_not_release_this_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signing_key(monkeypatch)
    a = _repo(tmp_path, _ON, "a")
    _approve(a, _report(a))
    b = _repo(tmp_path, _OTHER_ON, "b")
    monkeypatch.chdir(a)
    watch = _Watch(monkeypatch)
    assert _create_with(b / "ract.yaml") != 0
    watch.client_cls.assert_not_called()


def test_the_loaded_config_names_the_project_that_is_checked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _signing_key(monkeypatch)
    a = _repo(tmp_path, _GITHUB, "a")
    _approve(a, _report(a))
    b = _repo(tmp_path, _OTHER_ON, "b")
    monkeypatch.chdir(a)
    watch = _Watch(monkeypatch)
    assert _create_with(b / "ract.yaml") == ship_report.EXIT_REFUSED
    watch.client_cls.assert_not_called()
    assert "no ship report" in _said(capsys)


def test_config_cannot_skip_a_key_that_is_on_here(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    a = _repo(tmp_path, _ON, "a")
    alt = tmp_path / "alt.yaml"
    alt.write_text(_GITHUB, encoding="utf-8")
    monkeypatch.chdir(a)
    watch = _Watch(monkeypatch)
    assert _create_with(alt) == 2
    watch.client_cls.assert_not_called()
    said = _said(capsys)
    assert "release refused" in said
    assert "--config" in said


def test_running_from_another_folder_checks_the_config_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signing_key(monkeypatch)
    a = _repo(tmp_path, _ON, "a")
    _approve(a, _report(a))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    watch = _Watch(monkeypatch)
    assert _create_with(a / "ract.yaml") == 0
    watch.client.create_release.assert_called_once()


# --------------------------------------- what the approval covers


def test_the_release_targets_the_verified_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signing_key(monkeypatch)
    root = _repo(tmp_path, _ON)
    _approve(root, _report(root))
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == 0
    kwargs = watch.client.create_release.call_args.kwargs
    assert kwargs["target_commitish"] == _head(root)


def test_the_client_sends_the_target_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import egress_ledger, github_release

    sent: list[dict[str, Any]] = []

    class Fake:
        def __enter__(self) -> "Fake":
            return self

        def __exit__(self, *exc: Any) -> None:
            return None

        def post(self, url: str, json: dict[str, Any]) -> Any:
            sent.append(json)
            response = MagicMock()
            response.status_code = 201
            response.json.return_value = {"id": 1, "tag_name": "v1"}
            return response

    monkeypatch.setattr(egress_ledger, "client", lambda kind, **k: Fake())
    client = github_release.GitHubReleaseClient("t", "o", "r")
    client.create_release("v1", "One", target_commitish="a" * 40)
    assert sent[0]["target_commitish"] == "a" * 40


def test_a_dirty_tree_after_the_approval_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _signing_key(monkeypatch)
    root = _repo(tmp_path, _ON)
    _approve(root, _report(root))
    (root / "dist.bin").write_text("built later", encoding="utf-8")
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_FAILED
    watch.client_cls.assert_not_called()
    assert "not clean" in _said(capsys)


def test_a_tree_changed_during_the_check_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ract.ship_cli as ship_cli

    _signing_key(monkeypatch)
    root = _repo(tmp_path, _ON)
    _approve(root, _report(root))
    monkeypatch.chdir(root)
    real = ship_cli.ship_command

    def then_dirty(argv: list[str], **kwargs: Any) -> int:
        code = real(argv, **kwargs)
        (root / "late.txt").write_text("late", encoding="utf-8")
        return code

    monkeypatch.setattr(ship_cli, "ship_command", then_dirty)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_FAILED
    watch.client.create_release.assert_not_called()


# ----------------------------------------------------- the user layer


def _user_config(text: str) -> None:
    from ract.policy import config_dir

    folder = config_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.yaml").write_text(text, encoding="utf-8")


def test_user_on_and_project_missing_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _user_config("release:\n  require_approval: true\n")
    root = _repo(tmp_path, _GITHUB)
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_REFUSED
    watch.client_cls.assert_not_called()


def test_user_on_and_project_false_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _user_config("release:\n  require_approval: true\n")
    root = _repo(tmp_path, _GITHUB + "release:\n  require_approval: false\n")
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_REFUSED
    watch.client_cls.assert_not_called()


def test_user_off_and_project_on_is_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _user_config("release:\n  require_approval: false\n")
    root = _repo(tmp_path, _ON)
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_REFUSED
    watch.client_cls.assert_not_called()
    assert "no ship report" in _said(capsys)


def test_a_bad_user_value_refuses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _user_config('release:\n  require_approval: "yes"\n')
    root = _repo(tmp_path, _GITHUB)
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == 2
    watch.client_cls.assert_not_called()
    assert "true or false" in _said(capsys)


def test_the_user_layer_accepts_the_release_entry() -> None:
    from ract.policy.layers import parse_user_rules

    good = parse_user_rules({"release": {"require_approval": True}})
    assert good.refusal == ""
    bad = parse_user_rules({"release": {"require_approval": "yes"}})
    assert bad.refusal


# ------------------------------------------- refusals by their cause


def test_a_verify_that_raises_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _repo(tmp_path, _ON)
    _report(root)
    monkeypatch.chdir(root)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(ship_report, "verify", boom)
    watch = _Watch(monkeypatch)
    assert _create() == 2
    watch.client_cls.assert_not_called()
    assert (
        "release refused: the approval could not be checked: boom; "
        "nothing was sent." in _said(capsys)
    )


def test_an_unknown_verify_code_is_refused_with_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ract.ship_cli as ship_cli

    root = _repo(tmp_path, _ON)
    monkeypatch.chdir(root)
    monkeypatch.setattr(ship_cli, "ship_command", lambda argv, **k: -7)
    watch = _Watch(monkeypatch)
    assert _create() == 2
    watch.client_cls.assert_not_called()


def test_a_changed_report_is_refused_as_changed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _signing_key(monkeypatch)
    root = _repo(tmp_path, _ON)
    path = _report(root)
    _approve(root, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["ract_version"] = "changed"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_FAILED
    watch.client_cls.assert_not_called()
    assert "stale, changed or made from a dirty tree" in _said(capsys)


def test_a_report_from_a_dirty_tree_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _repo(tmp_path, _ON)
    (root / "ract.ship.yaml").write_text(
        _MANIFEST + "# edited\n", encoding="utf-8", newline="\n"
    )
    _report(root)
    _git(root, "checkout", "--", "ract.ship.yaml")
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_FAILED
    watch.client_cls.assert_not_called()
    assert "stale, changed or made from a dirty tree" in _said(capsys)


def test_a_blocking_gate_that_did_not_pass_is_named_as_the_cause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _repo(tmp_path, _ON)
    path = _report(root)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["gates"][0]["word"] = "fail"
    data["report_digest"] = ship_report._report_digest(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_FAILED
    watch.client_cls.assert_not_called()
    said = " ".join(_said(capsys).split())
    assert "release refused" in said
    assert "a blocking gate that did not pass" in said.split("release refused")[-1]
    assert "stale, changed or made from a dirty tree" not in said


def test_a_missing_approval_is_named(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _repo(tmp_path, _ON)
    _report(root)
    monkeypatch.chdir(root)
    _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_NO_APPROVAL
    assert "no signed approval that verifies" in _said(capsys)


def test_the_refusal_is_plain_under_no_color(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    root = _repo(tmp_path, _ON)
    monkeypatch.chdir(root)
    _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_REFUSED
    err = capsys.readouterr().err
    assert "\x1b" not in err
    assert "no ship report" in " ".join(err.split())


# ------------------------------------------------- an existing tag


def _approved_with_old_tag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """An approved second commit, with v1.0.0 already on the first."""
    _signing_key(monkeypatch)
    root = _repo(tmp_path, _ON)
    _git(root, "tag", "v1.0.0")
    (root / "more.txt").write_text("more", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "second")
    _approve(root, _report(root))
    return root


def test_a_local_tag_on_another_commit_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _approved_with_old_tag(tmp_path, monkeypatch)
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_FAILED
    watch.client.create_release.assert_not_called()
    assert "already names another commit" in _said(capsys)


def test_a_github_tag_on_another_commit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signing_key(monkeypatch)
    root = _repo(tmp_path, _ON)
    _approve(root, _report(root))
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    watch.client.tag_commit.return_value = "b" * 40
    assert _create() == ship_report.EXIT_FAILED
    watch.client.tag_commit.assert_called_once_with("v1.0.0")
    watch.client.create_release.assert_not_called()


def test_a_github_tag_on_the_checked_commit_is_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _signing_key(monkeypatch)
    root = _repo(tmp_path, _ON)
    _approve(root, _report(root))
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    watch.client.tag_commit.return_value = _head(root)
    assert _create() == 0
    watch.client.tag_commit.assert_called_once_with("v1.0.0")
    watch.client.create_release.assert_called_once()


def test_a_failed_tag_read_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ract.github_release import GitHubReleaseError

    _signing_key(monkeypatch)
    root = _repo(tmp_path, _ON)
    _approve(root, _report(root))
    monkeypatch.chdir(root)
    watch = _Watch(monkeypatch)
    watch.client.tag_commit.side_effect = GitHubReleaseError("down", 500)
    assert _create() == 2
    watch.client.create_release.assert_not_called()
    assert "the tag could not be checked" in _said(capsys)


def test_the_existing_tag_refusal_is_plain_under_no_color(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    root = _approved_with_old_tag(tmp_path, monkeypatch)
    monkeypatch.chdir(root)
    _Watch(monkeypatch)
    assert _create() == ship_report.EXIT_FAILED
    err = capsys.readouterr().err
    assert "\x1b" not in err
    assert "already names another commit" in " ".join(err.split())


class _Reply:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self) -> Any:
        return self._body


def _fake_github(
    monkeypatch: pytest.MonkeyPatch, replies: dict[str, _Reply]
) -> list[str]:
    from ract import egress_ledger

    asked: list[str] = []

    class Fake:
        def __enter__(self) -> "Fake":
            return self

        def __exit__(self, *exc: Any) -> None:
            return None

        def get(self, url: str) -> _Reply:
            asked.append(url)
            for tail, reply in replies.items():
                if url.endswith(tail):
                    return reply
            return _Reply(404, {})

    monkeypatch.setattr(egress_ledger, "client", lambda kind, **k: Fake())
    return asked


def test_the_client_reads_a_lightweight_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract.github_release import GitHubReleaseClient

    body = {"object": {"type": "commit", "sha": "c" * 40}}
    asked = _fake_github(monkeypatch, {"/git/ref/tags/v1": _Reply(200, body)})
    assert GitHubReleaseClient("t", "o", "r").tag_commit("v1") == "c" * 40
    assert len(asked) == 1


def test_the_client_follows_an_annotated_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract.github_release import GitHubReleaseClient

    ref = {"object": {"type": "tag", "sha": "d" * 40}}
    tag = {"object": {"type": "commit", "sha": "e" * 40}}
    _fake_github(
        monkeypatch,
        {
            "/git/ref/tags/v1": _Reply(200, ref),
            "/git/tags/" + "d" * 40: _Reply(200, tag),
        },
    )
    assert GitHubReleaseClient("t", "o", "r").tag_commit("v1") == "e" * 40


def test_the_client_says_none_for_a_missing_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract.github_release import GitHubReleaseClient

    _fake_github(monkeypatch, {})
    assert GitHubReleaseClient("t", "o", "r").tag_commit("v1") is None


@pytest.mark.parametrize(
    "reply",
    [
        _Reply(500, {"message": "down"}),
        _Reply(200, {"object": "not a mapping"}),
        _Reply(200, [{"ref": "refs/tags/v1x"}]),
    ],
)
def test_the_client_refuses_a_tag_read_it_cannot_trust(
    monkeypatch: pytest.MonkeyPatch, reply: _Reply
) -> None:
    from ract.github_release import GitHubReleaseClient, GitHubReleaseError

    _fake_github(monkeypatch, {"/git/ref/tags/v1": reply})
    with pytest.raises(GitHubReleaseError):
        GitHubReleaseClient("t", "o", "r").tag_commit("v1")
