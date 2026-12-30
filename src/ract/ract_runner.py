from __future__ import annotations


import contextlib
import functools
import sys
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterator, cast

from ract import (
    advisory_reviewer,
    approval_notice,
    external_content,
    run_checkpoint,
    trust,
    turn_context,
    undo_backup,
)
from ract.executor import ExecutionReport
from ract.harness import Harness
from ract.harness_report_enricher import enrich_harness_run
from ract.manager import Plan, Step
from ract.memory_arena import MemoryArena
from ract.approval_callback import (
    console_approval_callback,
    console_git_init_offer,
    console_proposed_reviewer,
    console_tier_2_choice,
    console_tier_3_prompt,
    review_replaces_step_question,
    console_plan_approval,
    refuse_changes_callback,
    refuse_plan_needing_approval,
    yolo_approval_callback,
)
from ract.plan_validator import PlanValidator
from ract.preflight_validator import PreflightValidator
from ract.profiles import STANDARD, is_standard
from ract.project_document import ProjectDocument
from ract.rooted import Rooted
from ract.session_rollback import SessionRollback, SnapshotNotFoundError
from ract.session_store import SessionCorruptedError, SessionState, SessionStore
from ract.config_errors import load_yaml

# LR:: Supported run modes. These are intentionally simple: the harness does the
# heavy lifting; the runner just forwards the selection.
VALID_MODES = {"default", "documentation", "git"}


def _git_mode_refusal(config_path: Path) -> Rooted[Any] | None:
    """The refusal of a git-mode run that could not commit, or None.

    ract.yaml is read the way the harness reads it; a file it cannot read is
    refused with the harness's own error, so nothing runs on a config the
    run would refuse later.
    """
    from ract import git_mode
    from ract.harness import _load_config

    loaded = _load_config(config_path)
    if not loaded.is_ok():
        return loaded.with_step("ract_runner.run_ract")
    error = git_mode.refusal(loaded.unwrap(), config_path.resolve().parent)
    if error is None:
        return None
    return Rooted(
        value=None,
        assumption="Git mode is enabled in ract.yaml, in a git repository.",
        confidence=0.0,
        provenance=["ract_runner.run_ract"],
        error=error,
    )


def _normalize_mode(mode: str | None) -> str:
    """Return a validated run mode or raise a clear error."""
    if mode is None:
        return "default"
    if mode not in VALID_MODES:
        raise ValueError(
            f"Unsupported run mode: {mode}. Choose from {sorted(VALID_MODES)}."
        )
    return mode


def _apply_mode_to_intent(intent: str, mode: str) -> str:
    """Rewrite *intent* based on the selected run *mode*."""
    if mode == "documentation":
        return (
            "DOCUMENTATION MODE:\n"
            "Before changing implementation, update or create the following "
            "documentation so it stays accurate and complete. "
            "Prefer README, ARCHITECTURE, AUDIT, and inline docstrings.\n\n"
            f"Original intent: {intent}"
        )
    return intent


def _session_store_for(config_path: Path) -> SessionStore:
    """Return a SessionStore rooted in the project's .ract/sessions directory."""
    return SessionStore(config_path.parent / ".ract" / "sessions")


# B-135: what a run says when the session's memory file was refused.
MEMORY_NOT_READ = (
    "the session's memory was not read ({reason}); this run starts with an empty memory"
)


def _memory_arena_for(config_path: Path, session_id: str | None) -> MemoryArena | None:
    """Return a MemoryArena for *session_id*, or None if no session is active."""
    if session_id is None:
        return None
    from ract.memory_arena import MemoryArenaError

    try:
        return MemoryArena.for_session(config_path.parent, session_id)
    except MemoryArenaError as exc:
        # B-135: an arena file a repository planted (a link out of the project,
        # a file of the wrong shape) is refused, and the run goes on with an
        # empty arena instead of stopping on it.
        text = MEMORY_NOT_READ.format(reason=exc)
        print(f"note: {text}", file=sys.stderr)
        # G-233: in the turn's notes too, so the summary and the headless
        # result carry it.
        from ract import turn_context

        if turn_context.has_reporter():
            turn_context.report("notice", {"level": "warning", "text": text})
        return MemoryArena()


def _memory_arena_path(config_path: Path, session_id: str) -> Path:
    """Return the persistence path for a session's memory arena."""
    return config_path.parent / ".ract" / "memory" / f"{session_id}.json"


def _load_project_doc(
    project_doc: Path | str | None,
) -> tuple[ProjectDocument | None, str]:
    """Load a ProjectDocument and return the doc plus a context prefix.

    Returns (None, "") if no document path is provided.
    """
    if project_doc is None:
        return None, ""
    path = Path(project_doc)
    if not path.exists():
        raise FileNotFoundError(f"Project document not found: {path}")
    doc = ProjectDocument.load(str(path))
    sections = doc.sections()
    parts: list[str] = []
    goal = sections.get("goal")
    if goal:
        parts.append(f"Project goal: {goal}")
    notes = sections.get("notes")
    if notes:
        parts.append(f"Project notes: {'; '.join(str(n) for n in notes)}")
    return doc, "\n\n".join(parts)


# An outcome line that carries a step's answer (``StepResult.outcome``),
# which can be an MCP server's text.
_ANSWERED = " -> answered: "


def _restore_external_content(state: Any, session_id: str) -> None:
    """V7-R09: hold the flag again when the saved session held external content.

    The record's ``external_content`` holds it unless it is exactly False
    (a string, a number or null all hold it). A record from before the
    field holds it when any outcome is an answer, since an answer can be an
    MCP server's text.
    """
    state = state if isinstance(state, dict) else {}
    if "external_content" in state:
        if state["external_content"] is not False:
            external_content.note("resumed session", session_id)
        return
    outcomes = state.get("outcomes")
    if isinstance(outcomes, list) and any(_ANSWERED in str(o) for o in outcomes):
        external_content.note("resumed session", session_id)


