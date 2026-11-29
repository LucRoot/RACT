"""The request context leaves out git-ignored files and every secret-shaped name.

The context is put in front of the model, which may be a cloud provider. A
git-ignored file (build output, local config) and a credentials file under a
name the old rule missed (credentials.json, api_key.txt, id_rsa.txt,
.aws/credentials) were sent. Ordinary source, a file named secrets.py among it,
still is. A project kept under a folder whose name is an ignored folder
(_BUILD, .venv, node_modules) or src keeps its context and its ranking.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ract import harness
from ract.harness import _context_relevance, _curate_context
from ract.workspace_path import is_secret_shaped

SECRET_FILES = (
    "credentials.json",
    "api_key.txt",
    "id_rsa.txt",
    ".aws/credentials",
    "config/service_api_key.json",
    "credentials.yml",
    "credentials.yaml",
    "credentials.txt",
    "config/credentials.yml",
    "token.json",
    "token.txt",
    "client_secret.json",
    "client_secret_1234.apps.json",
    "service-account.json",
    "sa-key.json",
    "keyfile.json",
    "api-key.txt",
    "API-KEY.json",
    "api_keys.json",
    "api_token.txt",
    "auth_token.json",
    "refresh_token.json",
    "bearer_token.txt",
    "openai_key.txt",
    "secret.json",
    ".secrets.json",
    "settings.secret.json",
    "secrets/prod.json",
    "auth.json",
    "password.txt",
    "passwords.json",
    "aws_credentials.txt",
    "db_password.txt",
    "db-passwords.json",
    "secrets.prod.json",
    "secrets-dev.yaml",
    "secrets_old.json",
    "credentials.prod.json",
    "credentials-dev.json",
    "credentials_backup.yaml",
    "my-firebase-adminsdk-abc12.json",
    "gcpserviceaccount.json",
    "kubeconfig.yaml",
    "clusters/prod.kubeconfig",
    "local.settings.json",
    "id_ed25519_sk.txt",
    "key.json",
    "user_accessKeys.csv",
    "credentials.csv",
    "access_keys.json",
    "my-api-keys.yaml",
    "gh_bot_token.json",
    "google_id_token.json",
    "access-token.yaml",
    "auth.yaml",
    "token.yaml",
    "deploy_token.env",
    "openai-key.txt",
    "secrets/schema.json",
)
# Source, prose and ordinary data files whose names look like a secret file:
# they are sent. A data file in a folder named secrets (secrets/schema.json
# above) is presumed secret; source and prose there are not.
LOOK_ALIKES = (
    "data/sort_key.json",
    "data/primary-key.json",
    "data/foreign_key.yaml",
    "data/cache_key.json",
    "data/public_key.json",
    "data/public_key.txt",
    "data/public-key.env",
    "data/translation_keys.json",
    "data/design_token.json",
    "data/max_token.json",
    "src/identity.py",
    "src/secrets/README.md",
    "src/secrets.py",
    "src/api_key.py",
    "src/token.py",
    "src/credentials.py",
    "src/auth.py",
    "src/password.py",
    "src/keyfile.py",
    "src/service_account.py",
    "schemas/service_account_schema.json",
    "src/secrets/__init__.py",
    "docs/access_token.md",
    "docs/credentials.md",
    "docs/api_keys.md",
)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, env=env
    )


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _project(root: Path) -> None:
    _write(root, "src/app.py", "APP_SOURCE = 1\n")
    _write(root, "src/secrets.py", "SECRETS_MODULE = 'reads env'\n")
    _write(root, "README.md", "README_BODY\n")
    for rel in SECRET_FILES:
        _write(root, rel, f"SECRET_VALUE_{rel}\n")


@pytest.mark.parametrize("rel", SECRET_FILES)
def test_each_probe_name_is_named_by_the_snapshot_rule(rel: str) -> None:
    from ract.tree_snapshot import is_secret_path

    assert is_secret_path(rel)


@pytest.mark.parametrize("rel", LOOK_ALIKES)
def test_each_look_alike_is_not_named_by_the_snapshot_rule(rel: str) -> None:
    from ract.tree_snapshot import is_secret_path

    assert not is_secret_path(rel)


def test_look_alike_source_files_are_sent(tmp_path: Path) -> None:
    _project(tmp_path)
    for rel in LOOK_ALIKES:
        _write(tmp_path, rel, f"LOOK_ALIKE_{rel}\n")
    context = _curate_context(tmp_path, "update the app", 1_000_000)
    for rel in LOOK_ALIKES:
        # A .env suffix is not one the context reads at all.
        if Path(rel).suffix in harness._CONTEXT_SUFFIXES:
            assert f"LOOK_ALIKE_{rel}" in context, rel
    assert "SECRET_VALUE" not in context


def test_secret_shaped_names_are_never_in_the_context(tmp_path: Path) -> None:
    _project(tmp_path)
    context = _curate_context(tmp_path, "update the app", 100_000)
    assert "APP_SOURCE" in context
    assert "SECRETS_MODULE" in context
    assert "README_BODY" in context
    assert "SECRET_VALUE" not in context


def test_git_ignored_files_are_never_in_the_context(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert _git(repo, "init", "-q").returncode == 0
    _project(repo)
    _write(repo, ".gitignore", "local_settings.json\nout/\n")
    _write(repo, "local_settings.json", '{"IGNORED_LOCAL": 1}\n')
    _write(repo, "out/build.txt", "IGNORED_BUILD\n")
    _write(repo, "notes.md", "UNTRACKED_NOTES\n")
    context = _curate_context(repo, "update the app", 100_000)
    assert "APP_SOURCE" in context
    assert "SECRETS_MODULE" in context
    assert "UNTRACKED_NOTES" in context
    assert "IGNORED_LOCAL" not in context
    assert "IGNORED_BUILD" not in context
    assert "SECRET_VALUE" not in context


def test_a_tracked_secret_is_still_left_out(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert _git(repo, "init", "-q").returncode == 0
    _project(repo)
    assert _git(repo, "add", "-A", "--force").returncode == 0
    context = _curate_context(repo, "update the app", 100_000)
    assert "APP_SOURCE" in context
    assert "SECRET_VALUE" not in context


def test_git_failing_in_a_repository_walks_with_the_rules_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract import tree_snapshot

    repo = tmp_path / "repo"
    repo.mkdir()
    assert _git(repo, "init", "-q").returncode == 0
    _project(repo)
    _write(repo, "node_modules/pkg/index.json", '{"NODE_MODULES": 1}\n')

    calls: list[Path] = []

    def broken(root: Path, **_kwargs: object) -> None:
        calls.append(root)
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(tree_snapshot, "_git_listing", broken)
    monkeypatch.setattr(tree_snapshot, "_GIT_TIMED_OUT", set())
    monkeypatch.setattr(harness, "_GIT_LIST_NOTED", set())
    first = _curate_context(repo, "update the app", 100_000)
    second = _curate_context(repo, "update the app", 100_000)
    assert first == second
    # A timeout is remembered for the project: the second request walks at once.
    assert len(calls) == 1
    assert "APP_SOURCE" in first
    assert "SECRET_VALUE" not in first
    assert "NODE_MODULES" not in first
    out = capsys.readouterr().out
    assert out.count(".gitignore is not applied") == 1


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_links_out_of_the_project_are_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _write(outside, "leak.py", "OUTSIDE_FILE = 1\n")
    project = tmp_path / "project"
    _write(project, "app.py", "APP_SOURCE = 1\n")
    (project / "linked").symlink_to(outside, target_is_directory=True)
    (project / "leak.py").symlink_to(outside / "leak.py")
    context = _curate_context(project, "update the app", 100_000)
    assert "APP_SOURCE" in context
    assert "OUTSIDE_FILE" not in context


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows folder link")
def test_a_junction_out_of_the_project_is_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _write(outside, "leak.py", "OUTSIDE_FILE = 1\n")
    project = tmp_path / "project"
    _write(project, "app.py", "APP_SOURCE = 1\n")
    made = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(project / "linked"), str(outside)],
        capture_output=True,
        text=True,
    )
    assert made.returncode == 0, made.stderr
    context = _curate_context(project, "update the app", 100_000)
    assert "APP_SOURCE" in context
    assert "OUTSIDE_FILE" not in context


@pytest.mark.parametrize("parent", ["_BUILD", ".venv", "node_modules", "src"])
def test_a_project_under_an_ignored_folder_name_keeps_its_context(
    tmp_path: Path, parent: str
) -> None:
    project = tmp_path / parent / "project"
    _write(project, "notes.md", "TOP_NOTES\n")
    _write(project, "src/widget.txt", "SRC_TEXT\n")
    _write(project, "lib/helper.py", "HELPER = 1\n")
    _write(project, "node_modules/pkg/index.json", '{"NODE_MODULES": 1}\n')
    context = _curate_context(project, "update the thing", 100_000)
    assert "TOP_NOTES" in context
    assert "HELPER" in context
    assert "NODE_MODULES" not in context
    # The ranking reads the path inside the project: only src/widget.txt is
    # code under src, so it comes before the other files.
    assert context.index("SRC_TEXT") < context.index("TOP_NOTES")
    assert context.index("SRC_TEXT") < context.index("HELPER")


def test_relevance_reads_the_path_inside_the_project(tmp_path: Path) -> None:
    project = tmp_path / "src" / "tests" / "project"
    inside = _context_relevance(project / "notes.md", "intent", project)
    assert inside == 0.0
    assert _context_relevance(project / "src" / "a.md", "intent", project) == 0.25


@pytest.mark.parametrize(
    "name",
    [
        "api_key.txt",
        "API_KEY.TXT",
        "openai_api_key.json",
        "apikey.yaml",
        "secret_key.txt",
        "private_key.yml",
        "access_token.txt",
        "github_access_token.env",
    ],
)
def test_key_and_token_text_files_are_secret_shaped(name: str) -> None:
    assert is_secret_shaped(name)


@pytest.mark.parametrize(
    "name", ["api_key.py", "secrets.py", "access_token.md", "app.py"]
)
def test_source_and_doc_names_stay_plain(name: str) -> None:
    assert not is_secret_shaped(name)


def test_a_project_the_enclosing_repository_ignores_says_so_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = tmp_path / "parent"
    parent.mkdir()
    assert _git(parent, "init", "-q").returncode == 0
    _write(parent, ".gitignore", "scratch/\n")
    project = parent / "scratch" / "project"
    _write(project, "app.py", "APP_SOURCE = 1\n")
    monkeypatch.setattr(harness, "_GIT_LIST_NOTED", set())
    assert _curate_context(project, "update the app", 100_000) == ""
    assert _curate_context(project, "update the app", 100_000) == ""
    out = capsys.readouterr().out
    note = (
        "the project folder is ignored by the enclosing git repository; "
        "no file is sent as context"
    )
    assert out.count(note) == 1


def test_a_project_in_a_subfolder_of_a_repository_gets_its_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = tmp_path / "parent"
    parent.mkdir()
    assert _git(parent, "init", "-q").returncode == 0
    _write(parent, "outside.py", "OUTSIDE_PROJECT = 1\n")
    project = parent / "sub"
    _write(project, "app.py", "APP_SOURCE = 1\n")
    context = _curate_context(project, "update the app", 100_000)
    assert "APP_SOURCE" in context
    assert "OUTSIDE_PROJECT" not in context
    assert "ignored by the enclosing" not in capsys.readouterr().out


@pytest.mark.parametrize("folder", ["_build", "Node_Modules", ".VENV", "__PYCACHE__"])
def test_ignored_folders_match_in_any_letter_case(tmp_path: Path, folder: str) -> None:
    _write(tmp_path, "app.py", "APP_SOURCE = 1\n")
    _write(tmp_path, f"{folder}/inner.py", "INNER_IGNORED = 1\n")
    context = _curate_context(tmp_path, "update the app", 100_000)
    assert "APP_SOURCE" in context
    assert "INNER_IGNORED" not in context


@pytest.mark.parametrize("parent", ["_build", "NODE_MODULES"])
def test_a_project_under_an_ignored_name_in_another_case_keeps_its_context(
    tmp_path: Path, parent: str
) -> None:
    project = tmp_path / parent / "project"
    _write(project, "app.py", "APP_SOURCE = 1\n")
    assert "APP_SOURCE" in _curate_context(project, "update the app", 100_000)


@pytest.mark.skipif(os.name != "nt", reason="8.3 short names are a Windows alias")
def test_a_short_name_shaped_part_is_refused_on_windows(tmp_path: Path) -> None:
    _write(tmp_path, "app.py", "APP_SOURCE = 1\n")
    _write(tmp_path, "ABCDEF~1.TXT", "SHORT_NAME_FILE\n")
    _write(tmp_path, "PROGRA~1/inner.py", "SHORT_NAME_FOLDER = 1\n")
    context = _curate_context(tmp_path, "update the app", 100_000)
    assert "APP_SOURCE" in context
    assert "SHORT_NAME_FILE" not in context
    assert "SHORT_NAME_FOLDER" not in context


def test_a_file_changed_after_listing_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listed file whose identity differs when it is opened (swapped) is skipped."""
    from ract import tree_snapshot

    _write(tmp_path, "app.py", "APP_SOURCE = 1\n")
    _write(tmp_path, "other.py", "OTHER_SOURCE = 1\n")
    real = tree_snapshot.readable_files

    def swapped(root: Path, skip_dirs: object = ()) -> tuple[list, str | None]:
        listed, note = real(root, skip_dirs)
        stats = {rel: info for rel, info in listed}
        # other.py is listed with app.py's identity, as if it were swapped.
        return [
            (rel, stats["app.py"] if rel == "other.py" else info)
            for rel, info in listed
        ], note

    monkeypatch.setattr(tree_snapshot, "readable_files", swapped)
    context = _curate_context(tmp_path, "update the app", 100_000)
    assert "APP_SOURCE" in context
    assert "OTHER_SOURCE" not in context


