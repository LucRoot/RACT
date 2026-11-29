"""``ract eval compare <run_a> <run_b>``: two runs side by side (V7-15).

The screen follows docs/ux/v07/SCREEN_SPEC_EVAL_COMPARE.md and its golden
captures in docs/ux/v07/golden/compare_{80,60,40}.txt. It has three parts:

1. A table with one row per metric and one column per run: tool calls,
   requests by purpose, tokens in and out, gate denials, halt cause, step
   verdicts, verification and wall time.
2. The replay checklist, one line per run: ``pass`` or ``fail`` with the
   count of ``fail`` and ``unavailable`` lines, and under a failing run each
   ``fail`` line with what failed.
3. The result line: both runs pass the checklist (exit 0), or the failing
   run is named (exit 1). ``unavailable`` never makes it exit 1.

A run is read only through the one bounded loader (:func:`load_run`, the
reader of ``ract trace inspect``) and the replay checklist
(:func:`ract.trace.checklist.cold_checklist`, the checks of ``ract trace
replay`` and ``verify``). The two read the trace file separately. A run is
found as the other trace verbs find it. Both runs are hostile input: every
value taken from them is shown escaped, every count is read without
trusting its type, a purpose is cut to one line, every wrapped line after
the first is indented (so no text from a run can start a line of its own),
and a run that cannot be read is refused in words (exit 2).

How the metrics are counted:

- tool calls: each tool call asked for (``tool.invocation.pre``,
  ``tool.invocation.refused``, ``tool.invocation.bypassed``, or
  ``tool.called`` in an older log);
- gate denials: each refused tool action (``tool.invocation.refused``,
  ``tool.refused`` in an older log, and the sandbox refusing to enter a
  step, ``sandbox.denied``). A handshake a person rejects is an
  answer about a milestone, not a refused tool action, and is not counted;
- requests by purpose: each ``model.request``, retries included;
- tokens in and out: the usage each reply recorded;
- halt cause: the cause the end event gives, or ``not finished`` when the
  run has no end event;
- step verdicts: each step's word (``done``, ``failed``) in order;
- verification: ``verified`` when no checklist line fails, as ``ract trace
  verify`` exits 0, else ``not verified``;
- wall time: from the first event to the end event, by their recorded times.

Layout: the terminal width is clamped to 40..80 and drawn as the 80, 60 or
40 column layout at or below it, measured in terminal columns (a wide
character is two). At 80 and 60 the table has a label column of 24 and two
value columns of 13, right aligned; a metric name that does not fit the
label column has its own line above its values. At 40, or when a run name
or a value does not fit a value column, each metric is one line per run.
Colour, only on a terminal and never when ``NO_COLOR`` is set to anything,
marks the ``pass`` and ``fail`` words of the checklist lines; the words stay.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.cells import cell_len

from ract.cell_wrap import wrap_cells
from ract.trace.checklist import CheckLine, any_failed, cold_checklist, rows
from ract.trace.inspect import (
    MAX_JSON_ROWS,
    InspectRefused,
    RunView,
    _shown,
    load_run,
    screen_width,
)

COMPARE_SCHEMA = "ract.eval.compare/1"

_LABEL_COLUMN = 24
_VALUE_COLUMN = 13
# A value cell holds twelve columns; the thirteenth is the gap.
_VALUE_ROOM = _VALUE_COLUMN - 1
# At most this many purposes get a row each; the rest share one row.
MAX_PURPOSE_ROWS = 20
# At most this many step words are listed; more are counted by word.
_MAX_VERDICT_WORDS = 4
# The measure a failing check's line is wrapped to, by layout.
_NOTE_MEASURE = {80: 80, 60: 40, 40: 30}
_PURPOSE_PREFIX = "requests: "
# The indent of every wrapped line after the first.
_MORE = "  "

_CALL_KINDS = frozenset(
    {
        "tool.invocation.pre",
        "tool.invocation.refused",
        "tool.invocation.bypassed",
        "tool.called",
    }
)
_DENIAL_KINDS = frozenset({"tool.invocation.refused", "tool.refused", "sandbox.denied"})

_GREEN, _RED, _RESET = "\x1b[32m", "\x1b[31m", "\x1b[0m"

SAME_TRACE_NOTE = "both arguments are the same trace"
NOT_FINISHED_NOTE = (
    "not finished (no end event). A trace cut short by whole lines reads the "
    "same way; ract trace anchor, then ract trace verify --anchor, catch a cut."
)


class CompareRefused(ValueError):
    """A run that is not compared, in words."""


@dataclass
class Side:
    """One run of the comparison: its shown name, its view and its checklist."""

    label: str
    view: RunView
    checklist: list[CheckLine]

    @property
    def failed(self) -> bool:
        return any_failed(self.checklist)

    def counts(self) -> dict[str, int]:
        out = {"pass": 0, "fail": 0, "unavailable": 0}
        for line in self.checklist:
            if line.result in out:
                out[line.result] += 1
        return out

    @property
    def tool_calls(self) -> int:
        return sum(1 for gate in self.view.gates if gate.kind in _CALL_KINDS)

    @property
    def gate_denials(self) -> int:
        return sum(1 for gate in self.view.gates if gate.kind in _DENIAL_KINDS)

    def purposes(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for request in self.view.requests:
            counts[request.purpose] = counts.get(request.purpose, 0) + 1
        return counts

    @property
    def tokens_in(self) -> int:
        return sum(request.tokens_in for request in self.view.requests)

    @property
    def tokens_out(self) -> int:
        return sum(request.tokens_out for request in self.view.requests)

    @property
    def halt_cause(self) -> str:
        return self.view.halt_cause if self.view.ended else "not finished"

    @property
    def verification(self) -> str:
        return "not verified" if self.failed else "verified"

    @property
    def wall_time_s(self) -> int | None:
        first, end = self.view.first_ns, self.view.end_ns
        if first is None or end is None or end < first:
            return None
        return (end - first + 500_000_000) // 1_000_000_000

    def notes(self) -> list[str]:
        out = list(self.view.notes)
        if not self.view.ended:
            out.append(NOT_FINISHED_NOTE)
        return out


def compare_layout(columns: int | None = None) -> int:
    """The layout to draw at: 80, 60 or 40, the widest at or below the terminal's."""
    width = screen_width(columns)
    return 80 if width >= 80 else 60 if width >= 60 else 40


