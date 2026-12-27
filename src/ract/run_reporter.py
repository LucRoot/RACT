from __future__ import annotations


"""Run reporter — renders the last loop or session report for human review.

After a loop finishes, users need a structured summary of what changed, which
milestones completed, and which handshakes are pending. The reporter reads the
persisted JSON artifacts and prints them in a readable format.
"""

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ract.workspace_state import check_state_path

if TYPE_CHECKING:
    from ract.core.predicate import AcceptanceSuite, PredicateResult


def _tests_status(iteration: dict[str, Any]) -> str:
    """The word a loop report gives an iteration's test run."""
    if iteration.get("no_tests_yet") is True:
        return "none yet"
    return "pass" if iteration.get("test_returncode") == 0 else "fail"


class RunReporter:
    """Render the most recent RACT run report."""

    def __init__(self, project_dir: Path | str = ".") -> None:
        self.project_dir = Path(project_dir)

    def _load_loop_report(self) -> dict[str, Any] | None:
        path = self.project_dir / ".ract" / "loop_report.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    def _load_session_report(self, session_id: str) -> dict[str, Any] | None:
        path = self.project_dir / ".ract" / "sessions" / f"{session_id}.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    def _latest_session_id(self) -> str | None:
        """Return the most recently modified session id, or None if none exist."""
        sessions_dir = self.project_dir / ".ract" / "sessions"
        if not sessions_dir.is_dir():
            return None
        candidates = [
            (path.stat().st_mtime, path.stem)
            for path in sessions_dir.glob("*.json")
            if path.is_file()
        ]
        if not candidates:
            return None
        candidates.sort(reverse=True)
        return candidates[0][1]

    @staticmethod
    def _format_metrics_line(metrics: dict[str, Any] | None) -> str:
        """Render a metrics dict as a concise human-readable line."""
        if not metrics:
            return ""
        parts: list[str] = []
        total_tokens = metrics.get("total_tokens") or metrics.get(
            "total_input_tokens", 0
        ) + metrics.get("total_output_tokens", 0)
        if total_tokens:
            parts.append(f"tokens={total_tokens}")
        cost = metrics.get("total_cost")
        if cost is not None:
            parts.append(f"cost={cost:.6f}")
        latency = metrics.get("total_latency_ms")
        if latency:
            parts.append(f"latency={latency}ms")
        if not parts:
            return ""
        return " ".join(parts)

    def render_last_loop(self) -> str:
        """Return a human-readable summary of the last loop report.

        If no loop report exists but a session was saved more recently, fall back
        to the latest session report so `ract report --last` is useful even
        when the loop controller has not written a loop report.
        """
        report = self._load_loop_report()
        if report is not None:
            return self._render_loop_report(report)

        session_id = self._latest_session_id()
        if session_id is not None:
            session_output = self.render_session(session_id)
            return (
                "The last run was not a --loop run; this is its session record.\n\n"
                + session_output
            )
        return "No loop report found. Run 'ract ... --loop' first."

    def _render_loop_report(self, report: dict[str, Any]) -> str:
        lines: list[str] = []
        lines.append("RACT Loop Report")
        lines.append("================")
        lines.append(f"Final decision: {report.get('final_decision', 'unknown')}")
        termination_cause = report.get("termination_cause")
        if termination_cause:
            lines.append(f"Termination cause: {termination_cause}")
        lines.append(f"Summary: {report.get('summary', 'n/a')}")

        top_metrics = report.get("metrics")
        if top_metrics:
            metric_line = self._format_metrics_line(top_metrics)
            if metric_line:
                lines.append(f"Totals: {metric_line}")

        handshake_milestones = report.get("handshake_milestones", [])
        if handshake_milestones:
            lines.append("")
            lines.append("Operator Handshakes (review required):")
            for mid in handshake_milestones:
                lines.append(f"  - {mid}")

        iterations = report.get("iterations", [])
        if iterations:
            lines.append("")
            lines.append(f"Iterations ({len(iterations)}):")
            trajectory: list[str] = []
            for it in iterations:
                status = _tests_status(it)
                score = it.get("quality_score")
                line = (
                    f"  #{it.get('index')}: decision={it.get('decision')} "
                    f"tests={status} score={score}"
                )
                if score is not None:
                    trajectory.append(str(score))
                it_metrics = self._format_metrics_line(it.get("metrics"))
                if it_metrics:
                    line += f" {it_metrics}"
                lines.append(line)
                reflection = it.get("reflection", "")
                if reflection:
                    lines.append(f"    {reflection}")
            if trajectory:
                lines.append("")
                lines.append(f"Score trajectory: {' -> '.join(trajectory)}")

        return "\n".join(lines)

    def render_session(self, session_id: str) -> str:
        """Return a human-readable summary of a saved session."""
        report = self._load_session_report(session_id)
        if report is None:
            return f"No session report found for '{session_id}'."

        plan = report.get("plan") or {}
        assumption = str(plan.get("assumption") or "")
        # A default is never shown as data (UX-12): "no plan" and an empty
        # assumption are what older and failed turns stored.
        recorded = bool(assumption) and assumption != "no plan"
        lines: list[str] = [
            f"RACT Session Report: {session_id}",
            "========================",
            f"Intent: {report.get('intent', 'n/a')}",
        ]
        if recorded:
            lines.append(f"Assumption: {assumption}")
            confidence = plan.get("confidence")
            if isinstance(confidence, (int, float)):
                lines.append(f"Planner confidence: {confidence:.2f}")
            steps = plan.get("steps") or []
            if steps:
                lines.append(f"Plan steps: {len(steps)}")
        else:
            lines.append("Plan: not recorded for this turn")
        outcomes = report.get("outcomes", [])
        if outcomes:
            lines.append("")
            lines.append("Outcomes:")
            for outcome in outcomes:
                lines.append(f"  - {outcome}")
        return "\n".join(lines)

    def render_last_loop_json(self) -> dict[str, Any] | None:
        """Return the last loop report as a structured dictionary."""
        return self._load_loop_report()

    @staticmethod
    def render_acceptance_suite(
        suite: "AcceptanceSuite",
        results: "dict[bytes, PredicateResult] | None" = None,
    ) -> str:
        """Return a human-readable rendering of an ``AcceptanceSuite``.

        Includes every predicate — id, kind, required flag, and invocation
        summary — plus every ``PredicateResult`` from the final snapshot.

        This is the RunReporter surface for module_01's DoD: a reviewer can
        read the exit condition (and what the environment saw when it
        evaluated it) without running the tool. See ADR-0010.
        """
        results = results or {}
        lines: list[str] = [
            "Acceptance Suite",
            "----------------",
            f"intent_id: {suite.intent_id.hex()}",
            f"compiler_version: {suite.compiler_version}",
            f"coverage_gate: {suite.coverage_gate}",
            f"digest: {suite.digest()}",
            f"required: {len(suite.required())} / {len(suite.predicates)}",
            "",
            "Predicates:",
        ]
        for predicate in suite.predicates:
            invocation_summary = json.dumps(
                predicate.invocation.to_canonical(), sort_keys=True
            )
            flag = "required" if predicate.required else "optional"
            lines.append(
                f"  - {predicate.id.hex()} [{predicate.kind}/{flag}] "
                f"{invocation_summary}"
            )
            result = results.get(predicate.id)
            if result is not None:
                lines.append(
                    f"      result: ok={result.ok} "
                    f"reason={result.reason!r} "
                    f"duration_ns={result.duration_ns}"
                )
        return "\n".join(lines)

    @staticmethod
    def render_acceptance_suite_from_run_dir(run_dir: Path | str) -> str | None:
        """Read ``<run_dir>/suite.json`` and render it. Returns ``None`` if missing."""
        suite_path = Path(run_dir) / "suite.json"
        if not suite_path.is_file():
            return None
        # Local import to keep RunReporter's module import surface tight
        # (predicate imports uuid/hashlib; RunReporter has no need for them
        # unless a caller asks for suite rendering).
        from ract.core.predicate import suite_from_json

        suite = suite_from_json(suite_path.read_text(encoding="utf-8"))
        return RunReporter.render_acceptance_suite(suite)

    def render_session_json(self, session_id: str) -> dict[str, Any] | None:
        """Return a saved session report as a structured dictionary."""
        return self._load_session_report(session_id)

    # ------------------------------------------------------------------
    # module_05 (SUBSTRATE §6.5): reporter as projection over event log
    # ------------------------------------------------------------------

    @staticmethod
    def project_events(events_path: Path | str) -> dict[str, Any]:
        """Derive a run summary from ``evals/runs/<run_id>/events.jsonl``.

        The reporter is a projection: it reads only the durable event
        log and computes derived data (counts, timings, halt cause,
        per-kind rollups). No direct executor state survives here.

        Returns a dict with the same top-level shape as a v0.3 loop
        report (``final_decision``, ``termination_cause``, ``summary``,
        ``iterations``, ``handshake_milestones``, ``metrics``) so
        existing renderers (``render_last_loop``, ``render_markdown``,
        ``render_html_report``) can consume it unchanged.
        """
        # Local import to avoid a hard dependency at module-import time
        # for callers that only use the legacy reporter surface.
        from ract.trace.writer import EventReader

        # v0.5.2 module_05 (Fork 4 (b)): deliberate materialization
        # -- report renderers fold every event to build counts,
        # milestones, iterations. Streaming fold would work but
        # requires a bigger refactor deferred to v0.6.
        events = EventReader.read_all_events(events_path)
        if not events:
            return {
                "final_decision": "unknown",
                "summary": "no events recorded for this run",
                "metrics": {},
                "iterations": [],
                "handshake_milestones": [],
                "events_projected": 0,
            }

        counts: dict[str, int] = {}
        for ev in events:
            counts[ev.kind] = counts.get(ev.kind, 0) + 1

        # Iterations: one per step.committed / step.rolled_back terminal.
        iterations: list[dict[str, Any]] = []
        step_starts: dict[bytes, int] = {}
        idx = 0
        for ev in events:
            if ev.kind == "step.started" and ev.step_id is not None:
                step_starts[ev.step_id] = ev.timestamp_ns
            elif ev.kind in ("step.committed", "step.rolled_back"):
                idx += 1
                started_ns = (
                    step_starts.get(ev.step_id, ev.timestamp_ns)
                    if ev.step_id is not None
                    else ev.timestamp_ns
                )
                duration_ns = ev.timestamp_ns - started_ns
                iterations.append(
                    {
                        "index": idx,
                        "decision": ev.payload.get("outcome", ""),
                        "test_returncode": (0 if ev.kind == "step.committed" else 1),
                        "quality_score": None,
                        "reflection": ev.payload.get("reason", ""),
                        "duration_ns": duration_ns,
                    }
                )

        # Halt cause / final decision: read the run.aborted / run.completed tail.
        final_decision = "unknown"
        termination_cause: str | None = None
        for ev in reversed(events):
            if ev.kind == "run.completed":
                final_decision = "completed"
                break
            if ev.kind == "run.aborted":
                final_decision = "aborted"
                termination_cause = str(ev.payload.get("termination_cause", ""))
                break

        # Handshakes: pending set is (requested - resolved).
        handshake_milestones: list[str] = []
        requested_ids: set[str] = set()
        resolved_ids: set[str] = set()
        for ev in events:
            if ev.kind == "handshake.requested":
                mid = ev.payload.get("milestone_id")
                if isinstance(mid, str):
                    requested_ids.add(mid)
            elif ev.kind == "handshake.resolved":
                mid = ev.payload.get("milestone_id")
                if isinstance(mid, str):
                    resolved_ids.add(mid)
        handshake_milestones = sorted(requested_ids - resolved_ids)

        # Metrics: pass/fail counts + duration.
        first_ns = events[0].timestamp_ns
        last_ns = events[-1].timestamp_ns
        predicate_pass = sum(
            1
            for ev in events
            if ev.kind == "predicate.evaluated" and ev.payload.get("ok") is True
        )
        predicate_fail = sum(
            1
            for ev in events
            if ev.kind == "predicate.evaluated" and ev.payload.get("ok") is False
        )
        metrics = {
            "duration_ns": last_ns - first_ns,
            "event_count": len(events),
            "predicate_pass": predicate_pass,
            "predicate_fail": predicate_fail,
        }

        summary = (
            f"projected from {len(events)} events across "
            f"{counts.get('step.committed', 0) + counts.get('step.rolled_back', 0)} "
            "step transactions"
        )

        return {
            "final_decision": final_decision,
            "termination_cause": termination_cause,
            "summary": summary,
            "metrics": metrics,
            "iterations": iterations,
            "handshake_milestones": handshake_milestones,
            "events_projected": len(events),
            "counts_by_kind": counts,
        }

    @staticmethod
    def render_projected_events(events_path: Path | str) -> str:
        """Human-readable rendering of ``project_events``."""
        projection = RunReporter.project_events(events_path)
        return RunReporter()._render_loop_report(projection)

    def __init_no_args__(self) -> None:  # pragma: no cover — hint for static
        """Sentinel — see ``RunReporter()`` used above."""


