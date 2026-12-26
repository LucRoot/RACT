"""Render session events for a person reading a terminal or a log.

LR:: The renderer is the only thing that turns session events into text.
``PlainRenderer`` is the reference implementation: line-oriented, no cursor
movement, no color, ASCII markers. It is what non-terminals, ``TERM=dumb``,
screen-reader mode and pipes get, and it is the fallback when an interactive
renderer cannot run. An interactive renderer (B-030 decides the toolkit)
implements the same ``Renderer`` protocol, so the choice is a swap.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, cast

from rich.cells import cell_len

from ract import question_gate
from ract.cell_wrap import wrap_cells
from ract.diff_render import draw_turn_diff
from ract.profiles import is_standard
from ract.session_events import SessionEvent, safe_text
from ract.turn_summary import describe_change
from ract.undo_backup import previous_version, require_name, turns_dir

# The turn summary draws at most this many files' diffs (B-014b).
_DIFF_FILES = 20
# A file over this many bytes is named, not read (G-146).
_MAX_DIFF_BYTES = 8 * 1024 * 1024

# B-053a: a plan of this many steps or more prints the checklist block.
CHECKLIST_MIN_STEPS = 2
_MARKS = {
    "pending": "[ ]",
    "running": "[>]",
    "done": "[x]",
    "failed": "[!]",
    "refused": "[!]",
    "skipped": "[-]",
    "interrupted": "[~]",
}
# The harness's word for each outcome. An outcome outside this map is shown as is.
_VERDICTS = {
    "done": "passed",
    "failed": "failed",
    "refused": "refused",
    "skipped": "skipped",
    "interrupted": "interrupted",
}
_MAX_FILE_CHARS = 40

# A resumed run's step action starts with the resume summary (ract_runner._resume_intent).
_RESUME_START = "Resuming session '"
_NEW_LINE_SEP = "\n\nThis request: "
_NO_NEW_LINE_SEP = "Continue with original intent: "


def shown_step_title(action: str) -> str:
    """The title a person reads for a step. The model still gets the whole action.

    A resumed run's action carries the resume summary; show the user's own
    request instead: the text after the first "This request: " line, or after
    "Continue with original intent: " when no new line was typed. The first
    separator is the one RACT added, so a request that repeats the words still
    shows in full. Any other action is returned unchanged.
    """
    if not action.startswith(_RESUME_START):
        return action
    if _NEW_LINE_SEP in action:
        return action.split(_NEW_LINE_SEP, 1)[1]
    if _NO_NEW_LINE_SEP in action:
        return action.split(_NO_NEW_LINE_SEP, 1)[1]
    return action


# The plain renderer prints the first heartbeat after 2 s and then one every
# 10 s. A line every 2 s would be the right sign of life for a person
# watching, but in a log or for a screen reader it is noise; the interactive
# renderer updates a single status row every 2 s instead.
_PLAIN_HEARTBEAT_EVERY_MS = 10_000


class Renderer(Protocol):
    def on_event(self, event: SessionEvent) -> None: ...

    def close(self) -> None: ...


class PlainRenderer:
    """Line-oriented rendering of session events."""

    def __init__(
        self,
        write: Callable[[str], Any],
        *,
        show_reasoning: bool = False,
        width: int = 80,
        wrap: bool = False,
        labels: bool = False,
        project: Path | None = None,
    ) -> None:
        self._write = write
        self._show_reasoning = show_reasoning
        self._width = width
        # Hunks kept per path in this turn's review, for the apply line (L-298).
        self._kept_hunks: dict[str, int] = {}
        # Opt-in: the REPL wraps to the terminal; headless output is unchanged (B-041c).
        self._wrap = wrap
        # The project folder the turn changed: the diff block reads its files
        # from here, and only from here (B-014b). None draws no diff block.
        self._project = project
        # Plain mode (B-041b): the answer block starts with "ract: " and its
        # continuation lines are indented by two spaces.
        self._labels = labels
        self._label_due = False
        self._indent_due = False
        # Step records for the checklist, keyed by step number; None for a
        # one-step plan, which keeps the short lines.
        self._checklist: dict[Any, dict[str, Any]] | None = None
        self._stop_requested = False
        # The provenance warning is printed once per session (D7); the turn summary still counts.
        self._provenance_shown = False
        self._mid_line = False
        self._last_heartbeat_ms = -1
        self._reasoning_chars = 0
        # (channel, path) of the text being written, so a file's content is
        # introduced by its name and never runs into answer text (UX-11).
        self._text_target: tuple[str, str | None] | None = None
        # Facts gathered during the turn for its summary (B-038).
        self._plan: dict[str, Any] = {}
        self._cost: dict[str, Any] = {}
        self._wrote_file = False
        self._labelled_summary = False

    # -- helpers

    def _line(self, text: str) -> None:
        # Package I: an escape byte in any line is replaced here too, not only at the event sources.
        text = safe_text(text)
        if self._mid_line:
            self._write("\n")
            self._mid_line = False
        for piece in self._fit(text) if self._wrap else [text]:
            self._write(piece + "\n")

    def _line_items(self, items: list[str]) -> None:
        """Items joined by " | ", folded only between items (J5: "T3 off" stays whole)."""
        text = " | ".join(items)
        if not self._wrap or cell_len(safe_text(text)) <= self._width:
            self._line(text)
            return
        current = ""
        for item in items:
            candidate = f"{current} | {item}" if current else item
            if current and cell_len(safe_text(candidate)) > self._width:
                self._line(current)
                current = f"  | {item}"
            else:
                current = candidate
        self._line(current)

    def _fit(self, text: str) -> list[str]:
        """The text as lines no wider than the renderer's width (B-041c).

        A longer line wraps at a word boundary. Continuation lines keep the
        line's own indent and add two spaces, so the wrapped text reads as one item.
        """
        if cell_len(text) <= self._width:
            return [text]
        indent = len(text) - len(text.lstrip(" "))
        pad = " " * indent
        # Columns, not characters: a wide character is two columns (package I).
        pieces = wrap_cells(
            text.strip(" "),
            self._width,
            initial_indent=pad,
            subsequent_indent=pad + "  ",
        )
        return pieces or [text]

    def __call__(self, event: SessionEvent) -> None:
        self.on_event(event)

    def close(self) -> None:
        if self._mid_line:
            self._write("\n")
            self._mid_line = False

    # -- dispatch

    def on_event(self, event: SessionEvent) -> None:
        handler = getattr(self, "_on_" + event.kind.replace(".", "_"), None)
        if handler is not None:
            handler(event.data)

    def _on_session_started(self, d: dict[str, Any]) -> None:
        # None is the event's value for a model or provider no config named (D11).
        model = d.get("model") or "no model"
        provider = d.get("provider") or "no provider"
        items = [f"RACT session {model} via {provider}"]
        if d.get("branch"):
            items.append(str(d["branch"]))
        # B-111: the grant's own words (ADR-0048 D3) when the session sends them.
        tier = d.get("tier3_status") or f"T3 {d.get('tier3', 'off')}"
        items += [str(d.get("mode", "default")), str(tier)]
        # B-084: the context window and the session id when the event knows them.
        if isinstance(d.get("context_limit"), int):
            items.append(f"context {d['context_limit']:,} tokens")
        if d.get("session_id"):
            items.append(f"session {safe_text(str(d['session_id']))}")
        # V7-40b: the run's profile, shown only when it is not the standard
        # one; the standard profile is what a run with no flag already is.
        profile = d.get("profile")
        if not is_standard(profile if isinstance(profile, str) else None):
            items.append(f"(profile: {safe_text(str(profile))})")
        self._line_items(items)

    def _on_session_resumed(self, d: dict[str, Any]) -> None:
        self._line(
            f"resumed session {d.get('resumed_from', '?')} ({d.get('turns', 0)} earlier turns)"
        )

    def _on_mode_changed(self, d: dict[str, Any]) -> None:
        self._line(f"mode: {d.get('mode')} | T3 {d.get('tier3')}")

    def _on_session_ended(self, d: dict[str, Any]) -> None:
        return  # the prompt disappearing says it; a line here is noise

    def _on_session_rewound(self, d: dict[str, Any]) -> None:
        skipped = d.get("skipped") or []
        self._line(
            f"rewound to turn {d.get('to_turn')} ({d.get('scope')}): "
            f"{d.get('restored', 0)} restored, {len(skipped)} skipped"
        )
        for item in skipped:
            self._line(f"  skipped: {item.get('path')} ({item.get('reason')})")

    def _on_checkpoint_created(self, d: dict[str, Any]) -> None:
        # A snapshot taken is said by /rewind; one not taken is said now.
        if d.get("taken") is not True:
            self._line(
                f"note: no snapshot before this turn: {d.get('reason')}; "
                "/rewind cannot go back to it"
            )

    def _on_input_queued(self, d: dict[str, Any]) -> None:
        self._line(f"  queued ({d.get('position')}): {d.get('text', '')}")

    def _on_input_withdrawn(self, d: dict[str, Any]) -> None:
        self._line(f"  queued item {d.get('position')} taken back")

    def _on_turn_started(self, d: dict[str, Any]) -> None:
        self._last_heartbeat_ms = -1
        self._reasoning_chars = 0
        self._text_target = None
        self._plan = {}
        self._cost = {}
        self._checklist = None
        self._stop_requested = False
        self._wrote_file = False
        self._labelled_summary = False
        if d.get("queued"):
            self._line(f"running queued: {d.get('input', '')}")

    def _on_turn_interrupting(self, d: dict[str, Any]) -> None:
        if d.get("stage") == "checkpoint":
            # V7-X1c: the first Ctrl-C; the call in hand finishes and is kept.
            self._line("interrupted at the next checkpoint")
            self._line(
                "  what is running now finishes and is kept; Ctrl-C again stops at once"
            )
            return
        self._stop_requested = True
        self._line("stopping...")
        if not d.get("cancellable", True):
            self._line("  the model call is still finishing and will write nothing")

    def _on_plan_proposed(self, d: dict[str, Any]) -> None:
        self._plan = dict(d)
        steps = d.get("steps") or []
        if len(steps) >= CHECKLIST_MIN_STEPS:
            self._start_checklist(d, steps)
            return
        confidence = d.get("confidence")
        conf = (
            f", confidence {confidence:.2f}"
            if isinstance(confidence, (int, float))
            else ""
        )
        self._line(f"Plan: {len(steps)} step{'s' if len(steps) != 1 else ''}{conf}")
        if d.get("assumption"):
            self._line(f"  assumes: {d['assumption']}")
        for step in steps:
            target = f" -> {step['target']}" if step.get("target") else ""
            title = shown_step_title(str(step.get("action", "")))
            self._line(f"  {step.get('n')}. {title}{target}")

    def _start_checklist(self, d: dict[str, Any], steps: list[dict[str, Any]]) -> None:
        self._checklist = {
            step.get("n"): {
                "action": step.get("action", ""),
                "target": step.get("target"),
                "file": step.get("target"),
                "state": "pending",
                "seconds": 0.0,
                "hint": "",
            }
            for step in steps
        }
        self._line(f"Plan ({len(steps)} steps):")
        if d.get("assumption"):
            self._line(f"  assumes: {d['assumption']}")
        for n in self._checklist:
            self._line(self._checklist_line(n))

    def _checklist_line(self, n: Any) -> str:
        """One step as ``[mark] n. action -> file (seconds) verdict``, within the width."""
        step = cast("dict[Any, dict[str, Any]]", self._checklist)[n]
        state = step["state"]
        mark = _MARKS.get(state, "[?]")
        where = safe_text(str(step["file"] or "answer"))
        if len(where) > _MAX_FILE_CHARS:
            where = where[: _MAX_FILE_CHARS - 3] + "..."
        tail = ""
        if state in _VERDICTS:
            word = _VERDICTS[state]
            if state == "done" and not step.get("wrote"):
                # No file was written and no check ran for this step: it
                # answered, so it is done, not "passed".
                word = "done"
            tail = f" ({step['seconds']:.1f}s) {word}"
        head = f"{mark} {n}. "
        rest = f" -> {where}{tail}"
        action = safe_text(shown_step_title(str(step["action"])))
        room = self._width - len(head) - len(rest)
        if len(action) > room:
            action = action[: max(room - 3, 0)] + "..."
        line = head + action + rest
        if len(line) > self._width:
            line = line[: self._width - 3] + "..."
        return line

    def _on_step_started(self, d: dict[str, Any]) -> None:
        self._text_target = None
        if self._checklist is not None and d.get("n") in self._checklist:
            self._checklist[d["n"]]["state"] = "running"
            self._line(self._checklist_line(d["n"]))
            return
        target = f" -> {d['target']}" if d.get("target") else ""
        title = shown_step_title(str(d.get("action", "")))
        self._line(f"[step {d.get('n')}] {title}{target}")

    def _on_step_finished(self, d: dict[str, Any]) -> None:
        self._text_target = None
        seconds = int(d.get("duration_ms", 0)) / 1000
        outcome = d.get("outcome", "?")
        if self._stop_requested and outcome == "failed":
            # J6: the step ended after the operator stopped the turn; it was stopped, not failed.
            outcome = "skipped"
        if d.get("artifact") and outcome == "done":
            self._wrote_file = True
        if self._checklist is not None and d.get("n") in self._checklist:
            step = self._checklist[d["n"]]
            step.update(
                state=outcome,
                seconds=seconds,
                file=d.get("artifact") or step["target"],
                hint=d.get("hint") or "",
                wrote=bool(d.get("artifact")),
            )
            self._line(self._checklist_line(d["n"]))
            if outcome != "done" and step["hint"]:
                self._line(f"  hint: {safe_text(str(step['hint']))}")
            return
        what = f" {d['artifact']}" if d.get("artifact") and outcome == "done" else ""
        self._line(f"[step {d.get('n')}] {outcome}{what} ({seconds:.1f}s)")
        if outcome != "done" and d.get("hint"):
            self._line(f"  hint: {d['hint']}")

    def _on_agent_text_delta(self, d: dict[str, Any]) -> None:
        text = str(d.get("text", ""))
        target = (str(d.get("channel", "answer")), d.get("path"))
        if target[0] == "answer" and self._wrote_file and not self._labelled_summary:
            # Prose after the turn changed files is the model's account of
            # what it did, a claim; the harness summary follows (R-113).
            self._line("model summary:")
            self._labelled_summary = True
            self._text_target = target
            self._label_due = self._labels
        if target != self._text_target:
            if target[0] == "artifact":
                self._line(f"--- {target[1]} ---")
            elif self._text_target is not None:
                self._line("")
            self._text_target = target
            if self._labels and target[0] == "answer":
                self._label_due = True
                self._indent_due = False
        if self._labels and target[0] == "answer":
            text = self._label_answer(text)
        self._write(text)
        self._mid_line = not text.endswith("\n")

    def _label_answer(self, text: str) -> str:
        out: list[str] = []
        for char in text:
            if self._label_due:
                out.append("ract: ")
                self._label_due = False
            elif self._indent_due and char != "\n":
                out.append("  ")
            self._indent_due = char == "\n"
            out.append(char)
        return "".join(out)

    def _on_agent_retry(self, d: dict[str, Any]) -> None:
        wait = int(d.get("wait_ms", 0)) / 1000
        if d.get("max") == 1:
            self._line(f"  trying once more in {wait:.1f} s: {d.get('reason', '')}")
            return
        # attempt counts retries; the user is told the attempt about to start.
        attempt = int(d.get("attempt", 1)) + 1
        total = int(d.get("max", 1)) + 1
        self._line(
            f"  {d.get('reason', '')}; trying again in {wait:g} s "
            f"(attempt {attempt} of {total})"
        )

    def _on_agent_reasoning_delta(self, d: dict[str, Any]) -> None:
        text = str(d.get("text", ""))
        self._reasoning_chars += len(text)
        if self._show_reasoning:
            self._line("  (thinking) " + text.replace("\n", "\n  (thinking) "))

    def _on_agent_heartbeat(self, d: dict[str, Any]) -> None:
        # Adjudication row 5: no tick lands on an open approval question.
        if question_gate.question_open():
            return
        elapsed = int(d.get("elapsed_ms", 0))
        due = (
            self._last_heartbeat_ms < 0
            or elapsed - self._last_heartbeat_ms >= _PLAIN_HEARTBEAT_EVERY_MS
        )
        if not due:
            return
        self._last_heartbeat_ms = elapsed
        if d.get("waiting_on") == "connection":
            self._line(f"  ... connecting to {d.get('detail')} ({elapsed // 1000} s)")
            return
        detail = f", {d['detail']}" if d.get("detail") else ""
        thinking = (
            f", {self._reasoning_chars} chars of reasoning so far"
            if self._reasoning_chars
            else ""
        )
        self._line(
            f"  ... waiting on {d.get('waiting_on', '?')} ({elapsed // 1000} s{detail}{thinking})"
        )

    def _on_tool_call_started(self, d: dict[str, Any]) -> None:
        repairs = f"  ({'; '.join(d['repairs'])})" if d.get("repairs") else ""
        self._line(
            f"  > {d.get('summary', d.get('tool', '?'))}  [{d.get('tier', '?')}]{repairs}"
        )

    def _on_tool_call_finished(self, d: dict[str, Any]) -> None:
        status = "ok" if d.get("ok") else "failed"
        cut = "  [truncated]" if d.get("truncated") else ""
        self._line(
            f"    {status} {int(d.get('duration_ms', 0)) / 1000:.1f}s  {d.get('summary', '')}{cut}"
        )
        if not d.get("ok") and d.get("hint"):
            self._line(f"    hint: {d['hint']}")

    def _on_diff_proposed(self, d: dict[str, Any]) -> None:
        # One line (the header, L-298 item 1): the review question that
        # follows draws each hunk (B-110), so drawing them here showed them twice.
        from ract.ui.workspace_screens import proposed_header_lines

        hunks = d.get("hunks", []) or []
        for line in proposed_header_lines(
            str(d.get("path")),
            len(hunks),
            sum(int(h.get("added") or 0) for h in hunks),
            sum(int(h.get("removed") or 0) for h in hunks),
            str(d.get("tier", "T1")),
            self._width,
        ):
            self._line(line)

    def _on_diff_reviewed(self, d: dict[str, Any]) -> None:
        # Kept for the apply line: a hunk taken as it is or edited went in.
        if d.get("decision") in ("accepted", "edited", True) or isinstance(
            d.get("decision"), list
        ):
            path = str(d.get("path"))
            self._kept_hunks[path] = self._kept_hunks.get(path, 0) + 1
        self._line(f"    {d.get('path')} hunk {d.get('hunk')}: {d.get('decision')}")

    def _on_change_applied(self, d: dict[str, Any]) -> None:
        # the apply-result view (L-298 item 2), then the checkpoint.
        from ract.ui.workspace_screens import ApplyResult, apply_result_lines

        paths = [str(p) for p in d.get("paths", [])]
        skipped = [str(s.get("path")) for s in d.get("skipped", [])]
        patch = str(d.get("patch") or "")
        result = ApplyResult(
            applied_hunks=sum(self._kept_hunks.pop(p, 0) for p in paths),
            applied_files=len(paths),
            skipped=tuple(skipped),
            pending={p: patch for p in skipped} if patch else {},
        )
        for line in apply_result_lines(result, self._width):
            self._line(line)
        for item in d.get("skipped", []):
            self._line(f"    why: {safe_text(str(item.get('reason')))}")
        if d.get("checkpoint"):
            self._line(f"  checkpoint {d.get('checkpoint')}")

    def _on_approval_requested(self, d: dict[str, Any]) -> None:
        action = shown_step_title(str(d.get("action", "")))
        self._line(f"? approval needed [{d.get('tier')}]: {action}")
        if d.get("reason"):
            self._line(f"  model's reason: {d['reason']}")
        self._line("  choices: " + ", ".join(d.get("choices", [])))

    def _on_approval_resolved(self, d: dict[str, Any]) -> None:
        self._line(f"  approval {d.get('id')}: {d.get('choice')} ({d.get('by')})")

    def _on_cost_updated(self, d: dict[str, Any]) -> None:
        # Shown once in the turn summary; a line per update is noise.
        self._cost = dict(d)

    def _on_error_surfaced(self, d: dict[str, Any]) -> None:
        self._line(f"error: {_readable_error(str(d.get('message', '')))}")
        self._line(f"hint: {d.get('hint', '')}")
        if d.get("workspace"):
            self._line(str(d["workspace"]))
        if d.get("log"):
            self._line(f"details: {d['log']}")

    def _on_notice(self, d: dict[str, Any]) -> None:
        text = str(d.get("text", ""))
        if text.startswith("provenance: "):
            if self._provenance_shown:
                return
            self._provenance_shown = True
        prefix = "note" if d.get("level") == "info" else "warning"
        self._line(f"{prefix}: {d.get('text', '')}")

    def _citation_lines(self, citations: dict[str, Any]) -> None:
        """One line of counts, then each citation that is not verified (B-037b)."""
        counts = {
            k: int(citations.get(k) or 0)
            for k in ("verified", "unverified", "not_checked")
        }
        if not any(counts.values()):
            return
        parts = [f"{counts['verified']} verified", f"{counts['unverified']} unverified"]
        if counts["not_checked"]:
            parts.append(f"{counts['not_checked']} not checked")
        self._line("  citations: " + ", ".join(parts))
        for item in citations.get("items") or []:
            if item.get("status") == "verified":
                continue
            self._line(
                f"    {safe_text(str(item.get('path')))}:{safe_text(str(item.get('lines')))}: "
                f"{safe_text(str(item.get('reason')))}"
            )

    def _on_review_finished(self, d: dict[str, Any]) -> None:
        """The REVIEWER's findings for one step, labeled as its advice (B-061c)."""
        who = safe_text(str(d.get("reviewer") or "the reviewer"))
        n = d.get("n")
        if d.get("status") != "done":
            note = safe_text(str(d.get("note") or "review not completed"))
            self._line(f"  review of step {n}: {note}")
            return
        findings = d.get("findings") or []
        dropped = sum((d.get("dropped") or {}).values())
        tail = f", {dropped} dropped as unchecked" if dropped else ""
        self._line(
            f"  review of step {n} ({who}, advice only): {len(findings)} finding"
            f"{'' if len(findings) == 1 else 's'}{tail}"
        )
        for f in findings:
            self._line(
                f"    {safe_text(str(f.get('path')))}:{f.get('line')} "
                f"{safe_text(str(f.get('severity')))}: {safe_text(str(f.get('claim')))}"
            )

    def _on_turn_finished(self, d: dict[str, Any]) -> None:
        """The harness's account of the turn (B-038), never the model's.

        Every line is something RACT observed: what changed and by how
        much, the way back, whether RACT ran a verifier, what the plan
        assumed, and what the turn cost.
        """
        self._text_target = None
        seconds = int(d.get("duration_ms", 0)) / 1000
        if self._checklist is not None:
            # A step that did not end (the turn stopped first) was not run to its
            # end, so it is skipped, not left looking like it is still to come (D1).
            for step in self._checklist.values():
                if step["state"] in ("pending", "running"):
                    step["state"] = "skipped"
            self._line(f"Plan ({len(self._checklist)} steps), final:")
            for n in self._checklist:
                self._line(self._checklist_line(n))
        # the verdict view (L-298 item 4): the verdict once, and where the
        # turn's command records bind when it ran any.
        from ract.ui.command_screens import verdict_lines

        runs = (d.get("verification") or {}).get("runs") or []
        for line in verdict_lines(
            str(d.get("verdict") or d.get("outcome", "")),
            len(runs),
            self._width - 2 if self._wrap else 10_000,
        ):
            self._line(f"  {line}")
        changed = d.get("changed")
        if changed is None and d.get("outcome") == "interrupted":
            # B-195 (c): an interrupted turn does not know what changed; it is
            # not a sign that the folder has no git repository.
            self._line("  changed: not known (the turn was interrupted)")
        elif changed is None:
            self._line("  changed: not tracked here (not a git repository)")
        elif changed:
            stats = d.get("diffstat") or {}
            shown = [describe_change(p, stats.get(p)) for p in changed[:10]]
            more = f" and {len(changed) - 10} more" if len(changed) > 10 else ""
            if d.get("repository", True):
                tail = "unstaged, review with git diff"
            else:
                tail = (
                    "review with /diff (no git repository here, so nothing is staged)"
                )
            self._line(f"  changed: {', '.join(shown)}{more}; {tail}")
        else:
            self._line("  changed: nothing")
        if d.get("formatting_removed_chars"):
            # S2 floor leg: the strip ran before the write, so the diff and
            # the file hold the stripped bytes; the line says so, once.
            from ract.write_gate import formatting_notice

            self._line("  " + formatting_notice(int(d["formatting_removed_chars"])))
        for line in self._turn_diff(d):
            self._line("  " + line)
        if d.get("undo"):
            # The folder is in the user state directory (S-028); the
            # command is what the user needs, the path is in the event.
            # B-014c: /review takes the change back hunk by hunk.
            self._line("  way back: /undo, or /review per hunk")
        if d.get("checkpoint"):
            self._line(f"  checkpoint {d['checkpoint']}, /undo to revert")
        verification = d.get("verification") or {}
        # B-121: the request named a test and none ran; RACT cannot run tests
        # yet (slice c), so this turn is not verified.
        test_named = verification.get("status") in (
            None,
            "not-run",
        ) and verification.get("test_named")
        if test_named:
            self._line("  verified: no")
        elif verification.get("status") in (None, "not-run"):
            self._line("  verified: RACT ran no tests this turn")
        else:
            self._line(f"  verified: {verification.get('status')}")
        grant_line = verification.get("grant_line")
        if grant_line == "doctor":
            # FT-05: a grant exists and does not hold; only the doctor says why.
            self._line("  The test grant does not hold.")
            self._line("  A person at a terminal can see why:")
            self._line("    ract doctor --tier3")
        elif grant_line:
            # FT-05: no grant yet; the grant is made by a person, not by RACT.
            self._line("  RACT cannot run your tests yet.")
            self._line("  A person at a terminal can allow it:")
            self._line("    ract policy init --guided")
        for name in verification.get("no_project_code") or []:
            # B-120: a warning, never a verdict.
            self._line(f"  {safe_text(str(name))} does not use project code")
        for run in verification.get("runs") or []:
            counts = run.get("test_counts")
            tally = (
                f", {counts.get('passed', 0)} passed, {counts.get('failed', 0)} failed"
                if isinstance(counts, dict)
                else ""
            )
            self._line(
                f"  ran: {safe_text(str(run.get('command', '')))}, "
                f"exit {run.get('exit_code')}{tally}"
            )
        for line in _claim_lines(verification):
            self._line(line)
        self._citation_lines(d.get("citations") or {})
        if self._plan.get("assumption") and changed:
            confidence = self._plan.get("confidence")
            conf = (
                f"planner confidence {confidence:.2f}, "
                if isinstance(confidence, (int, float))
                else ""
            )
            self._line(f"  assumed: {self._plan['assumption']} ({conf}not checked)")
        unsigned = (d.get("provenance") or {}).get("unsigned_files") or []
        if unsigned:
            self._line(
                f"  unsigned: {len(unsigned)} file{'s' if len(unsigned) != 1 else ''}"
            )
        sidecars = (d.get("provenance") or {}).get("sidecars") or []
        if sidecars:
            # D-143: the record of each signed file; it travels when committed.
            records = ", ".join(safe_text(str(s)) for s in sidecars)
            self._line(f"  signed: commit each record with its file: {records}")
        self._line("  " + self._cost_line(seconds))
        if test_named:
            why = verification.get("not_run_reason") or "no test ran"
            self._line(f"  not verified: {safe_text(str(why))}")

    def _turn_diff(self, d: dict[str, Any]) -> list[str]:
        """The turn's diff lines, drawn from its backup and the project (B-014b).

        The before text is read with ``previous_version`` from the backup
        named by ``backup_id``. The after text is read only for a path that
        resolves inside the project. A path or id that is refused says so.
        """
        changed = d.get("changed")
        backup_id = d.get("backup_id")
        if self._project is None or not changed or not backup_id:
            return []
        paths = [str(path) for path in changed]
        try:
            # The id is checked as a name before it is joined to any folder (G-159).
            require_name(backup_id, "backup id")
        except ValueError:
            return [
                f"diff not available for {safe_text(path)}"
                for path in paths[:_DIFF_FILES]
            ]
        folder = turns_dir(self._project) / backup_id
        if not folder.is_dir():
            # A folder that is not there cannot say what the files were before.
            return [
                f"diff not available for {safe_text(path)}"
                for path in paths[:_DIFF_FILES]
            ]
        changes: list[tuple[str, str | None, str | None]] = []
        lines: list[str] = []
        for path in paths[:_DIFF_FILES]:
            name = safe_text(path)
            if (self._project / path).is_symlink():
                lines.append(f"diff not available for {name}")
                continue
            try:
                saved = previous_version(self._project, backup_id, path)
            except ValueError:
                lines.append(f"diff not available for {name}")
                continue
            current = _project_text(self._project, path)
            too_big = (saved is not None and len(saved) > _MAX_DIFF_BYTES) or (
                _too_large(self._project, path)
            )
            if too_big:
                lines.append(f"{name}: too large to draw a diff")
                continue
            before = None if saved is None else saved.decode("utf-8", "replace")
            changes.append((path, before, current))
        lines += draw_turn_diff(changes, width=self._width)
        if len(paths) > _DIFF_FILES:
            lines.append(f"... and {len(paths) - _DIFF_FILES} more files")
        return lines

    def _cost_line(self, seconds: float) -> str:
        requests = self._cost.get("requests")
        parts = []
        if isinstance(requests, int):
            parts.append(f"{requests} model request{'s' if requests != 1 else ''}")
        parts.append(f"{seconds:.1f} s")
        if self._cost:
            tin, tout = self._cost.get("tokens_in"), self._cost.get("tokens_out")
            parts.append(
                "tokens not reported by the provider"
                if tin is None and tout is None
                else f"{tin or 0} tokens in / {tout or 0} out"
            )
        return ", ".join(parts)