def test_each_different_note_for_a_project_is_said_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract import tree_snapshot

    _write(tmp_path, "app.py", "APP_SOURCE = 1\n")
    notes = iter(["first note", "first note", "second note", "second note"])

    def noted(root: Path, skip_dirs: object = ()) -> tuple[list, str | None]:
        return [], next(notes)

    monkeypatch.setattr(tree_snapshot, "readable_files", noted)
    monkeypatch.setattr(harness, "_GIT_LIST_NOTED", set())
    for _ in range(4):
        _curate_context(tmp_path, "update the app", 100_000)
    out = capsys.readouterr().out
    assert out.count("first note") == 1
    assert out.count("second note") == 1


def test_read_listed_reads_line_endings_as_text_mode_does(tmp_path: Path) -> None:
    path = tmp_path / "mixed.txt"
    path.write_bytes(b"one\r\ntwo\rthree\nfour")
    assert harness._read_listed(path, os.lstat(path)) == "one\ntwo\nthree\nfour"


def test_read_listed_refuses_bytes_that_are_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "latin.txt"
    path.write_bytes(b"caf\xe9\n")
    assert harness._read_listed(path, os.lstat(path)) is None


def test_read_listed_compares_size_and_time_when_there_is_no_inode(
    tmp_path: Path,
) -> None:
    path = tmp_path / "a.txt"
    path.write_text("SAME\n", encoding="utf-8")
    real = os.lstat(path)

    def listed(size: int = real.st_size, mtime_ns: int = real.st_mtime_ns) -> Any:
        # A file system that reports no inode number: st_ino is 0.
        return SimpleNamespace(
            st_dev=real.st_dev, st_ino=0, st_size=size, st_mtime_ns=mtime_ns
        )

    assert harness._read_listed(path, listed()) == "SAME\n"
    assert harness._read_listed(path, listed(size=real.st_size + 7)) is None
    assert (
        harness._read_listed(path, listed(mtime_ns=real.st_mtime_ns - 10**11)) is None
    )


def test_keyword_retrieval_honours_gitignore_and_the_secret_rule(
    tmp_path: Path,
) -> None:
    from ract.retrieval_adapter import KeywordRetrievalAdapter

    repo = tmp_path / "repo"
    repo.mkdir()
    assert _git(repo, "init", "-q").returncode == 0
    _write(repo, ".gitignore", "local_notes.md\n")
    _write(repo, "app.py", "def widget():\n    return 'widget'\n")
    _write(repo, "credentials.json", '{"widget": "SECRET_VALUE"}\n')
    _write(repo, "token.json", '{"widget": "SECRET_VALUE"}\n')
    _write(repo, "local_notes.md", "widget widget IGNORED\n")
    found = KeywordRetrievalAdapter(repo).search("widget", top_k=10).unwrap()
    sources = {Path(result.source).as_posix() for result in found}
    assert "app.py" in sources
    assert "credentials.json" not in sources
    assert "token.json" not in sources
    assert "local_notes.md" not in sources


def test_the_size_cap_and_budget_are_module_constants() -> None:
    assert harness.CONTEXT_MAX_FILE_BYTES == 100_000
    assert harness.CONTEXT_BUDGET_TOKENS == 4096