def render_markdown(report: dict[str, Any]) -> str:
    """Convert a loop-report dict into a Markdown summary."""
    lines = ["# RACT Run Report", ""]
    lines.append(f"**Final decision:** {report.get('final_decision', 'unknown')}")
    termination_cause = report.get("termination_cause")
    if termination_cause:
        lines.append(f"**Termination cause:** {termination_cause}")
    lines.append(f"**Summary:** {report.get('summary', 'n/a')}")
    metrics = report.get("metrics")
    if metrics:
        lines.extend(["", "## Metrics", ""])
        for key, value in sorted(metrics.items()):
            lines.append(f"- **{key}:** {value}")
    handshakes = report.get("handshake_milestones", [])
    if handshakes:
        lines.extend(["", "## Operator Handshakes", ""])
        for item in handshakes:
            lines.append(f"- {item}")
    iterations = report.get("iterations", [])
    if iterations:
        lines.extend(["", "## Iterations", ""])
        trajectory: list[str] = []
        for it in iterations:
            status = _tests_status(it)
            score = it.get("quality_score")
            lines.append(
                f"- #{it.get('index')}: decision={it.get('decision')} "
                f"tests={status} score={score}"
            )
            if score is not None:
                trajectory.append(str(score))
        if trajectory:
            lines.extend(["", "## Score Trajectory", ""])
            lines.append(f"`{' -> '.join(trajectory)}`")
    return "\n".join(lines)