def _claim_lines(verification: dict[str, Any]) -> list[str]:
    """One line per claim of a passing check (V7-R11).

    A claim no receipt backs starts with "not verified:" and says why; a
    backed one names the run that backs it. A turn from before the check had
    kinds has only ``claims``, each of which nothing checked.
    """
    checks = verification.get("claim_checks")
    if not isinstance(checks, list):
        return [
            f'  not verified: the reply says "{safe_text(str(claim))}"; '
            "nothing in this turn checked that"
            for claim in verification.get("claims") or []
        ]
    lines: list[str] = []
    for item in checks:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "answer")
        who = "the reply" if source == "answer" else safe_text(source)
        claim = safe_text(str(item.get("claim", "")))
        if item.get("backed"):
            lines.append(
                f'  {who} says "{claim}"; backed by '
                f"{safe_text(str(item.get('receipt') or 'a run'))} after the last change"
            )
        else:
            why = safe_text(str(item.get("why") or "nothing in this turn checked that"))
            lines.append(f'  not verified: {who} says "{claim}"; {why}')
    return lines


def _readable_error(message: str) -> str:
    """The provider's own message in place of its raw JSON body (D8).

    ``HTTP 503: {"error": {"message": "busy"}}`` reads as ``HTTP 503: busy``.
    Text with no JSON body, or a body without an error message, is returned as is.
    """
    start = message.find("{")
    if start < 0:
        return message
    try:
        body = json.loads(message[start:])
    except ValueError:
        return message
    error = body.get("error") if isinstance(body, dict) else None
    text = error.get("message") if isinstance(error, dict) else None
    if not isinstance(text, str) or not text:
        return message
    return f"{message[:start]}{text}"


def _too_large(project: Path, path: str) -> bool:
    """True when the project file is over the cap; its size is read from disk, not loaded."""
    full = project.resolve() / path
    return full.is_file() and full.stat().st_size > _MAX_DIFF_BYTES


def _project_text(project: Path, path: str) -> str | None:
    """The file's text now, or None when it is gone or outside the project (B-014b)."""
    root = project.resolve()
    full = (root / path).resolve()
    if not full.is_relative_to(root) or not full.is_file():
        return None
    if full.stat().st_size > _MAX_DIFF_BYTES:
        return None
    return full.read_bytes().decode("utf-8", "replace")
