from __future__ import annotations


import os
import shutil
from collections.abc import Callable
from typing import Any, cast

from ract import advisory_reviewer, approval_notice, question_gate
from ract.cell_wrap import wrap_cells, wrap_exact
from ract.console_interrupt import read_line
from ract.manager import Plan, Step


ConsoleApprovalCallback = Callable[[Step], bool]

# How long a prompt whose read ended with EOF waits for a Ctrl-C's cancel to
# arrive before it reports its result (adjudication row 6).
_CTRL_C_GRACE_SECONDS = 0.5


def _read(prompt: str) -> str:
    """The console answer to a question; the first Ctrl-C never answers it.

    A Ctrl-C ends the console read with EOF. When it was the first press of a
    turn (a stop request, nothing aborted), the question is asked again: the
    answer stays the operator's, and the turn stops at its next checkpoint
    after it. A second press (the hard stop) or a closed input ends the read
    with EOF as before.
    """
    from ract.console_interrupt import read_answer

    # Keys typed while the step in hand was running sit in the console buffer;
    # they must never answer a question the operator has not seen yet (the
    # policy-hook ask and the shell escape drop the buffer for the same
    # reason). Dropping is best effort: a console it cannot flush keeps its
    # keys, and the read goes on.
    from ract.hook_system import _drop_typed_ahead

    # A process RACT started (it carries the run marker) never answers an
    # approval, even when it holds the person's console (terminal_gate).
    if "RACT_RUN_ID" in os.environ:
        raise EOFError("no person at a terminal")
    _drop_typed_ahead()
    return read_answer(prompt, reader=read_line)


def _terminal_width() -> int:
    """The terminal's columns, between 40 and 80 (the same rule as the REPL)."""
    return max(40, min(80, shutil.get_terminal_size((80, 24)).columns))