def render_html_report(report: dict[str, Any]) -> str:
    """Convert a loop-report dict into a self-contained HTML summary."""
    lines = [
        "<html><body>",
        "<h1>RACT Run Report</h1>",
        f"<p><strong>Final decision:</strong> {report.get('final_decision', 'unknown')}</p>",
    ]
    termination_cause = report.get("termination_cause")
    if termination_cause:
        lines.append(f"<p><strong>Termination cause:</strong> {termination_cause}</p>")
    lines.append(f"<p><strong>Summary:</strong> {report.get('summary', 'n/a')}</p>")
    metrics = report.get("metrics")
    if metrics:
        lines.extend(["<h2>Metrics</h2>", "<ul>"])
        for key, value in sorted(metrics.items()):
            lines.append(f"<li><strong>{key}:</strong> {value}</li>")
        lines.append("</ul>")
    handshakes = report.get("handshake_milestones", [])
    if handshakes:
        lines.extend(["<h2>Operator Handshakes</h2>", "<ul>"])
        for item in handshakes:
            lines.append(f"<li>{item}</li>")
        lines.append("</ul>")
    iterations = report.get("iterations", [])
    if iterations:
        lines.extend(["<h2>Iterations</h2>", "<ul>"])
        trajectory: list[str] = []
        for it in iterations:
            status = _tests_status(it)
            score = it.get("quality_score")
            lines.append(
                f"<li>#{it.get('index')}: decision={it.get('decision')} "
                f"tests={status} score={score}</li>"
            )
            if score is not None:
                trajectory.append(str(score))
        lines.append("</ul>")
        if trajectory:
            lines.extend(
                [
                    "<h2>Score Trajectory</h2>",
                    f"<p>{' -&gt; '.join(trajectory)}</p>",
                ]
            )
    lines.append("</body></html>")
    return "\n".join(lines)


def export_report(report: dict[str, Any], path: Path | str) -> None:
    """Write a run-report dict to a JSON file with indent=2."""
    check_state_path(path)  # B-213: never through a link
    Path(path).write_text(json.dumps(report, indent=2), encoding="utf-8")


# RACT v0.7.1 - Evidence and Replay