def _fold(text: str, width: int, first: str = "", rest: str | None = None) -> list[str]:
    """Words to lines of at most *width* terminal columns; nothing is dropped."""
    rest = first if rest is None else rest
    lines = wrap_cells(text, width, initial_indent=first, subsequent_indent=rest)
    return [line.rstrip() for line in lines]


def _cut(text: Any, room: int) -> str:
    """Hostile text as one shown line of at most *room* columns, the cut counted."""
    from ract.trace.shown import shown_line  # noqa: PLC0415

    limit = room
    while True:
        shown = shown_line(str(text), limit=max(limit, 0))
        over = cell_len(shown) - room
        if over <= 0 or limit <= 0:
            return shown
        limit -= over


def _number(value: int) -> str:
    return f"{value:,}"


def _verdicts(side: Side) -> str:
    words = [step.word for step in side.view.steps]
    if not words:
        return "none"
    if len(words) <= _MAX_VERDICT_WORDS:
        return ", ".join(words)
    tally: dict[str, int] = {}
    for word in words:
        tally[word] = tally.get(word, 0) + 1
    return ", ".join(f"{count:,} {word}" for word, count in tally.items())


def _wall(side: Side) -> str:
    seconds = side.wall_time_s
    return "not recorded" if seconds is None else f"{seconds:,} s"


def _rows(sides: list[Side], width: int) -> list[tuple[str, list[str]]]:
    """(metric name, one shown value per run), in the screen's order."""
    purposes = [side.purposes() for side in sides]
    order: list[str] = []
    seen: set[str] = set()
    for counts in purposes:
        for purpose in counts:
            if purpose not in seen:
                seen.add(purpose)
                order.append(purpose)
    listed, rest = order[:MAX_PURPOSE_ROWS], order[MAX_PURPOSE_ROWS:]
    table: list[tuple[str, list[str]]] = [
        ("tool calls", [_number(side.tool_calls) for side in sides])
    ]
    room = width - len(_PURPOSE_PREFIX)
    for purpose in listed:
        table.append(
            (
                _PURPOSE_PREFIX + _cut(purpose, room),
                [_number(counts.get(purpose, 0)) for counts in purposes],
            )
        )
    if rest:
        table.append(
            (
                f"requests, {len(rest):,} other purposes",
                [_number(sum(counts.get(p, 0) for p in rest)) for counts in purposes],
            )
        )
    table += [
        ("tokens in", [_number(side.tokens_in) for side in sides]),
        ("tokens out", [_number(side.tokens_out) for side in sides]),
        ("gate denials", [_number(side.gate_denials) for side in sides]),
        ("halt cause", [_shown(side.halt_cause) for side in sides]),
        ("step verdicts", [_verdicts(side) for side in sides]),
        ("verification", [side.verification for side in sides]),
        ("wall time", [_wall(side) for side in sides]),
    ]
    return table