def _restore_from_session_files(
    store: SessionStore, session_id: str, arena: MemoryArena | None
) -> None:
    """V7-R09: a run in an existing session replays its memory, so it holds
    the flag when the record says so, when the record cannot be read (fail
    closed), or when the memory holds an answered outcome."""
    if store.exists(session_id):
        try:
            _restore_external_content(store.load(session_id), session_id)
        except (KeyError, OSError, SessionCorruptedError) as exc:
            print(f"[ract] the session record was not read: {exc}", flush=True)
            external_content.note("session memory", session_id)
    if arena is not None and any(
        _ANSWERED in str(getattr(item, "content", None) or "")
        or (isinstance(item, dict) and _ANSWERED in str(item.get("content", "")))
        for items in arena._records.values()
        for item in items
    ):
        external_content.note("session memory", session_id)


def _resume_intent(
    session_id: str, store: SessionStore, intent: str
) -> tuple[str, Plan | None]:
    """Load a prior session and prepend its summary to the intent.

    A new line is the request and the earlier one is context; with no new
    text the stored request is continued.

    Returns the augmented intent and the previously stored plan (if any).
    """
    state = store.load(session_id)
    prior_intent = state.get("intent", intent)
    outcomes = state.get("outcomes", [])
    _restore_external_content(state, session_id)
    artifacts = list(state.get("artifacts", {}).keys())
    prior_plan = state.get("plan")

    summary_parts = [f"Resuming session '{session_id}'."]
    if outcomes:
        summary_parts.append(f"Prior outcomes: {', '.join(outcomes[:5])}.")
    if artifacts:
        summary_parts.append(f"Prior artifacts: {', '.join(artifacts[:5])}.")

    augmented = "\n".join(summary_parts)
    if intent.strip():
        augmented += f"\n\nEarlier request: {prior_intent}"
        augmented += f"\n\nThis request: {intent}"
    else:
        augmented += f"\n\nContinue with original intent: {prior_intent}"
    return augmented, prior_plan


def _session_request(
    session_id: str | None, store: SessionStore, user_message: str
) -> str:
    """The request a session record keeps: the line the person typed, or
    the stored request when a resume brought no new text."""
    if user_message.strip() or session_id is None or not store.exists(session_id):
        return user_message
    try:
        return str(store.load(session_id).get("intent", user_message))
    except (KeyError, OSError, SessionCorruptedError) as exc:
        print(f"[ract] the stored request was not read: {exc}", flush=True)
        return user_message


def _snapshot_finished() -> bool:
    """Wait for the turn's snapshot before the session record, memory arena or
    project document is saved; False when the turn was stopped during the wait."""
    from ract import tree_snapshot

    try:
        tree_snapshot.wait_for_snapshot()
    except tree_snapshot.SnapshotWaitStopped:
        return False
    return True


def _note(line: str) -> None:
    if turn_context.has_reporter():
        turn_context.report("notice", {"level": "info", "text": line})
    else:
        print(f"note: {line}", flush=True)


def _current_origin(config: dict[str, Any]) -> dict[str, str]:
    """What this run starts on (V7-16, WP8): the manager provider, its model, the settings."""
    from ract.config_check import resolve_manager_provider

    providers = config.get("providers")
    providers = providers if isinstance(providers, dict) else {}
    slot, _error = resolve_manager_provider(config)
    name = slot or "unknown"
    block = providers.get(name) if slot else None
    block = block if isinstance(block, dict) else {}
    provider = f"{name} ({block.get('adapter', 'unknown')})"
    return run_checkpoint.origin_for(
        provider=provider,
        model=str(block.get("model") or "unknown"),
        provider_block=block,
    )


def _notify_folder(harness: Any) -> Path | None:
    """The hooks folder the run loaded, or None when it loaded no hooks.

    An untrusted (headless) or minimal run loads no hooks, so no notify
    hook runs in it.
    """
    from ract.hook_system import HookManager

    hooks = getattr(harness, "hook_manager", None)
    return hooks.base_dir if isinstance(hooks, HookManager) else None


def _terminal_yes(question: str) -> bool | None:
    """The person's answer, or None when no one can be asked.

    Asked at a real terminal or at a session's terminal
    (``hook_system.person_can_answer``); True only for "y" or "yes". A
    cancelled turn is not asked (False, recorded as a harness deny with
    reason ``cancelled``). The answer is written to the trace as the
    operator's decision; one the trace cannot take is False.
    """
    from ract import hook_system

    if not hook_system.person_can_answer():
        # Nobody can be asked: the resume is denied and listed.
        approval_notice.unanswered("resume", question)
        return None
    if turn_context.cancelled():
        hook_system.record_operator_answer("resume", False, cancelled=True)
        return False
    approval_notice.requested("resume")
    try:
        # The one question reader: a first Ctrl-C never answers for the operator.
        allowed = hook_system.read_person_answer(question).strip().lower() in (
            "y",
            "yes",
        )
    except EOFError:
        allowed = False
    if not hook_system.record_operator_answer("resume", allowed):
        return False
    return allowed


