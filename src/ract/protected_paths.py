"""The one list of places RACT will not let a model's text be written into.

The write tools (``ract.tools.write``), the path jail (``ract.workspace_path``)
and the ``--output`` check of every command that writes a file
(``ract.output_path``) all read it, so a place that is protected for one is
protected for the others. Names are compared case-folded, so they are lower
case here.

Folders are protected at any depth (``sub/.github`` counts). The names are
agent instruction files, files a program runs by itself (hooks, environment
loaders, continuous integration, test and build configuration) and RACT's own
settings.
"""

from __future__ import annotations

# Directories no RACT write may touch, at any depth (``sub/.git`` is a
# submodule's git directory).
PROTECTED_WRITE_DIRS = frozenset({".git", ".ract"})

# The configuration folders of coding agents: refused for every write, at any
# depth. A fixed list, never narrowed.
AGENT_CONFIG_DIRS = frozenset(
    {".agents", ".claude", ".cursor", ".codex", ".continue", ".windsurf", ".aider"}
)

# Agent instruction files, which RACT and other agents read, at any depth.
INSTRUCTION_FILES = frozenset({"ract.md", "agents.md", "claude.md"})
STRICT_INSTRUCTION_FILES = INSTRUCTION_FILES | frozenset(
    {
        ".cursorrules",
        ".windsurfrules",
        "gemini.md",
        "agents.override.md",
        "claude.local.md",
    }
)

# Folders and files some program acts on by itself.
EXECUTABLE_CONFIG_DIRS = (
    ".github",
    ".vscode",
    ".idea",
    ".devcontainer",
    ".husky",
    ".githooks",
    ".venv",
    "venv",
    ".circleci",
)
EXECUTABLE_CONFIG_NAMES = (
    ".envrc",
    ".pre-commit-config.yaml",
    ".gitlab-ci.yml",
    "azure-pipelines.yml",
    "jenkinsfile",
    ".travis.yml",
    "bitbucket-pipelines.yml",
)

# Files that decide how tests, builds and packages run.
RUNNER_CONFIG_FILES = frozenset(
    {
        "conftest.py",
        "pytest.ini",
        "tox.ini",
        "noxfile.py",
        "setup.cfg",
        "setup.py",
        "pyproject.toml",
        "package.json",
        "makefile",
        "gnumakefile",
        "ract.yaml",
    }
)

# RACT's own settings.
RACT_OWN_NAMES = frozenset({"ract.yaml", "ract.ship.yaml", "policy.yaml"})

# What ``--output`` may never name, for a person at a terminal as well.
PROTECTED_OUTPUT_FOLDERS = (
    PROTECTED_WRITE_DIRS | AGENT_CONFIG_DIRS | frozenset(EXECUTABLE_CONFIG_DIRS)
)
PROTECTED_OUTPUT_NAMES = (
    STRICT_INSTRUCTION_FILES
    | frozenset(EXECUTABLE_CONFIG_NAMES)
    | RUNNER_CONFIG_FILES
    | RACT_OWN_NAMES
)

__all__ = [
    "AGENT_CONFIG_DIRS",
    "EXECUTABLE_CONFIG_DIRS",
    "EXECUTABLE_CONFIG_NAMES",
    "INSTRUCTION_FILES",
    "PROTECTED_OUTPUT_FOLDERS",
    "PROTECTED_OUTPUT_NAMES",
    "PROTECTED_WRITE_DIRS",
    "RACT_OWN_NAMES",
    "RUNNER_CONFIG_FILES",
    "STRICT_INSTRUCTION_FILES",
]