def _right(text: str, columns: int) -> str:
    return " " * max(0, columns - cell_len(text)) + text


def _table_lines(
    sides: list[Side], table: list[tuple[str, list[str]]], width: int
) -> list[str]:
    labels = [side.label for side in sides]
    fits = width >= 60 and all(cell_len(text) <= _VALUE_ROOM for text in labels)
    fits = fits and all(
        cell_len(v) <= _VALUE_ROOM for _, values in table for v in values
    )
    lines: list[str] = []
    if fits:
        lines.append(
            " " * _LABEL_COLUMN
            + "".join(_right(label, _VALUE_COLUMN) for label in labels)
        )
        for name, values in table:
            cells = "".join(_right(value, _VALUE_COLUMN) for value in values)
            size = cell_len(name)
            if size < _LABEL_COLUMN:
                lines.append((name + " " * (_LABEL_COLUMN - size) + cells).rstrip())
            else:
                # The name is one line (a purpose is cut to fit), on its own.
                lines.append(name)
                lines.append((" " * _LABEL_COLUMN + cells).rstrip())
        return lines
    for name, values in table:
        lines.append(name)
        for label, value in zip(labels, values):
            lines += _fold(f"{label}: {value}", width, "  ", "    ")
    return lines


def _note_lines(line: CheckLine, width: int) -> list[str]:
    """A failing check under its run: the check, the word, what failed."""
    measure = _NOTE_MEASURE[width]
    head = _shown(f"{line.check}: {line.result}")
    detail = _shown(line.detail) if line.detail else ""
    if width == 40:
        # At 40 columns what failed starts on its own line under the check.
        out = _fold(head, width, "    ")
        if detail:
            out += _fold(f"({detail})", measure, "    ")
        return out
    text = f"{head} ({detail})" if detail else head
    return _fold(text, measure, "    ")


def _paint(line: str, prefix: str, word: str, colour: bool) -> str:
    if not colour or not line.startswith(prefix + word):
        return line
    paint = _GREEN if word == "pass" else _RED
    return prefix + paint + word + _RESET + line[len(prefix) + len(word) :]


def _result_line(sides: list[Side], width: int) -> list[str]:
    failing = [side.label for side in sides if side.failed]
    if not failing:
        head, tail = "result: both runs pass the checklist", "(exit 0)"
    elif len(failing) == 1:
        head, tail = f"result: {failing[0]} fails the checklist", "(exit 1)"
    else:
        head = f"result: {' and '.join(failing)} fail the checklist"
        tail = "(exit 1)"
    # The exit code stays on the last line when it fits there, and moves to
    # the next line whole when it does not.
    lines = _fold(head, width, "", _MORE)
    if cell_len(lines[-1]) + 1 + len(tail) <= width:
        lines[-1] = f"{lines[-1]} {tail}"
    else:
        lines.append(tail)
    return lines


def render_compare(
    sides: list[Side], width: int, *, colour: bool = False, same_trace: bool = False
) -> list[str]:
    """The compare screen at *width* (80, 60 or 40), as lines."""
    labels = [side.label for side in sides]
    lines = _fold(f"eval compare: {labels[0]} and {labels[1]}", width, "", _MORE)
    lines.append("")
    lines += _table_lines(sides, _rows(sides, width), width)
    notes = [f"{side.label}: {_shown(note)}" for side in sides for note in side.notes()]
    if same_trace:
        notes.insert(0, SAME_TRACE_NOTE)
    if notes:
        lines.append("")
        lines.append("notes")
        for note in notes:
            lines += _fold(note, width, "  ", "    ")
    lines.append("")
    lines.append("replay checklist")
    for side in sides:
        counts = side.counts()
        word = "fail" if side.failed else "pass"
        summary = _fold(
            f"{side.label}: {word} ({counts['fail']:,} fail, "
            f"{counts['unavailable']:,} unavailable)",
            width,
            "  ",
            "    ",
        )
        summary[0] = _paint(summary[0], f"  {side.label}: ", word, colour)
        lines += summary
        for line in side.checklist:
            if line.result == "fail":
                lines += _note_lines(line, width)
    lines.append("")
    lines += _result_line(sides, width)
    return lines