def _resume_checkpoint(
    config_path: Path,
    run_id: str,
    *,
    origin: dict[str, str] | None = None,
    accept_version_change: bool = False,
    profile: str | None = None,
) -> tuple[dict[str, Any], Plan] | Rooted[ExecutionReport | Plan] | None:
    """Read run *run_id*'s checkpoint and reset its interrupted step (D13).

    Returns the checkpoint (with nothing in progress) and its plan, None
    when the run has no checkpoint, or a Rooted error when the checkpoint
    or its plan is not trusted, or when the run started on a version, a
    provider or a model it may not resume on (V7-16), or when the checkpoint
    belongs to another profile than the one this run uses (V7-40b); then
    nothing was run or changed.
    """
    from ract.session_events import visible_text

    root = config_path.parent
    try:
        state = run_checkpoint.load(root, run_id)
    except run_checkpoint.CheckpointRefused as exc:
        return Rooted(
            value=None,
            assumption=f"Run '{run_id}' has a checkpoint this repository's run wrote.",
            confidence=0.0,
            provenance=["ract_runner.run_ract", "run_checkpoint.load"],
            error=f"The checkpoint of run '{run_id}' is not trusted: {exc}. Nothing was run.",
        )
    if state is None:
        return None
    # V7-40b: a checkpoint is of the plan under the profile its run chose; the
    # resumed run must choose the same one, or it resumes an approval and a
    # plan hash that belong to a harness it is not using.
    started_profile = run_checkpoint.profile_of(state)
    if started_profile != (profile or STANDARD):
        wanted = (
            f"--profile {started_profile}"
            if started_profile != STANDARD
            else "no --profile"
        )
        return Rooted(
            value=None,
            assumption=f"Run '{run_id}' resumes under the profile it started on.",
            confidence=0.0,
            provenance=["ract_runner.run_ract", "run_checkpoint.load"],
            error=(
                f"The checkpoint of run '{run_id}' belongs to the {started_profile} "
                f"profile and this run is under {profile or STANDARD}; resume with "
                f"{wanted}. Nothing was run."
            ),
        )
    plan = run_checkpoint.stored_plan(state)
    validation = PlanValidator.validate(plan)
    if not validation.is_valid:
        return Rooted(
            value=None,
            assumption="The stored plan passes pre-flight validation.",
            confidence=0.0,
            provenance=["ract_runner.run_ract", "plan_validator.validate"],
            error=(
                f"The stored plan of run '{run_id}' fails validation: "
                f"{validation.message}. Nothing was run."
            ),
        )
    # V7-16 (WP8): compared before anything is reset, so a refusal changes nothing.
    if origin is not None:
        check = run_checkpoint.resume_check(
            state, origin, accept_version_change=accept_version_change
        )
        refusal = check.refusal
        if refusal is None and check.question is not None:
            answer = _terminal_yes(visible_text(check.question))
            if answer is None:
                refusal = (
                    f"{check.change}. Pass --accept-version-change to resume anyway."
                )
            elif not answer:
                refusal = "Not resumed: the provider or model changed."
        if refusal is not None:
            return Rooted(
                value=None,
                assumption=f"Run '{run_id}' resumes on what it started on.",
                confidence=0.0,
                provenance=["ract_runner.run_ract", "run_checkpoint.resume_check"],
                error=f"{visible_text(refusal)} Nothing was run.",
            )
        for line in check.notices:
            _note(visible_text(line))
    reset = run_checkpoint.reset_in_progress(root, state)
    for line in run_checkpoint.resume_notices(state, reset):
        _note(visible_text(line))
    for path, why in reset.left:
        _note(f"{visible_text(path)}: {why}")
    # V7-16: a resume that went ahead records what it now runs on, so a later resume
    # compares with that and does not ask again about a change already accepted.
    resumed = {**state, "in_progress": None}
    if origin is not None:
        resumed["schema"] = run_checkpoint.SCHEMA
        resumed["origin"] = dict(origin)
    return resumed, plan


def _approvals_for_resume(
    config_path: Path,
    session_id: str | None,
    resume: bool,
    plan: Plan | None,
    profile: str | None = None,
) -> frozenset[int]:
    """The steps the operator skipped in the plan being resumed (D12); none for a fresh run.

    The remembered hashes are of the plan under the run's profile (V7-40b), so
    an approval remembered for one profile never answers for another.
    """
    from ract import plan_approval_store
    from ract.approval_callback import _plan_steps
    from ract.ui.plan_approval_view import plan_hash

    if plan is None or not resume or not session_id:
        return frozenset()
    known = plan_approval_store.load(config_path.parent, session_id)
    return frozenset(known.get(plan_hash(_plan_steps(plan), profile=profile), []))


def _remembering_approval(
    ask, config_path: Path, session_id: str | None, profile: str | None = None
):
    """Wrap the console plan question: an approval is remembered for the session (D12).

    The entry is keyed by the hash of the plan as it will run (edits included) and holds the
    skipped step numbers, so a resumed run takes the same skips without asking. The hash is
    of the plan under the run's profile (V7-40b), the one the operator approved.
    """
    from ract import plan_approval_store
    from ract.approval_callback import _plan_steps
    from ract.ui.plan_approval_view import plan_hash

    def ask_and_remember(plan):
        outcome = ask(plan)
        if outcome is not None and outcome.kind == "approved" and session_id:
            shown = outcome.shown or _plan_steps(plan)
            skipped = [step.n for step in outcome.skipped]
            plan_approval_store.remember(
                config_path.parent,
                session_id,
                plan_hash(shown, profile=profile),
                skipped,
            )
        return outcome

    return ask_and_remember


def _save_session(
    session_id: str | None,
    store: SessionStore,
    intent: str,
    result: Rooted[ExecutionReport | Plan],
) -> None:
    """Persist session state after a run so it can be resumed later."""
    if session_id is None:
        return

    plan: Plan | None = None
    outcomes: list[str] = []
    artifacts: dict[str, object] = {}

    if result.is_ok() and result.value is not None:
        value = result.value
        if isinstance(value, ExecutionReport):
            outcomes = [sr.outcome() for sr in value.step_results]
            artifacts = dict(value.artifacts)
            # The plan that ran. It was dropped for executed runs, so the
            # report showed "no plan, confidence 0.0" for a turn that had
            # both (UX-12).
            plan = value.plan
        elif isinstance(value, Plan):
            plan = value

    state = SessionState(
        intent=intent,
        # An empty assumption marks "no plan recorded" (a failed turn); the
        # report says so instead of printing a default as data.
        plan=plan or Plan(assumption="", confidence=0.0, steps=[]),
        artifacts=artifacts,
        outcomes=outcomes,
        external_content=external_content.held(),
    )
    store.save(session_id, asdict(state))