def tool_call_lines(tool_call: dict, width: int) -> list[str]:
    """An MCP tool call as an approval screen shows it: the qualified name and every argument.

    The arguments are the call's whole JSON, escaped (control, direction,
    zero-width, format and tag characters shown as escapes) and wrapped to
    *width*; nothing is cut, so text after padding is on screen too.
    """
    import json as _json

    from ract.mcp_tool_pins import hard_wrap
    from ract.session_events import screen_text

    name = screen_text(str(tool_call.get("name", "")))
    try:
        args = _json.dumps(
            tool_call.get("arguments", {}),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
    except (TypeError, ValueError):
        args = repr(tool_call.get("arguments", {}))
    lines = hard_wrap(f"MCP tool: {name}", width)
    lines.append("arguments:")
    for line in args.split("\n"):
        lines.extend(hard_wrap(f"  {screen_text(line)}", width))
    return lines


def _call_text(name: str, arguments: object) -> str:
    """A tool id and its arguments, as one text for the advisory reviewer."""
    import json as _json

    try:
        args = _json.dumps(arguments, indent=2, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        args = repr(arguments)
    return f"tool: {name}\narguments: {args}"


def _step_action(step: Step) -> str:
    """The step as its question shows it, for the advisory reviewer."""
    if step.tool_call is not None:
        call = step.tool_call
        return _call_text(str(call.get("name", "")), call.get("arguments", {}))
    return f"{step.action} -> {step.expected_artifact or 'answer, no file written'}"


def console_approval_callback(step: Step) -> bool:
    """Prompt the operator for approval before executing *step*.

    LR:: This is intentionally simple: it reads a single line from stdin and
    accepts 'y' or 'yes' (case-insensitive). It is meant for interactive
    terminal use; non-interactive callers should pre-approve steps or use
    yolo mode.

    A step that only answers (no file, no tool) writes nothing and is not
    asked about (B-034 `default` mode asks before changes, not questions).
    A turn already cancelled is not asked: the step is not approved.
    """
    if not step.expected_artifact and step.tool_call is None:
        return True
    from ract import turn_context

    if turn_context.cancelled():
        return False
    approval_notice.requested("step")
    if step.tool_call is not None:
        # The call itself is shown, not only the model's words for it.
        for line in tool_call_lines(step.tool_call, max(_terminal_width() - 1, 20)):
            print(line)
    # The advisory reviewer can only add a line here; the question is asked anyway.
    advisory_reviewer.show("step", _step_action(step))
    question = (
        f"Approve step: [{step.provider_hint}] {step.action} "
        f"-> {step.expected_artifact or 'answer, no file written'}? [y/N]:"
    )
    # The question wraps to the terminal width; the answer goes on the last line (B-041c).
    # Three columns stay free there, so the prompt and a one-character answer fit (package H).
    # By terminal columns (package I): a wide character is two columns.
    lines = wrap_cells(question, max(_terminal_width() - 3, 20))
    for line in lines[:-1]:
        print(line)
    question_gate.open_question()
    try:
        response = _read(f"{lines[-1]} ").strip().lower()
    except EOFError:
        # A Ctrl-C ends this read with EOF just before the turn is cancelled;
        # let the cancel arrive, so the step ends skipped rather than failed.
        from ract import turn_context

        turn_context.cancelled_within(_CTRL_C_GRACE_SECONDS)
        return False
    except KeyboardInterrupt:
        # Ctrl-C at the prompt: end the line first, so the next output does not print onto it.
        print()
        raise
    finally:
        question_gate.close_question()
    return response in {"y", "yes"}


def _tier_2_change(name: str, args: object) -> list[str]:
    """The exact change a tier-2 call asks for, as lines (ADR-0047 D6)."""
    from ract.redaction import redact

    fields: dict[str, Any] = getattr(args, "model_dump", lambda: {})()
    lines = [f"{name} {fields.get('path') or ''}".rstrip()]
    if fields.get("destination"):
        lines.append(f"  to {fields['destination']}")
    for key, mark in (("content", "+"), ("old", "-"), ("new", "+"), ("patch", "")):
        text = fields.get(key)
        if isinstance(text, str):
            body = redact(text).splitlines()
            lines += [f"  {mark}{line}" for line in body[:40]]
            if len(body) > 40:
                lines.append(f"  ... {len(body) - 40} more lines")
    return lines


def git_screen_lines(name: str, args: object, width: int) -> list[str] | None:
    """the screen for a tier-2 git call (B-225), with the command quoted, or None.

    The commit, branch and worktree questions are the slice (f) screens; the
    exact command stays on them, quoted (G-239 D8). ``git_add`` has no screen
    and keeps ``question_lines``.
    """
    import shlex

    from ract.tools.git_tools import command_for
    from ract.ui import git_screens

    # B-184: the command as it runs, every character kept; wrap_cells would
    # fold a run of spaces in a quoted message into one.
    command = wrap_exact(
        "command: " + git_screens.visible_text(shlex.join(command_for(name, args))),
        width,
        subsequent_indent="    ",
    )
    if name == "git_commit":
        staged = getattr(args, "_staged", None)
        files = tuple(path for _status, path, _a, _d in staged.files) if staged else ()
        lines = git_screens.commit_prompt_lines(
            git_screens.CommitRequest(str(getattr(args, "message", "")), files), width
        )
        return lines[:1] + command + lines[1:]
    if name == "git_branch":
        lines = git_screens.branch_prompt_lines(
            "create", str(getattr(args, "name", "")), width
        )
        return lines[:1] + command + lines[1:]
    if name == "git_worktree" and getattr(args, "action", "") == "add":
        where = f".ract/worktrees/{getattr(args, 'name', '')}"
        lines = git_screens.worktree_prompt_lines(where, width)
        return lines[:1] + command + lines[1:]
    return None


def console_tier_2_choice(name: str, args: object, note: str = "") -> str:
    """Ask the operator before a tier-2 tool call: "once", "session" or "deny".

    LR:: ADR-0047 D6, ADR-0048 D6. The call touches a control or
    executable-configuration file. The change is shown as it would be
    written, with control characters made visible; "y" allows it once, "s"
    allows writes to the same files for the rest of this session (in memory
    only, ``tier2_approvals``), anything else refuses. *note* says why a
    resumed session is asked again. A model's words never reach this answer:
    the question is read from the console.
    """
    from ract.session_events import screen_text

    width = max(_terminal_width() - 3, 20)
    approval_notice.requested("tier2")
    if note:
        _print_wrapped(note)
    if name.startswith("git_"):
        # B-115 (D8): a git tool shows the exact command and is asked once per call.
        # G-239 D8: quoted, with the staged files and the secret scan's result.
        from ract.tools.git_tools import question_lines

        screen = git_screen_lines(name, args, width)
        if screen is not None:
            # B-225: the slice (f) screen, which names its own choices.
            for line in screen:
                print(line)
            prompt = "answer [y/N]: "
        else:
            _print_wrapped(
                "Tier 2: RACT would run this git command in the step's worktree:"
            )
            for line in question_lines(name, args):
                # B-184: the command as it runs, every character kept and escaped.
                for part in wrap_exact(screen_text(line, backslashes=True), width):
                    print(f"  {part}")
            prompt = "Run it once? [y/N]: "
        advisory_reviewer.show("tier2", "\n".join(question_lines(name, args)))
        question_gate.open_question()
        try:
            response = _read(prompt).strip().lower()
        except EOFError:
            return "deny"
        finally:
            question_gate.close_question()
        return "once" if response in {"y", "yes"} else "deny"
    _print_wrapped(
        "Tier 2: this change touches a control or executable-configuration "
        "file. The change:"
    )
    for line in _tier_2_change(name, args):
        # B-184: the change as written: indentation, double spaces and tabs kept.
        for part in wrap_exact(screen_text(line, backslashes=True), width):
            print(part)
    _print_wrapped(
        "y allows it once, s for this session (this exact path only), N refuses"
    )
    advisory_reviewer.show("tier2", "\n".join(_tier_2_change(name, args)))
    question_gate.open_question()
    try:
        response = _read("Allow this change? [y/s/N]: ").strip().lower()
    except EOFError:
        return "deny"
    except KeyboardInterrupt:
        print()
        raise
    finally:
        question_gate.close_question()
    if response in {"y", "yes"}:
        return "once"
    if response in {"s", "session"}:
        return "session"
    return "deny"


def console_tier_2_callback(name: str, args: object) -> bool:
    """The tier-2 question with no session to remember an answer in: True to allow."""
    return console_tier_2_choice(name, args) in {"once", "session"}


def _file_change(path: str, before: bytes | None, after: bytes | None) -> str:
    """A proposed file change as a unified diff, for the advisory reviewer."""
    from ract.review.stage import unified_diff

    def text(data: bytes | None) -> str | None:
        return None if data is None else data.decode("utf-8", "replace")

    if after is None:
        return f"delete {path}"
    return f"write {path}\n" + unified_diff(path, text(before), cast(str, text(after)))


def console_proposed_reviewer(path: str, before: bytes | None, after: bytes | None):
    """Ask about each hunk a step proposes for *path*, at the console (B-110 D6).

    The answers are read from the console only; a model's text never answers.
    End of input raises ``ReviewStopped`` and nothing from the step is applied.
    """
    from ract.review_hunks import review_proposed_file

    width = _terminal_width()
    reviewed: list[bool] = []

    def ask(question: str) -> str | None:
        # One notice per run: the review of a run's files is one approval,
        # asked hunk by hunk; a review with nothing to ask sends none.
        approval_notice.requested("review", once=True)
        if not reviewed:
            # The advisory reviewer sees the file's whole change once, at its
            # first question; a file with nothing to ask is not reviewed.
            reviewed.append(True)
            advisory_reviewer.show("review", _file_change(path, before, after))
        lines = wrap_cells(question, max(width - 3, 20)) or [""]
        for line in lines[:-1]:
            print(line)
        question_gate.open_question()
        try:
            return _read(f"{lines[-1]} ")
        except EOFError:
            return None
        finally:
            question_gate.close_question()

    return review_proposed_file(path, before, after, ask, print, width)


def _external_content_line(facts: dict) -> None:
    """V7-R09: why this question is asked every time, when that is why.

    The line is ``external_content.question_line()``, whose origins were
    escaped once when they were noted; it is not escaped again here.
    """
    if facts.get("external_content"):
        _print_wrapped(f"  {facts['external_content']}", "    ")


def _tier_3_answer(facts: dict) -> None:
    """The rule, the follows line and the notes, shared by both screens."""
    from ract.session_events import safe_text

    _print_wrapped(
        f"  rule: {safe_text(str(facts.get('rule') or 'none'))} "
        f"({safe_text(str(facts.get('why', '')))})",
        "    ",
    )
    if facts.get("follows"):
        # B-149: one line, before the notes.
        _print_wrapped(f"  {safe_text(str(facts['follows']))}", "    ")
    _external_content_line(facts)
    for note in facts.get("notes") or []:
        _print_wrapped(f"  note: {safe_text(str(note))}", "    ")


def console_tier_3_prompt(facts: dict) -> bool | str:
    """Ask the operator before a tier-3 command runs (ADR-0048 D6). True on yes.

    B-113: where a session answer is offered (``session_choice``), ``s``
    returns ``"session"``; a changed entry point is shown first with the
    screen, and then only once or no is offered.

    LR:: The prompt shows the full argv with control characters made
    visible, the resolved executable, the folder, network on or off and
    that no sandbox confines it here; the model's reason is labeled as the
    model's. Only "y" or "yes" typed at the console runs it, once.
    """
    # B-225 part 3: a web_fetch approval is not a command; it renders the
    # network screen (the host, the allowlist match, the size cap, the
    # follows line) and keeps the same once/session/no answer flow.
    approval_notice.requested("tier3")
    if facts.get("url") and str((facts.get("argv") or [None])[0]) == "web_fetch":
        from ract.ui.network_screens import FetchRequest, fetch_prompt_lines

        fetch = FetchRequest(
            url=str(facts["url"]),
            host=str(facts.get("host") or ""),
            allowlist_match=(
                str(facts["allowlist_match"]) if facts.get("allowlist_match") else None
            ),
            size_cap_kib=int(facts.get("size_cap_kib") or 0),
            follows_external=bool(facts.get("follows_external")),
        )
        width = max(_terminal_width() - 3, 20)
        for line in fetch_prompt_lines(
            fetch, width, session_choice=bool(facts.get("session_choice"))
        ):
            print(line)
        _external_content_line(facts)
    else:
        return _console_command_tier_3_prompt(facts)
    advisory_reviewer.show("tier3", f"web_fetch {facts['url']}")
    return _tier_3_read_answer(bool(facts.get("session_choice")))


def _tier_3_action(facts: dict) -> str:
    """The command as its question shows it, for the advisory reviewer."""
    argv = [str(a) for a in facts.get("argv", [])]
    return _call_text("command", {"argv": argv, "cwd": str(facts.get("cwd", ""))})


def _tier_3_read_answer(session: bool) -> bool | str:
    """The once/session/no question, shared by both tier-3 screens."""
    question_gate.open_question()
    try:
        response = (
            (
                _read("Run it? [y once, s session, N]: ")
                if session
                else _read("Run it once? [y/N]: ")
            )
            .strip()
            .lower()
        )
    except EOFError:
        return False
    except KeyboardInterrupt:
        print()
        raise
    finally:
        question_gate.close_question()
    if session and response in {"s", "session"}:
        return "session"
    return response in {"y", "yes"}


def _console_command_tier_3_prompt(facts: dict) -> bool | str:
    """The command screen for a tier-3 command approval (B-112, B-113)."""
    from ract.ui.command_screens import CommandRequest, approval_prompt_lines

    request = CommandRequest(
        argv=tuple(str(a) for a in facts.get("argv", [])),
        executable=str(facts.get("executable") or "not resolved"),
        cwd=str(facts.get("cwd", "")),
        network=str(facts.get("network", "off")).startswith("on"),
        sandbox_enforced=str(facts.get("sandbox", "")).startswith("enforced"),
        limits=(
            f"wall {facts['timeout_s']} s; processes, memory and CPU not enforced "
            "on this machine"
            if facts.get("timeout_s")
            else ""
        ),
        reason=str(facts.get("reason") or ""),
    )
    width = max(_terminal_width() - 3, 20)
    session = bool(facts.get("session_choice"))
    from ract.ui.allow_screens import EntryPointChange, entry_point_question_lines

    for path, why in facts.get("entry_points") or []:
        for line in entry_point_question_lines(
            EntryPointChange(str(path), str(why)), width
        )[:-1]:
            print(line)
    for line in approval_prompt_lines(
        request,
        width,
        choices=(
            "y runs it once, s for this session (this exact command only), N refuses"
            if session
            else "y runs it once, N refuses"
        ),
    ):
        print(line)
    _tier_3_answer(facts)
    advisory_reviewer.show("tier3", _tier_3_action(facts))
    return _tier_3_read_answer(session)


def console_git_init_offer(command: str, count: int, left_out: list[str]) -> bool:
    """Offer ``git init`` at the console, as a tier-2 action (B-110 D6). True on yes."""
    from ract.ui.workspace_screens import not_git_offer_lines

    # the view (B-110): the exact command as a tier-2 action, the
    # sensitive names left out, then the choice; the file count first.
    approval_notice.requested("git_init")
    _print_wrapped(
        f"Tier 2: {count} file{'s' if count != 1 else ''} would be committed."
    )
    lines = not_git_offer_lines(command, left_out, max(_terminal_width() - 3, 20))
    for line in lines[:-1]:
        print(line)
    question_gate.open_question()
    try:
        response = _read(lines[-1] + " ").strip().lower()
    except EOFError:
        return False
    except KeyboardInterrupt:
        print()
        raise
    finally:
        question_gate.close_question()
    return response in {"y", "yes"}


def review_replaces_step_question(
    base: ConsoleApprovalCallback,
) -> ConsoleApprovalCallback:
    """The per-step question, skipped for a step that writes a file (B-110 D6).

    With proposed changes reviewed hunk by hunk before they are applied, the
    review is the question for a file step; a tool call still asks first.
    """

    def callback(step: Step) -> bool:
        if step.expected_artifact and step.tool_call is None:
            return True
        return base(step)

    return callback


def _plan_steps(plan: Plan) -> list:
    """The plan as the approval checklist numbers it (ADR-0049 D12)."""
    from ract.ui.plan_approval_view import Step as PlanStep

    return [
        PlanStep(
            n=n,
            action=step.action,
            target=None
            if getattr(step, "agent", False)
            else (step.expected_artifact or None),
            agent=bool(getattr(step, "agent", False)),
        )
        for n, step in enumerate(plan.steps, start=1)
    ]


def _print_wrapped(text: str, more: str = "") -> None:
    """Print a console message wrapped to the terminal width (package 2: no line runs past it).

    *more* starts every line after the first, so a wrapped value stays under its label.
    """
    for line in wrap_cells(
        text, max(_terminal_width() - 3, 20), subsequent_indent=more
    ):
        print(line)


def _edit_step(steps: list, n: int, plan_gate):
    """Ask for the new text of step ``n`` and apply it (D12). Returns (steps, error).

    With no project root at the console, a path the new text names must already be in the plan:
    any other path is refused.
    """
    # The question gate silences the heartbeat while the operator answers (BUILDER's package 2 handoff).
    question_gate.open_question()
    try:
        text = _read(f"new text for step {n}: ")
    except EOFError:
        return steps, "no new text was given; the step is unchanged"
    finally:
        question_gate.close_question()
    edited, error = plan_gate.apply_edit(
        steps,
        n,
        text,
        check_path=lambda path: (
            f"{path} is not in the plan and the console cannot check it"
        ),
    )
    if error is not None:
        return steps, error
    return edited, None


def console_plan_approval(plan: Plan, *, profile: str | None = None):
    """Show the plan once and read the operator's answer before any step runs (D12).

    Returns None when the plan needs no question (fewer than two steps, or no
    step that changes a file); otherwise the ``plan_gate.Resolution``:
    approved (with the steps kept and skipped) or refused (cancel). An answer
    that is not understood asks again. The text typed is never run; the
    plan's own text is shown through ``safe_text``.

    *profile* is the run's profile (V7-40b), bound by the caller when the
    callback is made: a run binds ``--profile`` to it, so the callback's
    signature stays one argument. The announced hash is of the plan under
    that profile; a caller that passes none hashes the standard way, so every
    existing call works as before.
    """
    from dataclasses import replace

    from ract import plan_gate, turn_context
    from ract.session_events import safe_text
    from ract.ui.plan_approval_view import screen_lines

    steps = _plan_steps(plan)
    if not plan_gate.approval_needed(steps, mode="default"):
        return None
    approval_notice.requested("plan")
    turn_context.report(
        "plan.approval_requested",
        plan_gate.approval_requested_payload(steps, profile=profile),
    )

    from ract.ui.plan_approval_view import QUESTION

    def screen(current: list) -> tuple[list[str], int]:
        """The screen's lines and how many of them are the question.

        On a narrow screen the question wraps, and every line of it is shown
        before the answer is read, not only the last one; both counts come
        from the one width.
        """
        shown = [
            replace(
                step,
                action=safe_text(step.action),
                target=safe_text(step.target) if step.target else None,
            )
            for step in current
        ]
        width = max(_terminal_width() - 3, 20)
        return screen_lines(shown, width), len(wrap_cells(QUESTION, width))

    lines, asked = screen(steps)
    advisory_reviewer.show(
        "plan",
        "\n".join(
            f"{step.n}. {step.action}" + (f" -> {step.target}" if step.target else "")
            for step in steps
        ),
    )
    edited_n: int | None = None
    while True:
        # The gate holds heartbeat lines and type-ahead from the first line
        # of the question on.
        question_gate.open_question()
        for shown_line in lines[-asked:-1]:
            print(shown_line)
        try:
            line = _read(f"{lines[-1]} ")
        except EOFError:
            # Nobody can answer, or a Ctrl-C ended the read: nothing runs.
            turn_context.cancelled_within(_CTRL_C_GRACE_SECONDS)
            line = "cancel"
        finally:
            question_gate.close_question()
        outcome = plan_gate.resolve_answer(steps, line)
        if outcome.kind == "edit":
            # D12: the new text is one line, checked for new paths; the plan is shown again.
            steps, error = _edit_step(steps, cast(int, outcome.n), plan_gate)
            if error is None:
                edited_n = outcome.n
                # L-196 point 5: the edited plan is announced again, with its new hash.
                # B-195 (a): in the shape of plan.proposed: the plan's assumption,
                # confidence and planned stay, the steps are the edited ones.
                from ract.session_events import plan_event_data

                turn_context.report(
                    "plan.proposed",
                    {
                        **plan_event_data(plan),
                        "steps": plan_gate.approval_requested_payload(
                            steps, profile=profile
                        )["steps"],
                    },
                )
                turn_context.report(
                    "plan.approval_requested",
                    plan_gate.approval_requested_payload(steps, profile=profile),
                )
                lines, asked = screen(steps)
                for shown_line in lines[:-asked]:
                    print(shown_line)
            else:
                _print_wrapped(error)
            continue
        if outcome.kind != "ask_again":
            break
        _print_wrapped(cast(str, outcome.error))
    # L-196 point 1: the whole plan as approved, edits included, is what the run takes.
    outcome = replace(outcome, shown=list(steps))
    if outcome.kind == "refused":
        answer = "cancel"
    else:
        answer = "skip" if outcome.skipped else "approve"
    turn_context.report(
        "plan.approval_answered",
        plan_gate.answered_payload(
            steps, answer, outcome, edited=edited_n, profile=profile
        ),
    )
    return outcome


def refuse_plan_needing_approval(plan: Plan):
    """Headless ``default``: a plan that needs approval is refused before any step (D12).

    Returns a refused ``plan_gate.Resolution`` naming ``--accept-edits``, or None.
    """
    from ract import plan_gate

    sentence = plan_gate.headless_refusal(_plan_steps(plan), mode="default")
    if sentence is None:
        return None
    # The refused plan is a denial the result lists, as every approval
    # nobody could answer is.
    targets = [
        step.expected_artifact
        for step in plan.steps
        if step.expected_artifact and not getattr(step, "agent", False)
    ]
    n = len(plan.steps)
    approval_notice.unanswered(
        "plan",
        f"a plan of {n} step{'s' if n != 1 else ''} that changes "
        + (", ".join(targets) if targets else "files"),
    )
    return plan_gate.Resolution("refused", error=sentence)


def auto_approval_callback(step: Step) -> bool:
    """Auto-approve low-risk steps; block high-risk ones.

    Risk is crudely guessed from the action text. This is a fallback when no
    interactive terminal is available and the user still wants some gating.
    """
    risky = {"delete", "remove", "drop", "rm", "exec", "eval", "shell"}
    action_lower = step.action.lower()
    return not any(word in action_lower for word in risky)


def refuse_changes_callback(step: Step) -> bool:
    """`default` mode with no terminal to ask: answers run, changes do not (B-034).

    A headless run (`ract -p`) cannot ask before a change, so it refuses
    every step that writes a file or calls a tool. `--accept-edits` is the
    operator's way to let such a run change files.

    B-139: an agent step (B-137) names no artifact and no tool call, and may
    change any file through the step loop, so it is refused here too, not
    only at plan approval, which a replayed plan skips.
    """
    if getattr(step, "agent", False):
        allowed = False
    else:
        allowed = not step.expected_artifact and step.tool_call is None
    if not allowed:
        # The refusal is listed in the result's denials (headless contract).
        target = "" if getattr(step, "agent", False) else step.expected_artifact
        # The file first, so the cut never takes it.
        approval_notice.unanswered(
            "step", (f"{target}: " if target else "") + step.action
        )
    return allowed


def yolo_approval_callback(_step: Step) -> bool:
    """Always approve. Used in yolo mode."""
    return True


# RACT v0.6.0 - Interactive Session