def _side_document(side: Side) -> dict[str, Any]:
    purposes = list(side.purposes().items())
    steps = [step.word for step in side.view.steps]
    return {
        "label": side.label,
        "tool_calls": side.tool_calls,
        "requests_by_purpose": [
            {"purpose": purpose, "requests": count}
            for purpose, count in purposes[:MAX_JSON_ROWS]
        ],
        "purposes_not_listed": max(0, len(purposes) - MAX_JSON_ROWS),
        "tokens_in": side.tokens_in,
        "tokens_out": side.tokens_out,
        "gate_denials": side.gate_denials,
        "halt_cause": side.halt_cause,
        "step_verdicts": steps[:MAX_JSON_ROWS],
        "steps_not_listed": max(0, len(steps) - MAX_JSON_ROWS),
        "verification": side.verification,
        "wall_time_s": side.wall_time_s,
        "notes": side.notes(),
        "checklist": rows(side.checklist),
        "checklist_result": "fail" if side.failed else "pass",
        "checklist_counts": side.counts(),
    }


def compare_document(sides: list[Side], *, same_trace: bool = False) -> dict[str, Any]:
    """The ``--json`` document: both runs, the failing ones and the exit code."""
    failing = [side.label for side in sides if side.failed]
    return {
        "schema": COMPARE_SCHEMA,
        "runs": [_side_document(side) for side in sides],
        "same_trace": same_trace,
        "failing": failing,
        "exit": 1 if failing else 0,
    }


def load_side(events_path: Path, label: str) -> Side:
    """One run, read through the bounded loader and the replay checklist.

    :class:`CompareRefused` when the loader refuses the trace or it holds no
    event.
    """
    shown = _shown(label)
    try:
        view = load_run(events_path, shown)
    except InspectRefused as exc:
        raise CompareRefused(f"{shown}: {_shown(str(exc))}") from exc
    if view.first_ns is None:
        raise CompareRefused(f"{shown}: the trace holds no event that could be read")
    return Side(label=shown, view=view, checklist=cold_checklist(events_path))


def _colour_on(stream: Any) -> bool:
    """Colour only on a terminal; never when NO_COLOR is set to anything, or
    under --no-color or --plain."""
    if os.environ.get("NO_COLOR", "") != "":
        return False
    try:
        if not stream.isatty():
            return False
    except (AttributeError, ValueError, OSError):
        return False
    from ract.tui import console  # noqa: PLC0415

    return bool(console.color_enabled)


def _locate(run_id: str, runs_root: Path) -> tuple[Path, str]:
    """A run's events file and the name it is shown by, as the trace verbs find it."""
    from ract.trace.run_trace import TraceRefused, _plain_name, locate_trace  # noqa: PLC0415

    here = Path.cwd().resolve()
    repo = next((p for p in (here, *here.parents) if (p / "ract.yaml").is_file()), here)
    try:
        found = locate_trace(repo, run_id, runs_root, allow_path=True)
    except (TraceRefused, OSError) as exc:
        raise CompareRefused(f"the trace is not read: {_shown(str(exc))}") from exc
    if found is None:
        raise CompareRefused(
            f"no trace found for {_shown(run_id)}; a run id finds it in the user "
            "state folder, then under evals/runs, or pass a path to an events "
            "file or a run folder"
        )
    if _plain_name(run_id) and not Path(run_id).exists():
        return found, run_id
    return found, found.parent.name if found.name == "events.jsonl" else found.stem


def _same_file(first: Path, second: Path) -> bool:
    try:
        return first.resolve() == second.resolve() or os.path.samefile(first, second)
    except OSError:
        return False


