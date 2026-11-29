from __future__ import annotations


"""Shared interpretation of ``ract.yaml`` for the runner, doctor, and validator.

LR:: Three places used to answer "which provider plans the work?" three
different ways: ``doctor`` said "not set", the runner silently fell back to a
slot named ``local``, and neither said anything when the keys were indented
under ``project:``. A config that looked right on screen produced
``Provider slot 'local' is not configured``, which names a slot the user never
wrote. This module is the single answer, with messages that name the real
problem.
"""

from typing import Any

# Keys RACT reads from the top level of ract.yaml that people commonly indent
# under ``project:`` by mistake. ``project:`` itself only carries metadata
# (``project.name``).
TOP_LEVEL_ONLY_KEYS: tuple[str, ...] = (
    "manager_provider",
    "providers",
    "prompts_dir",
    "context_budget_tokens",
    "substrate_loop",
    "temperature",
    "skill",
    "retrieval",
    "legacy_whisperer",
    "coverage_gate",
    "mutation_gate",
    "mcp_servers",
    "verify",
    "advisory_reviewer",
)

# Provider-block spellings that look plausible but are not read.
_PROVIDER_KEY_HINTS: dict[str, str] = {
    "type": "use 'adapter:' (openai, local_http, or internal)",
    "max_output_tokens": "use 'max_tokens:'",
    "max_completion_tokens": "use 'max_tokens:'",
}


def find_config_problems(config: dict[str, Any]) -> list[str]:
    """Return plain-language descriptions of misplaced or unread keys.

    An empty list means nothing suspicious was found. This never raises on a
    malformed config; unparseable shapes are simply skipped.
    """
    problems: list[str] = []
    if not isinstance(config, dict):
        return problems

    project = config.get("project")
    if isinstance(project, dict):
        for key in TOP_LEVEL_ONLY_KEYS:
            if key in project and key not in config:
                problems.append(
                    f"'{key}' is indented under 'project:' but RACT reads it from "
                    f"the top level of ract.yaml. Move it to column 1, next to "
                    f"'project:'."
                )

    if "prompt_file" in config:
        prompts_dir = config.get("prompts_dir", "prompts")
        problems.append(
            "'prompt_file' is not a RACT setting and is ignored. The manager "
            f"prompt is read from '{prompts_dir}/manager.txt' next to ract.yaml "
            "(the bundled default is used when that file is absent)."
        )

    from ract.run_token_budget import BudgetConfigError, parse

    try:
        parse(config.get("token_budget"))
    except BudgetConfigError as exc:
        problems.append(str(exc))

    from ract.wall_clock import WallClockConfigError
    from ract.wall_clock import parse as parse_wall_clock

    limits = config.get("limits")
    if isinstance(limits, dict) and "wall_clock_minutes" in limits:
        try:
            parse_wall_clock(limits["wall_clock_minutes"])
        except WallClockConfigError as exc:
            problems.append(str(exc))

    trace = config.get("trace")
    if isinstance(trace, dict) and "keep_prompts" in trace:
        if not isinstance(trace["keep_prompts"], bool):
            problems.append(
                "trace.keep_prompts must be true or false (the body store, ADR-0051 D4)."
            )

    from ract.review.stage import ReviewConfigError, mode

    try:
        mode(config)
    except ReviewConfigError as exc:
        problems.append(str(exc))

    from ract.held_out import problems as held_out_problems

    problems.extend(held_out_problems(config))
    problems.extend(url_credential_problems(config))
    providers = config.get("providers")
    if isinstance(providers, dict):
        for name, settings in providers.items():
            if not isinstance(settings, dict):
                continue
            for key, advice in _PROVIDER_KEY_HINTS.items():
                if key in settings and (key != "type" or "adapter" not in settings):
                    problems.append(
                        f"provider '{name}': '{key}' is not read; {advice}."
                    )
    return problems


def url_credential_problems(config: dict[str, Any]) -> list[str]:
    """One sentence per provider whose url carries credentials (B-199).

    The sentence names the provider and never the url.
    """
    from ract.providers.openai_provider import SCHEME_REFUSED, address_problem

    providers = config.get("providers") if isinstance(config, dict) else None
    problems: list[str] = []
    for name, settings in (providers if isinstance(providers, dict) else {}).items():
        if not isinstance(settings, dict):
            continue
        for field in ("url", "base_url"):
            value = settings.get(field)
            # B-200: the one address check (credentials in the userinfo or
            # the query); an empty or missing url is left to the provider.
            problem = (
                address_problem(value) if isinstance(value, str) and value else None
            )
            if problem is not None and problem != SCHEME_REFUSED:
                problems.append(f"provider '{name}': {problem}")
                break
    return problems


# The manager a session chose with /model <name> (B-058b). In-process only: it is
# never written to a file or passed to a child process. It holds only a name the
# loaded configuration defines; resolve_manager_provider checks that again.
_session_manager: str | None = None


def set_session_manager(name: str | None) -> None:
    """Choose the manager for this session, or None to use the file's."""
    global _session_manager
    _session_manager = name


def session_manager() -> str | None:
    return _session_manager


def resolve_manager_provider(config: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return ``(slot_name, error)`` for the provider that plans the work.

    Resolution order:

    1. ``manager_provider`` if set (it must name a defined provider).
    2. A provider named ``local`` (the historical default, kept for configs
       that rely on it).
    3. The only provider, when exactly one is defined.

    Otherwise the error lists the defined providers and any misplaced keys, so
    the message points at the cause instead of at a slot nobody configured.
    """
    providers = config.get("providers") if isinstance(config, dict) else None
    if not isinstance(providers, dict):
        providers = {}
    defined = ", ".join(providers) if providers else "none"
    hints = [p for p in find_config_problems(config) if "indented under" in p]

    def _with_hints(message: str) -> str:
        if hints:
            return message + " " + " ".join(hints)
        return message

    name = config.get("manager_provider") if isinstance(config, dict) else None
    if _session_manager is not None:
        name = _session_manager
    if name:
        if name not in providers:
            return None, _with_hints(
                f"manager_provider '{name}' is not defined under 'providers' "
                f"(defined: {defined})."
            )
        return str(name), None

    if "local" in providers:
        return "local", None
    if len(providers) == 1:
        return next(iter(providers)), None

    return None, _with_hints(
        "manager_provider is not set, so RACT cannot tell which provider plans "
        f"the work (defined: {defined}). Add a top-level line such as "
        "'manager_provider: <name>'."
    )
