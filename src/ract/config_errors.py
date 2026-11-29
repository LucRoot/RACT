"""The wording of a configuration problem: one table for the providers and the exit code (B-194).

LR:: The provider said "api_key in ract.yaml names ${VAR} ..." while the exit
table looked for "api key" with a space, so an unset key variable exited 1
(``internal``) instead of 2 (``config``). The providers, the router and the
config loader build their sentences here, and ``session_turn.exit_code_for``
reads ``PATTERNS``, so a sentence and the pattern that classifies it cannot
drift apart. A test builds every sentence and checks its exit code.
"""

from __future__ import annotations

import re


def missing_key_variable(variable: str) -> str:
    """``api_key: ${VAR}`` names a variable that is not set."""
    return (
        f"api_key in ract.yaml names ${{{variable}}}, and {variable} is not set in "
        "this environment; nothing was sent"
    )


def config_not_found(path: object) -> str:
    return f"Configuration file not found: {path}"


def config_unparsed(exc: object) -> str:
    return f"Failed to parse config: {yaml_problem(exc)}"


def yaml_problem(exc: object) -> str:
    """A YAML error as its line, column and problem, never the line's text (B-202).

    LR:: ``str()`` of a YAML error quotes the offending source line, so a
    literal ``api_key: sk-...`` on the broken line was printed with it. A
    marked error is shown as ``line L, column C: problem``; anything else
    (an OSError, for one) is redacted.
    """
    from ract.redaction import redact

    mark = getattr(exc, "problem_mark", None)
    problem = getattr(exc, "problem", None)
    if mark is not None and problem:
        return f"line {mark.line + 1}, column {mark.column + 1}: {problem}"
    if problem:
        return str(problem)
    return redact(str(exc))


def slot_not_configured(name: str) -> str:
    return f"Provider slot '{name}' is not configured."


def unknown_adapter(name: object) -> str:
    return f"Unknown provider adapter: {name}"


def slot_misconfigured(name: str, exc: object) -> str:
    return f"Provider slot '{name}' is misconfigured: {exc}"


NO_PROVIDERS = "No providers are configured."

# A run asked for git mode (`--mode git`, the session's /set task git) in a
# project that cannot commit what it writes. Said before the run starts.
GIT_MODE_NOT_ENABLED = (
    "Git mode is not enabled: add `git_mode: true` to ract.yaml, then "
    "RACT stages and commits what a run produced."
)
GIT_MODE_NOT_TRUE = (
    "Git mode is not enabled: `git_mode` must be true (unquoted) in "
    "ract.yaml; nothing was run."
)
GIT_MODE_NOT_TOP = (
    "Git mode needs this project folder to be the top of a git repository; "
    "nothing was run."
)


def git_mode_unchecked(reason: str) -> str:
    """Git itself could not say where the repository is (*reason* is RACT's words)."""
    return f"Git mode could not check the repository: {reason}; nothing was run."


# Every sentence above, and the server's own answer to a wrong key, is a
# configuration problem: exit 2, error kind ``config``.
PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"Configuration file not found", re.I),
    re.compile(r"Failed to parse config", re.I),
    re.compile(r"\bapi[_ ]key\b", re.I),
    re.compile(r"is not set in this environment", re.I),
    re.compile(r"Provider slot '[^']*' is (?:not configured|misconfigured)", re.I),
    re.compile(r"Unknown provider adapter", re.I),
    re.compile(r"No providers are configured", re.I),
    re.compile(r"HTTP 401|HTTP 403", re.I),
    re.compile(
        r"Git mode is not enabled|Git mode needs this project folder"
        r"|Git mode could not check the repository",
        re.I,
    ),
)


def is_config_problem(text: str) -> bool:
    """True when *text* holds a configuration problem from the table above."""
    return any(pattern.search(text) for pattern in PATTERNS)


__all__ = [
    "GIT_MODE_NOT_ENABLED",
    "GIT_MODE_NOT_TOP",
    "GIT_MODE_NOT_TRUE",
    "NO_PROVIDERS",
    "PATTERNS",
    "config_not_found",
    "config_unparsed",
    "git_mode_unchecked",
    "is_config_problem",
    "missing_key_variable",
    "slot_misconfigured",
    "slot_not_configured",
    "unknown_adapter",
]