def _configured_budget(config_path: Path) -> int | None:
    """``token_budget`` from the config, or None. An unreadable config gives None;
    _run_ract reports that as it always has."""
    import yaml  # noqa: PLC0415 -- read once per run, before the cycle starts

    from ract import run_token_budget as token_budget  # noqa: PLC0415

    try:
        data = load_yaml(Path(config_path).read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    if not isinstance(data, dict):
        return None
    return token_budget.parse(data.get(token_budget.FIELD))


def _configured_minutes(config_path: Path) -> object:
    """``limits.wall_clock_minutes`` from the config, or None (D-115, V7-07)."""
    import yaml  # noqa: PLC0415 -- read once per run, before the cycle starts

    try:
        data = load_yaml(Path(config_path).read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    limits = data.get("limits") if isinstance(data, dict) else None
    return limits.get("wall_clock_minutes") if isinstance(limits, dict) else None


def _configured_keep_prompts(config_path: Path) -> bool:
    """``trace.keep_prompts`` from the config (ADR-0051 D4); anything but true is off."""
    import yaml  # noqa: PLC0415 -- read once per run, before the cycle starts

    try:
        data = load_yaml(Path(config_path).read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return False
    trace = data.get("trace") if isinstance(data, dict) else None
    return isinstance(trace, dict) and trace.get("keep_prompts") is True


def run_ract(
    config_path: Path, intent: str, **kwargs: Any
) -> Rooted[ExecutionReport | Plan]:
    """Run one RACT cycle inside the run's token budget (B-065) and wall-clock limit (D-115).

    The budget is read from ``token_budget`` in the config. Every request the
    run makes counts against it; see ``ract.run_token_budget``. The wall-clock
    limit is ``--max-minutes`` or ``limits.wall_clock_minutes``, whichever is
    smaller; see ``ract.wall_clock``. The run keeps a hash-chained trace in the
    user state folder (ADR-0051 D1, ``ract.trace.run_trace``); a trace that
    cannot be written stops the run with outcome error (D6).
    """
    from ract import run_token_budget as token_budget  # noqa: PLC0415
    from ract import wall_clock  # noqa: PLC0415

    override = kwargs.pop("token_budget", None)
    max_minutes = kwargs.pop("max_minutes", None)
    keep_prompts = bool(kwargs.pop("keep_prompts", False)) or _configured_keep_prompts(
        config_path
    )
    try:
        limit = (
            token_budget.parse(override)
            if override is not None
            else _configured_budget(config_path)
        )
        seconds = wall_clock.effective(
            flag_minutes=max_minutes, config_minutes=_configured_minutes(config_path)
        )
    except (token_budget.BudgetConfigError, wall_clock.WallClockConfigError) as exc:
        return Rooted(
            value=None,
            assumption="token_budget and limits are valid.",
            confidence=0.0,
            provenance=["ract_runner.run_ract"],
            error=str(exc),
        )
    commits = not any(kwargs.get(k) for k in ("dry_run", "ask", "rollback"))
    if kwargs.get("mode") == "git" and commits and Path(config_path).is_file():
        # Git mode is checked before the run does anything (its trace, a
        # model request, a file write, a step) when it could not commit at
        # the end. A plan, a question or a rollback commits nothing and is
        # not refused here. A missing config is the run's own refusal, below.
        refused = _git_mode_refusal(Path(config_path))
        if refused is not None:
            return cast(Rooted[ExecutionReport | Plan], refused)
    from ract.trace import run_trace, sink  # noqa: PLC0415

    # A run inside another run (an iteration of a --loop run) writes into the
    # outer run's trace; its stop is the outer run's to report, so it is raised on.
    nested = sink.has_writer()
    try:
        with (
            token_budget.run_budget(limit),
            wall_clock.run_limit(seconds),
            run_trace.run_trace(
                Path(config_path).resolve().parent,
                _trace_run_id(kwargs.get("run_id")),
                keep_prompts=keep_prompts,
            ) as writer,
        ):
            started_ns = time.monotonic_ns()
            begin = _event_count(writer)
            if not nested:
                _TRACE_OPENS[0] += 1
                trace_id = getattr(writer, "run_id", None)
                if isinstance(trace_id, bytes):
                    _LAST_TRACE_ID[:] = [trace_id.hex()]
                # Each invocation has exactly one run.started, so a resumed run
                # (which appends to the same trace) pairs each end with its start.
                # A run that executes compiles its intent, and the compile writes
                # the start with the suite's fields; a plan or a question compiles
                # nothing, so its start is written here, first.
                if kwargs.get("dry_run") or kwargs.get("ask"):
                    _record_run_start(writer)
            try:
                result = _trusted_run(config_path, intent, **kwargs)
            except run_trace.TraceUnavailable:
                raise
            except BaseException as exc:
                if not nested:
                    word = (
                        "interrupted"
                        if isinstance(exc, KeyboardInterrupt)
                        else "failed"
                    )
                    _record_run_end(writer, started_ns, word, begin)
                raise
            if not nested:
                # A loop iteration's end is the loop's to record.
                _record_run_end(writer, started_ns, _end_word(result), begin)
            return result
    except run_trace.TraceUnavailable as exc:
        if nested:
            raise
        return Rooted(
            value=None,
            assumption="The run's trace can be written (ADR-0051 D6).",
            confidence=0.0,
            provenance=["ract_runner.run_ract", "trace.run_trace"],
            error=f"Run stopped: {exc}",
        )


_LAST_TRACE_ID: list[str] = []
# How many runs (not inside another run) opened their trace in this process.
_TRACE_OPENS: list[int] = [0]


def trace_opens() -> int:
    """How many runs not inside another run opened their trace in this process.

    A caller compares the count before and after a run to tell whether that
    run opened its trace at all (a run refused before it opened none).
    """
    return _TRACE_OPENS[0]


def last_trace_id() -> str | None:
    """The 32-hex id of the trace the last run in this process opened, or None.

    A caller that did not name the run (``ract run --json``) reads it to say
    which trace to inspect.
    """
    return _LAST_TRACE_ID[0] if _LAST_TRACE_ID else None


def _end_word(result: object) -> str:
    """The outcome word of a finished single run, as a session turn words it.

    ``done`` for a run that finished, else ``refused``, ``budget``,
    ``interrupted`` or ``failed`` from the run's error, by the same table
    the turn path and the exit codes use. Anything that is not a result
    is ``failed``: an end event never says ``done`` for a run that did not
    say it finished.
    """
    if not isinstance(result, Rooted):
        return "failed"
    if result.is_ok():
        return "done"
    from ract import plan_gate  # noqa: PLC0415
    from ract.session_turn import exit_code_for  # noqa: PLC0415

    error = result.error or ""
    if error.startswith(plan_gate.CANCELLED):
        return "refused"
    if "stopped: this run reached" in error or error.startswith(
        "stopped: this run used"
    ):
        return "budget"
    code = exit_code_for(error)
    if code == 3:
        return "refused"
    if code == 5:
        return "interrupted"
    return "failed"


def _event_count(writer: Any) -> int:
    """How many events the writer's chain holds now (0 when it keeps none)."""
    events = getattr(getattr(writer, "chain", None), "events", None)
    return len(events) if isinstance(events, list) else 0


def _started_since(writer: Any, begin: int) -> bool:
    """True when a ``run.started`` was written after the first *begin* events."""
    events = getattr(getattr(writer, "chain", None), "events", None)
    if not isinstance(events, list):
        return False
    return any(str(event.kind) == "run.started" for event in events[begin:])


def _record_run_start(writer: Any) -> None:
    """Write the invocation's ``run.started`` with no field (no suite was
    compiled), so its end event has a start to close, as a loop pass has."""
    from ract.trace import sink  # noqa: PLC0415
    from ract.trace.run_trace import TraceWriteError  # noqa: PLC0415

    if getattr(writer, "failure", None) is not None:
        return
    try:
        sink.emit("run.started", {})
    except TraceWriteError:
        return  # the writer kept the failure; require_trace stops the run


def _record_run_end(writer: Any, started_ns: int, word: str, begin: int) -> None:
    """Write the run's one end event: ``run.completed`` when it finished,
    ``run.aborted`` otherwise, with the outcome word as its cause.

    When this invocation wrote no ``run.started`` (it stopped before its
    intent was compiled), a start with no field is written first, so the
    invocation still has exactly one start and one end.

    A trace that has already failed gets nothing more; its close stops the
    run with the failure (ADR-0051 D6). The payload holds the word and
    counts, never the error text.
    """
    from ract.trace import sink  # noqa: PLC0415
    from ract.trace.run_trace import TraceWriteError  # noqa: PLC0415

    if getattr(writer, "failure", None) is not None:
        return
    if not _started_since(writer, begin):
        _record_run_start(writer)
        if getattr(writer, "failure", None) is not None:
            return
    duration_ns = max(time.monotonic_ns() - started_ns, 0)
    try:
        if word == "done":
            chain = getattr(writer, "chain", None)
            events = getattr(chain, "events", None)
            payload: dict[str, Any] = {
                "final_decision": "done",
                "reason": "done",
                "duration_ns": duration_ns,
            }
            if isinstance(events, list):
                payload["event_count"] = len(events)
            sink.emit("run.completed", payload)
        else:
            sink.emit(
                "run.aborted",
                {"termination_cause": word, "reason": word, "duration_ns": duration_ns},
            )
    except TraceWriteError:
        return  # the writer kept the failure; the trace's close reports it


def _current_trace_run_id() -> str | None:
    """The run id of the trace open for this run, or None."""
    from ract.trace import sink  # noqa: PLC0415

    writer = sink.current_writer()
    run_id = getattr(writer, "run_id", None)
    return run_id.hex() if isinstance(run_id, bytes) else None


def _trace_run_id(run_id: object = None) -> str:
    """The run id its trace is filed under.

    The run's own id when it has one (``ract run`` passes its checkpoint id, which
    :func:`run_trace.trace_id_for` maps to 32 hex, so the id the operator sees finds
    the trace and a resume appends to it); else the ambient one when it is 32 hex;
    else a new one.

    The id is not bound as the ambient run id: code that compares stamps with the
    ambient id keeps the behaviour it had.
    """
    import uuid  # noqa: PLC0415

    from ract.runtime import get_current_run_id  # noqa: PLC0415
    from ract.trace.run_trace import trace_id_for  # noqa: PLC0415

    if isinstance(run_id, str) and run_id:
        return trace_id_for(run_id)
    ambient = get_current_run_id() or ""
    if len(ambient) == 32 and all(c in "0123456789abcdef" for c in ambient):
        return ambient
    return uuid.uuid4().hex


def _trusted_run(
    config_path: Path, intent: str, **kwargs: Any
) -> Rooted[ExecutionReport | Plan]:
    """Run a complete RACT cycle for *intent* (see ``_run_ract``).

    LR:: A repository's own commands and endpoints (hooks, MCP servers, the
    internal provider command, coverage and mutation gates, web retrieval)
    ran on every run with no question (S-025). Before anything is loaded,
    the repository's trust is decided: trusted, or nothing to trust, runs as
    before; otherwise a terminal is asked once per process, and anything
    else skips them with one line. A caller that already decided (headless
    runs, `--bare`) has turned them off and is not asked again.
    """
    root = Path(config_path).resolve().parent
    # The whole tree before a turn that can write, so /rewind can put back
    # what a shell command changed too (a plan or a question writes nothing; a
    # rollback writes, so it is snapshotted). The iterations of a --loop run
    # share its trace writer, and only the first one is snapshotted. It runs
    # beside the turn, so the first model request is not delayed; every write
    # waits for it (tree_snapshot.wait_for_snapshot), and it is joined here
    # when the turn ends.
    from ract import tree_snapshot
    from ract.trace import sink as _trace_sink

    snapshot = tree_snapshot.start_before_turn(
        root,
        intent,
        session_id=kwargs.get("session_id"),
        can_write=not (kwargs.get("dry_run") or kwargs.get("ask")),
        run=_trace_sink.current_writer(),
    )
    try:
        # Previous versions of the files this turn replaces (S-026). A session
        # turn binds its own and reports it in the turn summary instead.
        with undo_backup.turn(
            root, announce=lambda line: print(f"note: {line}", flush=True)
        ):
            with repository_gate(config_path):
                return _run_ract(config_path, intent, **kwargs)
    finally:
        tree_snapshot.finish_turn_snapshot(snapshot)


@contextlib.contextmanager
def repository_gate(config_path: Path | str) -> Iterator[None]:
    """Decide the repository's trust once, and load its extensions in the block only if trusted.

    Every path that builds a harness from a project's config builds it inside this
    gate: trusted (or nothing to trust) loads the repository's hooks, MCP servers and
    other commands as configured; otherwise a terminal is asked once per process, and
    anything else turns them off for the block. A caller that already decided (headless
    runs, --bare) has turned them off, and is not asked again.
    """
    if turn_context.extensions_off():
        yield
        return
    root = Path(config_path).resolve().parent
    interactive = trust.may_ask_trust()
    config_file = Path(config_path).resolve()
    try:
        allowed = trust.decide(root, interactive=interactive, config_path=config_file)
    except Exception as exc:  # noqa: BLE001
        # A decision that cannot be made is a no: the block runs with the
        # repository's commands and endpoints off.
        print(
            f"note: trust could not be decided ({exc}); this repository's own "
            "commands and endpoints are off for this run",
            file=sys.stderr,
            flush=True,
        )
        allowed = False
    if allowed:
        from ract.security.sandbox_env import trusted_repository_allowlist

        with trusted_repository_allowlist(root, config_file):
            yield
        return
    with turn_context.repository_extensions_off():
        yield


def _run_ract(
    config_path: Path,
    intent: str,
    *,
    dry_run: bool = False,
    mode: str | None = "default",
    session_id: str | None = None,
    resume: bool = False,
    force: bool = False,
    rollback: bool = False,
    project_doc: Path | str | None = None,
    yolo: bool = False,
    auto: bool = False,
    refuse_changes: bool = False,
    reload: bool = False,
    stream: bool = False,
    stream_callback: Callable[[str], None] | None = None,
    allow_load_bearing_override: bool = False,
    allow_novelty_overrun: bool = False,
    novelty_default_budget: int | None = None,
    ask: bool = False,
    profile: str | None = None,
    accept_version_change: bool = False,
    run_id: str | None = None,
    grant_pin: str | None = None,
    terminal: bool = False,
    tier3_mode: str = "ask",
    tier3_session_approvals: Any = None,
    tier3_facts: str | None = None,
    hold: dict[str, str] | None = None,
) -> Rooted[ExecutionReport | Plan]:
    """
    Run a complete RACT cycle for *intent* using the configuration at *config_path*.

    If *dry_run* is True, only planning is performed and a ``Rooted[Plan]`` is
    returned. Otherwise the plan is executed and the resulting
    ``ExecutionReport`` is enriched with a diff summary before being returned.

    Supported *mode* values: "default", "documentation", "git".

    If *session_id* is provided, the run state is persisted under
    ``.ract/sessions/{session_id}.json`` so it can be resumed with
    ``resume=True``. When resuming, the stored intent and a summary of prior
    work are prepended to the prompt.

    If *session_id* already exists and *resume* is False, the run is blocked
    unless *force* is True. This prevents accidental overwrites of prior work.

    If *rollback* is True, the pre-execution snapshot for *session_id* is
    restored and no planning or execution occurs. *rollback* requires
    *session_id*.

    If *project_doc* is provided, the document's goal and notes are prepended
    to the intent, and the document is updated with the resulting plan after
    a successful run.

    Run-mode toggles:
    - *yolo*: execute every step without approval (default behavior).
    - *auto*: prompt for approval before each step. Non-interactive callers can
      pre-approve via an approval-decisions file; otherwise risky steps are
      blocked by the auto heuristic.
    - *reload*: execute once; if successful, immediately execute the same
      intent again so the run can observe its own changes.
    - *stream*: request a streaming completion from the provider.  The
      *stream_callback* receives each content delta; the aggregated content is
      still returned in the ExecutionReport.

    With *hold* (a dict, from ``ract sketch``) each step's change is held in
    it, never applied and never reviewed here; the run refuses to write in
    place.

    With *run_id* the run keeps a checkpoint (ADR-0049 D13): which steps
    finished and which step is in progress. With *resume* and a checkpoint
    for that id, the step in progress is reset, finished steps are not run
    again and the stored plan runs without planning. Without a checkpoint,
    *resume* continues the session as before.

    Every failure path returns a ``Rooted`` error with a clear assumption rather
    than raising.
    """
    try:
        mode = _normalize_mode(mode)
    except ValueError as exc:
        return Rooted(
            value=None,
            assumption=f"Run mode '{mode}' is supported.",
            confidence=0.0,
            provenance=["ract_runner.run_ract"],
            error=str(exc),
        )

    if yolo and auto:
        return Rooted(
            value=None,
            assumption="At most one of --yolo and --auto is provided.",
            confidence=0.0,
            provenance=["ract_runner.run_ract"],
            error="--yolo and --auto are mutually exclusive.",
        )

    config_path = Path(config_path)
    if not config_path.exists():
        return Rooted(
            value=None,
            assumption="The configuration file exists and is readable.",
            confidence=0.0,
            provenance=["ract_runner.run_ract"],
            error=f"Configuration file not found: {config_path}",
        )

    if resume and not session_id:
        return Rooted(
            value=None,
            assumption="A session ID is provided when resuming.",
            confidence=0.0,
            provenance=["ract_runner.run_ract"],
            error="--resume requires --session.",
        )

    if rollback and not session_id:
        return Rooted(
            value=None,
            assumption="A session ID is provided when rolling back.",
            confidence=0.0,
            provenance=["ract_runner.run_ract"],
            error="--rollback requires --session.",
        )

    # S-016: keep RACT's .ract/ state out of the operator's git status.
    # Local exclude only; a no-op outside a git repository.
    from ract.executor.worktree import ensure_ract_dir_excluded

    ensure_ract_dir_excluded(config_path.parent)

    store = _session_store_for(config_path)
    rollback_engine = SessionRollback(config_path.parent)

    if rollback:
        assert session_id is not None  # guarded by the rollback check above
        from ract import tree_snapshot

        # The rollback writes files: the turn snapshot finishes first.
        try:
            tree_snapshot.wait_for_snapshot()
        except tree_snapshot.SnapshotWaitStopped as exc:
            return Rooted(
                value=None,
                assumption="The turn is still running.",
                confidence=0.0,
                provenance=["ract_runner.run_ract"],
                error=str(exc),
            )
        try:
            restored, missing = rollback_engine.restore(session_id)
        except SnapshotNotFoundError as exc:
            return Rooted(
                value=None,
                assumption=f"A snapshot exists for session '{session_id}'.",
                confidence=0.0,
                provenance=["ract_runner.run_ract"],
                error=str(exc),
            )
        report = ExecutionReport(
            intent=f"Rollback session '{session_id}'",
            step_results=[],
            assumptions=[
                "Pre-execution snapshot was captured before the last run.",
                f"Restored {len(restored)} file(s); {len(missing)} missing.",
            ],
            provenance={"restored": restored, "missing": missing},
            artifacts={},
        )
        return Rooted(
            value=report,
            assumption="Rollback restored files from the pre-execution snapshot.",
            confidence=1.0 if not missing else 0.8,
            provenance=["ract_runner.run_ract"],
        )
    if session_id and not resume and store.exists(session_id) and not force:
        return Rooted(
            value=None,
            assumption="An existing session is only overwritten when explicitly forced.",
            confidence=0.0,
            provenance=["ract_runner.run_ract"],
            error=(
                f"Session '{session_id}' already exists. "
                "Use --resume to continue it or --force to overwrite."
            ),
        )

    preflight = PreflightValidator(config_path)
    preflight_errors = preflight.validate()
    if preflight_errors:
        return Rooted(
            value=None,
            assumption="The configuration passes preflight validation.",
            confidence=0.0,
            provenance=["ract_runner.run_ract"],
            error=f"Preflight validation failed: {preflight_errors}",
        )

    harness_rooted = Harness.from_config_path(
        config_path,
        allow_load_bearing_override=allow_load_bearing_override,
        allow_novelty_overrun=allow_novelty_overrun,
        novelty_default_budget=novelty_default_budget,
        profile=profile or STANDARD,
    )
    if not harness_rooted.is_ok():
        return cast(
            Rooted[ExecutionReport | Plan],
            harness_rooted.with_step("ract_runner.run_ract"),
        )

    harness: Harness = harness_rooted.unwrap()
    stored_plan: Plan | None = None

    checkpoint: run_checkpoint.RunCheckpoint | None = None
    resumed_plan: Plan | None = None
    if run_id is not None and not dry_run and not ask:
        try:
            undo_backup.require_name(run_id, "run id")
        except ValueError as exc:
            return Rooted(
                value=None,
                assumption="The run id is a name.",
                confidence=0.0,
                provenance=["ract_runner.run_ract"],
                error=str(exc),
            )
        origin = _current_origin(harness.config)
        with approval_notice.bound(_notify_folder(harness), session_id):
            resumed = (
                _resume_checkpoint(
                    config_path,
                    run_id,
                    origin=origin,
                    accept_version_change=accept_version_change,
                    profile=profile,
                )
                if resume
                else None
            )
        if isinstance(resumed, Rooted):
            return resumed
        state = None
        if resumed is not None:
            state, resumed_plan = resumed
            intent = state["intent"]
        checkpoint = run_checkpoint.RunCheckpoint(
            config_path.parent,
            run_id,
            intent,
            state=state,
            origin=origin,
            profile=profile,
        )

    # The user's own message, before any summary, document or memory is added:
    # the only text of the run the advisory reviewer is sent besides the action.
    user_message = intent
    # What the session record keeps (read before this run saves over it).
    session_request = _session_request(session_id, store, user_message)

    if resume and resumed_plan is None:
        assert session_id is not None  # guarded by the resume check above
        try:
            intent, stored_plan = _resume_intent(session_id, store, intent)
        except KeyError as exc:
            return Rooted(
                value=None,
                assumption=f"Session '{session_id}' exists.",
                confidence=0.0,
                provenance=["ract_runner.run_ract"],
                error=f"Session not found: {exc}",
            )
        except SessionCorruptedError as exc:
            return Rooted(
                value=None,
                assumption=f"Session '{session_id}' is readable and valid JSON.",
                confidence=0.0,
                provenance=["ract_runner.run_ract"],
                error=f"Session corrupted: {exc}",
            )

    intent = _apply_mode_to_intent(intent, mode)

    project_doc_obj: ProjectDocument | None = None
    project_doc_prefix = ""
    if project_doc is not None:
        try:
            project_doc_obj, project_doc_prefix = _load_project_doc(project_doc)
        except FileNotFoundError as exc:
            return Rooted(
                value=None,
                assumption="The project document exists and is readable.",
                confidence=0.0,
                provenance=["ract_runner.run_ract"],
                error=str(exc),
            )
    if project_doc_prefix:
        intent = f"{project_doc_prefix}\n\n{intent}"

    memory_arena = _memory_arena_for(config_path, session_id)
    if session_id is not None:
        # V7-R09: before the memory is replayed into any prompt.
        _restore_from_session_files(store, session_id, memory_arena)

    if dry_run:
        planning_intent = intent
        if memory_arena is not None:
            memory_block = memory_arena.replay()
            if memory_block:
                planning_intent = f"{memory_block}\n\n{intent}"
        result = cast(
            Rooted[ExecutionReport | Plan],
            harness.planner.plan(planning_intent).with_step("ract_runner.dry_run"),
        )
        with turn_context.persisting() as allowed:
            if not allowed or not _snapshot_finished():
                return result  # an interrupted turn leaves no history (see below)
            if result.is_ok() and project_doc_obj is not None:
                plan = result.unwrap()
                if isinstance(plan, Plan):
                    project_doc_obj._sections["plan"] = plan.steps
                    project_doc_obj.save(str(project_doc))
            from ract import plan_mode

            if result.is_ok() and plan_mode.on():
                # V7-R20: the plan of a plan mode turn is a file in plans/.
                plan = result.unwrap()
                if isinstance(plan, Plan):
                    written = plan_mode.write(
                        config_path.parent, plan, profile=profile, intent=intent
                    )
                    if written is not None:
                        print(f"note: the plan is in {written}", flush=True)
            if memory_arena is not None:
                assert session_id is not None  # guarded by _memory_arena_for
                memory_arena.save(_memory_arena_path(config_path, session_id))
            _save_session(session_id, store, session_request, result)
        return result

    approval_callback: Callable[[Step], bool] | None = None
    # Plan approval (ADR-0049 D12): `default` mode asks once for a plan of two
    # or more steps that changes a file; with nobody to ask, it is refused.
    plan_approval: Callable[[Plan], Any] | None = None
    if refuse_changes:
        # `default` mode with nobody to ask (B-034): answers only.
        approval_callback = refuse_changes_callback
        plan_approval = refuse_plan_needing_approval
    elif auto:
        approval_callback = console_approval_callback
        plan_approval = console_plan_approval
        # Someone is at the terminal: a tier-2 tool call asks them (B-110 D6).
        # --yolo and headless runs leave it unset, so a tier-2 call is refused.
        from ract.tier2_approvals import SessionApprovals

        harness.executor.tier_2_approver = SessionApprovals(
            config_path.parent, session_id, console_tier_2_choice
        )
        # A tier-3 command asks the operator at the terminal (ADR-0048 D6);
        # --yolo and headless runs leave it unset, so tier 3 never runs there.
        harness.executor.tier_3_approver = console_tier_3_prompt
        harness.git_init_offer = console_git_init_offer
        if harness.executor.step_tools is not None:
            # Proposed -> reviewed -> applied: each hunk is asked about before
            # it reaches the files, which replaces the per-step question.
            harness.executor.proposed_reviewer = console_proposed_reviewer
            approval_callback = review_replaces_step_question(approval_callback)
    elif yolo:
        approval_callback = yolo_approval_callback
    executor = getattr(harness, "executor", None)
    if hold is not None and executor is not None:
        # A sketch (v0.7 WP10): hold the change; ract promote reviews it.
        executor.held_change = hold
        executor.proposed_reviewer = None
    if executor is not None:
        if terminal and not yolo and executor.tier_3_approver is None:
            # G-216 W4: auto-accept in a session at a terminal accepts file
            # edits without asking; a tier-3 command still asks the operator.
            executor.tier_3_approver = console_tier_3_prompt
        if terminal and not yolo and executor.tier_2_approver is None:
            # D-145: so does a tier-2 call (a commit, a branch, a control
            # file): the operator chose to accept file edits, not those.
            # Headless and --yolo leave it unset, so tier 2 is refused there.
            from ract.tier2_approvals import SessionApprovals

            executor.tier_2_approver = SessionApprovals(
                config_path.parent, session_id, console_tier_2_choice
            )
        # G-216 W1: the session's pin; every step's tier-3 context compares with it.
        executor.grant_pin = grant_pin
        executor.tier3_mode = tier3_mode
        executor.tier3_session_approvals = tier3_session_approvals
        if not dry_run and not ask:
            # S-015b: the harness signs what it writes (v4 knots only); when
            # signing cannot be built the files stay honestly unsigned.
            import uuid

            from ract import provenance_wiring
            from ract.runtime import get_current_run_id

            provenance_wiring.install(
                executor,
                config_path.parent,
                intent,
                # V7-11: the files this run signs carry its trace's run id.
                run_id=run_id
                or get_current_run_id()
                or _current_trace_run_id()
                or uuid.uuid4().hex,
            )
    if plan_approval is console_plan_approval:
        # V7-40b: the console question keeps its one-argument signature; a run
        # under a non-standard profile binds the profile to it here, so the
        # hash the operator approves -- and every approval event -- is of the
        # plan under this run's profile. The standard profile binds nothing,
        # so the bytes are the old formula's and the callback stays exactly as
        # callable as before.
        asking = (
            functools.partial(console_plan_approval, profile=profile)
            if not is_standard(profile)
            else console_plan_approval
        )
        plan_approval = _remembering_approval(
            asking, config_path, session_id, profile=profile
        )

    def _capture_snapshot(plan: Plan) -> None:
        if session_id is None:
            return
        artifact_paths = [
            config_path.parent / step.expected_artifact
            for step in plan.steps
            if step.expected_artifact
        ]
        rollback_engine.capture(session_id, artifact_paths)

    def _execute_once(plan: Plan | None = None) -> Rooted[ExecutionReport | Plan]:
        # The run's notify hooks hear each approval question it asks, and the
        # advisory reviewer (when turned on) may add a flag beside it.
        with (
            approval_notice.bound(_notify_folder(harness), session_id),
            advisory_reviewer.bound(
                getattr(harness, "config", None),
                getattr(harness, "router", None),
                user_message,
                hooks=getattr(harness, "hook_manager", None),
            ),
        ):
            return cast(
                Rooted[ExecutionReport | Plan],
                enrich_harness_run(
                    harness,
                    intent,
                    mode=mode,
                    pre_execute_callback=_capture_snapshot,
                    approval_callback=approval_callback,
                    memory_arena=memory_arena,
                    stream=stream,
                    stream_callback=stream_callback,
                    ask=ask,
                    plan_override=plan,
                    plan_approval=plan_approval,
                    skipped_steps=_approvals_for_resume(
                        config_path, session_id, resume, plan, profile
                    ),
                    tier3_facts=tier3_facts,
                ),
            )

    from ract import plan_mode

    # V7-R20: a plan the operator approved with /approve runs as it is,
    # through the plan override; it is taken once, by this run.
    try:
        approved = plan_mode.take_approved(profile)
    except plan_mode.PlanRefused as exc:
        return Rooted(
            value=None,
            assumption="The approved plan is the plan this run runs.",
            confidence=0.0,
            provenance=["ract_runner.run_ract", "plan_mode"],
            error=str(exc),
        )
    if approved is not None and resumed_plan is not None:
        return Rooted(
            value=None,
            assumption="A run runs one plan.",
            confidence=0.0,
            provenance=["ract_runner.run_ract", "plan_mode"],
            error="an approved plan cannot run as a resumed run; run it alone",
        )
    override = approved.plan if approved is not None else resumed_plan
    if approved is not None:
        # The operator approved this plan with /approve: the plan question is
        # not asked again for this run; each step still asks as its mode does.
        plan_approval = None
    if checkpoint is None:
        result = _execute_once(override)
    else:
        with run_checkpoint.recording(checkpoint):
            result = _execute_once(override)
        if result.is_ok():
            checkpoint.complete()
    # LR:: An interrupted turn's worker can still be waiting on the model
    # when the prompt is back; when the reply finally arrives, nothing from
    # it may be kept. Without this the late worker saved the interrupted
    # intent into the session history, the memory arena and the project
    # document (G-027). The check runs under the session's write lock, so
    # it cannot race the next turn's write (G-029).
    with turn_context.persisting() as allowed:
        if not allowed or not _snapshot_finished():
            return result
        if result.is_ok() and project_doc_obj is not None:
            value = result.unwrap()
            if isinstance(value, ExecutionReport):
                project_doc_obj._sections["plan"] = [
                    sr.step for sr in value.step_results
                ]
            elif isinstance(value, Plan):
                project_doc_obj._sections["plan"] = value.steps
            project_doc_obj.save(str(project_doc))

    if reload and result.is_ok():
        second = _execute_once()
        if not second.is_ok():
            return second

    with turn_context.persisting() as allowed:
        if not allowed or not _snapshot_finished():
            return result
        if memory_arena is not None:
            assert session_id is not None
            memory_arena.save(_memory_arena_path(config_path, session_id))
        _save_session(session_id, store, session_request, result)
    return result


# RACT v0.7.2 - Evidence and Replay
