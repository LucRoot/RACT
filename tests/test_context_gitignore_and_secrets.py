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

    def broken(root: Path) -> None:
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(tree_snapshot, "_git_listing", broken)
    monkeypatch.setattr(harness, "_GIT_LIST_NOTED", set())
    first = _curate_context(repo, "update the app", 100_000)
    second = _curate_context(repo, "update the app", 100_000)
    assert first == second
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


def test_the_size_cap_and_budget_are_module_constants() -> None:
    assert harness.CONTEXT_MAX_FILE_BYTES == 100_000
    assert harness.CONTEXT_BUDGET_TOKENS == 4096