def run_compare(
    run_a: str,
    run_b: str,
    *,
    runs_root: Path = Path("evals/runs"),
    json_output: bool = False,
    columns: int | None = None,
    out: Any = None,
    err: Any = None,
) -> int:
    """``ract eval compare``: exit 0, 1 when either run fails the checklist, 2 for a refusal."""
    from ract.trace.shown import MachineJSONRefused, machine_json  # noqa: PLC0415

    stream = out if out is not None else sys.stdout
    errors = err if err is not None else sys.stderr
    if not run_a.strip() or not run_b.strip():
        print("[ract] a run id or path is needed", file=errors)
        return 2
    try:
        found = [_locate(run_id, runs_root) for run_id in (run_a, run_b)]
        sides = [load_side(path, label) for path, label in found]
    except CompareRefused as exc:
        print(f"[ract] {exc}", file=errors)
        return 2
    same_trace = _same_file(found[0][0], found[1][0])
    if sides[0].label == sides[1].label:
        sides[0].label += " (1)"
        sides[1].label += " (2)"
    document = compare_document(sides, same_trace=same_trace)
    if json_output:
        try:
            print(machine_json(document), file=stream)
        except MachineJSONRefused as exc:
            print(f"[ract] {exc}", file=errors)
            return 2
        return int(document["exit"])
    width = compare_layout(columns)
    screen = render_compare(
        sides, width, colour=_colour_on(stream), same_trace=same_trace
    )
    for line in screen:
        print(line, file=stream)
    return int(document["exit"])


def eval_command(argv: list[str]) -> int:
    """Dispatch ``ract eval <verb>``."""
    parser = argparse.ArgumentParser(
        prog="ract eval",
        description=(
            "Work with recorded runs. compare shows two runs side by side and "
            "their replay checklists; it does not change the runs it reads. "
            "replay builds a recorded run's model requests again with the "
            "current code and answers them from the recording."
        ),
    )
    subparsers = parser.add_subparsers(dest="verb", required=True)
    compare = subparsers.add_parser(
        "compare",
        help=(
            "Show two runs side by side (tool calls, requests by purpose, "
            "tokens, gate denials, halt cause, step verdicts, verification, "
            "wall time) and each run's replay checklist; exit 1 when either "
            "run fails the checklist."
        ),
        description=(
            "Show two runs side by side and each run's replay checklist. A run "
            "id finds a run's trace in the user state folder, then under "
            "evals/runs/<run_id>/; a path to an events file or a run folder is "
            "read as given. Exit 0 when neither run fails the checklist, 1 "
            "when either does, 2 when a run cannot be read. An unavailable "
            "check never makes it exit 1."
        ),
    )
    compare.add_argument("run_a", metavar="RUN_A")
    compare.add_argument("run_b", metavar="RUN_B")
    compare.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="print one JSON document (schema ract.eval.compare/1) instead of the screen",
    )
    replay = subparsers.add_parser(
        "replay",
        help=(
            "Build a recorded run's model requests again with the current "
            "provider code and answer each from the recording, matched by its "
            "request digest; exit 1 on the first request not in the recording."
        ),
        description=(
            "Build each recorded completion request again with the current "
            "provider code (from its kept messages, through the matching "
            "provider of the current ract.yaml), match it by its request "
            "digest and answer it with its kept reply. The planner, the steps "
            "and the tools do not run. Nothing is sent to a model and the "
            "offline switch is on. The replay writes a run trace of its own, "
            "so ract eval compare reads the pair. The run must have kept its "
            "request bodies and replies (--keep-prompts). Exit 0 when the "
            "replay finishes with no divergence, 1 on a divergence, 2 when the "
            "run cannot be replayed."
        ),
    )
    replay.add_argument("run", metavar="RUN")
    replay.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="print one JSON document (schema ract.eval.replay/1) instead of the screen",
    )
    parsed = parser.parse_args(argv)
    if parsed.verb == "compare":
        return run_compare(parsed.run_a, parsed.run_b, json_output=parsed.json_output)
    if parsed.verb == "replay":
        from ract.trace.replay_run import run_replay  # noqa: PLC0415

        return run_replay(parsed.run, json_output=parsed.json_output)
    return 2  # pragma: no cover -- argparse enforces


__all__ = [
    "COMPARE_SCHEMA",
    "MAX_PURPOSE_ROWS",
    "NOT_FINISHED_NOTE",
    "SAME_TRACE_NOTE",
    "CompareRefused",
    "Side",
    "compare_document",
    "compare_layout",
    "eval_command",
    "load_side",
    "render_compare",
    "run_compare",
]
