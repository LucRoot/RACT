from __future__ import annotations


"""LoopPlanner breaks a high-level intent into a milestone backlog.

The planner reuses the configured management LM through the Harness/Planner path,
but it asks for milestones instead of code files. The resulting backlog is
persisted under ``.ract/backlog.json`` and consumed by ``LoopController`` to
drive the Root-Knot-anchored recursion loop toward a concrete definition of done.
"""

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ract.atomic_write import write_atomic
from ract.workspace_state import check_state_path
from ract.codebase_historian import CodebaseHistorian
from ract.harness import Harness
from ract.manager import PLAN_UNUSABLE_HINT
from ract.model_output import strip_reasoning
from ract.rooted import Rooted


# A backlog file may have been written by someone else: it is read with a size
# cap, and a plan (from the file or the model) has at most this many milestones.
MAX_BACKLOG_BYTES = 256 * 1024
MAX_MILESTONES = 50
# A reply is read up to this many characters and from at most this many
# opening braces, and a reply that could not be read is kept up to this size.
MAX_PLAN_REPLY_CHARS = 1_000_000
MAX_SCAN_STARTS = 2000
MAX_PLAN_REPLY_BYTES = 1_000_000


@dataclass(frozen=True)
class Milestone:
    """A single unit of work in the loop backlog."""

    id: str
    description: str
    acceptance: str
    status: str = "open"

    def __post_init__(self) -> None:
        if self.status not in {"open", "done", "blocked"}:
            raise ValueError(f"Invalid milestone status: {self.status}")


class LoopPlanner:
    """Generate and persist a milestone backlog for a looping intent."""

    def __init__(self, config_path: Path | str) -> None:
        self.config_path = Path(config_path)
        self.project_dir = self.config_path.parent
        self.backlog_path = self.project_dir / ".ract" / "backlog.json"
        self.reply_path = self.project_dir / ".ract" / "plan_reply.txt"

    def _planner_prompt(self, intent: str, historian_context: str = "") -> str:
        """Return the prompt that asks the management LM for milestones."""
        context_block = ""
        if historian_context:
            context_block = (
                "\n\nExisting symbols related to this intent (from the codebase "
                "historian):\n"
                f"{historian_context}\n"
                "If a milestone would create a new symbol that duplicates one of "
                "the above, explicitly state that the existing symbol will be "
                "reused, extended, or replaced. Avoid silent duplication."
            )
        return (
            "You are planning work for an agentic coding tool. Break the following "
            "intent into 3-8 concrete milestones. Each milestone must have a short "
            "description and clear acceptance criteria. Do not write code. Do not "
            "include implementation details. Output ONLY a JSON object with this "
            "shape:\n"
            "{\n"
            '  "milestones": [\n'
            "    {\n"
            '      "id": "m1",\n'
            '      "description": "Implement the core watcher loop",\n'
            '      "acceptance": "A function exists that blocks and returns on a filesystem event"\n'
            "    }\n"
            "  ]\n"
            "}\n\n"
            f"Intent: {intent}"
            f"{context_block}"
        )

    def _historian_context(self, intent: str, k: int = 5) -> str:
        """Return a human-readable summary of existing symbols close to *intent*."""
        try:
            historian = CodebaseHistorian(self.project_dir).build()
        except Exception:  # noqa: BLE001
            return ""
        matches = historian.query(intent, k=k)
        if not matches:
            return ""
        lines: list[str] = []
        for match in matches:
            line = f"- {match.symbol_id} ({match.symbol_type})"
            if match.commit_message:
                line += f" — last commit: {match.commit_message[:60]}"
            lines.append(line)
        return "\n".join(lines)

    def _parse_json(self, text: str) -> Rooted[dict[str, Any]]:
        """Extract and validate the milestone JSON from model output.

        Reasoning is removed first. The reply may be bare JSON, a fenced
        block, or JSON with words before or after it: the first complete
        object with a "milestones" key is taken, and an object without that
        key (an example in the prose) is skipped.
        """
        visible = strip_reasoning(text)
        data = self._find_milestone_object(visible)
        if data is None:
            data = self._milestones_from_steps(visible)
        if data is None:
            return Rooted(
                value=None,
                assumption="The management LM returns valid milestone JSON.",
                confidence=0.0,
                provenance=["loop_planner.parse_json"],
                error="Failed to parse milestone JSON: no object with milestones.",
                hint=PLAN_UNUSABLE_HINT,
            )
        if not isinstance(data["milestones"], list):
            return Rooted(
                value=None,
                assumption="The milestone JSON contains a 'milestones' list.",
                confidence=0.0,
                provenance=["loop_planner.parse_json"],
                error="Missing or invalid 'milestones' key.",
            )
        return Rooted(
            value=data,
            assumption="The management LM returns valid milestone JSON.",
            confidence=1.0,
            provenance=["loop_planner.parse_json"],
        )

    @classmethod
    def _milestones_from_steps(cls, text: str) -> dict[str, Any] | None:
        """Milestones from a reply in plan shape (a model that ignored the ask).

        One milestone per step that names a file to write; a step with no
        file, such as "tell the user", is dropped.
        """
        plan = cls._find_milestone_object(text, key="steps")
        steps = plan.get("steps") if plan else None
        if not isinstance(steps, list):
            return None
        rows: list[dict[str, str]] = []
        for step in steps:
            if not isinstance(step, dict):
                continue
            action = cls._text(step.get("action"))
            artifact = cls._text(step.get("expected_artifact"))
            if not action or not artifact:
                continue
            rows.append(
                {
                    "id": f"m{len(rows) + 1}",
                    "description": action,
                    "acceptance": f"{artifact} exists and does what the step says",
                }
            )
        return {"milestones": rows} if rows else None

    @staticmethod
    def _find_milestone_object(
        text: str, key: str = "milestones"
    ) -> dict[str, Any] | None:
        """The first complete JSON object in *text* that has a *key* key.

        A fenced block needs no special case: its object starts at a brace
        like any other. The scan is bounded so a huge reply cannot take long.
        """
        text = text[:MAX_PLAN_REPLY_CHARS]
        decoder = json.JSONDecoder()
        position = 0
        for _ in range(MAX_SCAN_STARTS):
            brace = text.find("{", position)
            if brace == -1:
                return None
            position = brace + 1
            try:
                obj, _end = decoder.raw_decode(text, brace)
            except (ValueError, RecursionError):
                continue
            if isinstance(obj, dict) and key in obj:
                return obj
        return None

    def _save_reply(self, reply: str) -> bool:
        """Keep the reply as received at ``.ract/plan_reply.txt``; never through a link."""
        data = reply.encode("utf-8", errors="replace")[:MAX_PLAN_REPLY_BYTES]
        try:
            check_state_path(self.reply_path)
            write_atomic(self.reply_path, data)
        except OSError as exc:
            print(f"[loop_planner] plan reply not saved: {exc}", flush=True)
            return False
        return True

    def _unreadable_reply(self, reply: str, *, cut: bool = False) -> str:
        """The plain sentence for a reply that holds no plan; the reply is saved."""
        if cut:
            size = ""
        elif not reply.strip():
            size = f"{len(reply)} characters, empty"
        elif not strip_reasoning(reply).strip():
            size = f"{len(reply)} characters, all of it reasoning"
        else:
            size = f"{len(reply)} characters"
        where = (
            f"saved to .ract/{self.reply_path.name}"
            if self._save_reply(reply)
            else "it could not be saved"
        )
        if cut:
            return f"the plan reply was cut at the output limit; {where}"
        return f"the plan reply could not be read ({size}); {where}"

    def _json_to_milestones(self, data: dict[str, Any]) -> Rooted[list[Milestone]]:
        """Convert parsed milestone JSON into Milestone objects."""
        milestones: list[Milestone] = []
        if len(data["milestones"]) > MAX_MILESTONES:
            return Rooted(
                value=None,
                assumption="The plan has a sensible number of milestones.",
                confidence=0.0,
                provenance=["loop_planner.json_to_milestones"],
                error=f"The plan has more than {MAX_MILESTONES} milestones.",
            )
        for idx, raw in enumerate(data["milestones"]):
            if not isinstance(raw, dict):
                return Rooted(
                    value=None,
                    assumption="Every milestone is a JSON object.",
                    confidence=0.0,
                    provenance=["loop_planner.json_to_milestones"],
                    error=f"Milestone at index {idx} is not an object.",
                )
            mid = str(raw.get("id", f"m{idx + 1}")).strip()
            description = str(raw.get("description", "")).strip()
            acceptance = str(raw.get("acceptance", "")).strip()
            if not mid or not description or not acceptance:
                return Rooted(
                    value=None,
                    assumption="Every milestone has id, description, and acceptance.",
                    confidence=0.0,
                    provenance=["loop_planner.json_to_milestones"],
                    error=f"Milestone {mid} is missing id, description, or acceptance.",
                )
            milestones.append(
                Milestone(
                    id=mid,
                    description=description,
                    acceptance=acceptance,
                    status="open",
                )
            )
        if not milestones:
            return Rooted(
                value=None,
                assumption="The management LM produces at least one milestone.",
                confidence=0.0,
                provenance=["loop_planner.json_to_milestones"],
                error="No milestones found.",
            )
        return Rooted(
            value=milestones,
            assumption="The management LM produces at least one milestone.",
            confidence=1.0,
            provenance=["loop_planner.json_to_milestones"],
        )

    def generate_backlog(self, intent: str) -> Rooted[list[Milestone]]:
        """Ask the configured management LM for a milestone backlog.

        The harness is built, and the request made, inside the repository's trust gate,
        as for every other run: an untrusted repository's MCP servers, hooks and other
        commands are not loaded. The request meets the run's model-request hooks.
        """
        from ract.ract_runner import repository_gate  # noqa: PLC0415

        with repository_gate(self.config_path):
            return self._generate_backlog(intent)

    def _generate_backlog(self, intent: str) -> Rooted[list[Milestone]]:
        from ract import model_hooks  # noqa: PLC0415

        harness_rooted = Harness.from_config_path(self.config_path)
        if not harness_rooted.is_ok():
            return Rooted(
                value=None,
                assumption="The project configuration loads a usable Harness.",
                confidence=0.0,
                provenance=["loop_planner.generate_backlog"],
                error=f"Failed to load Harness: {harness_rooted.error}",
            )
        harness = harness_rooted.unwrap()
        historian_context = self._historian_context(intent)
        # Use the Manager directly, not the Planner, because the milestone prompt
        # asks for a "milestones" JSON object rather than a plan with steps. The
        # Planner would reject a response with no steps; we parse the raw result
        # ourselves below.
        question = getattr(getattr(harness, "executor", None), "policy_question", None)
        with model_hooks.bound(getattr(harness, "hook_manager", None), question):
            reply_rooted = harness.manager.ask_text(
                self._planner_prompt(intent, historian_context), intent=intent
            )
        if not reply_rooted.is_ok():
            return Rooted(
                value=None,
                assumption="The management LM can produce a milestone plan.",
                confidence=0.0,
                provenance=["loop_planner.generate_backlog"],
                error=f"Failed to generate milestones: {reply_rooted.error}",
                hint=reply_rooted.hint,
            )
        reply = reply_rooted.unwrap()
        # A reply the provider says was cut is never used, even when it parses.
        cut = getattr(harness.manager, "last_finish", "") == "length"
        parsed = self._parse_json("" if cut else reply)
        if not parsed.is_ok():
            problem = parsed.error or ""
            if cut or problem.startswith("Failed to parse"):
                error = self._unreadable_reply(reply, cut=cut)
            else:
                error = problem
            return Rooted(
                value=None,
                assumption="The milestone plan is parseable JSON.",
                confidence=0.0,
                provenance=["loop_planner.generate_backlog"],
                error=error,
                hint=PLAN_UNUSABLE_HINT,
            )
        return self._json_to_milestones(parsed.unwrap())

    last_unread: str = ""

    def load(self) -> list[Milestone] | None:
        """Load a previously persisted backlog, if any.

        The file may have been written by someone else: it is read with a size
        cap and a milestone cap, a link is refused, a row that is not an object
        or has no text fields is skipped. A file that cannot be used is
        reported as unread in ``last_unread`` (and None is returned).
        """
        self.last_unread = ""
        path = self.backlog_path
        try:
            check_state_path(path)
        except OSError:
            return self._unread("it is in a link or a junction")
        try:
            if not path.exists() and not path.is_symlink():
                return None
            if path.is_symlink() or not path.is_file():
                return self._unread("it is a link or not a file")
            with path.open("rb") as handle:
                raw = handle.read(MAX_BACKLOG_BYTES + 1)
        except OSError as exc:
            return self._unread(f"it cannot be read: {exc.__class__.__name__}")
        if len(raw) > MAX_BACKLOG_BYTES:
            return self._unread("it is too large")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return self._unread("it is not valid JSON")
        rows = data.get("milestones") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return self._unread("it has no list of milestones")
        if len(rows) > MAX_MILESTONES:
            return self._unread(f"it has more than {MAX_MILESTONES} milestones")
        milestones: list[Milestone] = []
        for row in rows:
            milestone = self._milestone_from(row)
            if milestone is not None:
                milestones.append(milestone)
        if not milestones:
            return self._unread("it has no usable milestone")
        return milestones

    def keep_unread(self) -> str:
        """Move an unreadable backlog file aside; the new name, or "" if not moved.

        Only a plain file moves; a link or a folder stays where it is (a save
        then refuses it and says so). An older ``.unread`` file is replaced.
        """
        path = self.backlog_path
        aside = path.with_name(path.name + ".unread")
        try:
            if path.is_symlink() or not path.is_file():
                return ""
            check_state_path(aside)
            os.replace(path, aside)
        except OSError as exc:
            print(f"[loop_planner] backlog not moved aside: {exc}", flush=True)
            return ""
        return aside.name

    def _unread(self, why: str) -> list[Milestone] | None:
        self.last_unread = why
        return None

    @staticmethod
    def _text(value: Any) -> str:
        """A text field: text or a plain number as text, anything else empty."""
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return ""
        return str(value).strip()

    def _milestone_from(self, row: Any) -> Milestone | None:
        if not isinstance(row, dict):
            return None
        fields = {
            name: self._text(row.get(name))
            for name in ("id", "description", "acceptance")
        }
        status = row.get("status", "open")
        if not all(fields.values()) or not isinstance(status, str):
            return None
        try:
            return Milestone(status=status, **fields)
        except ValueError:
            return None

    def save(self, milestones: list[Milestone]) -> Path:
        """Persist the backlog to disk, whole or not at all."""
        check_state_path(self.backlog_path)  # B-213: never through a link
        payload = {
            "milestones": [asdict(milestone) for milestone in milestones],
        }
        write_atomic(self.backlog_path, json.dumps(payload, indent=2).encode("utf-8"))
        return self.backlog_path

    @staticmethod
    def next_open(milestones: list[Milestone]) -> Milestone | None:
        """Return the first open milestone, or None if all are done/blocked."""
        for milestone in milestones:
            if milestone.status == "open":
                return milestone
        return None

    @staticmethod
    def mark_done(milestones: list[Milestone], milestone_id: str) -> list[Milestone]:
        """Return a new milestone list with the given id marked done."""
        result: list[Milestone] = []
        found = False
        for milestone in milestones:
            if milestone.id == milestone_id:
                found = True
                result.append(
                    Milestone(
                        id=milestone.id,
                        description=milestone.description,
                        acceptance=milestone.acceptance,
                        status="done",
                    )
                )
            else:
                result.append(milestone)
        if not found:
            raise KeyError(f"Milestone not found: {milestone_id}")
        return result


# RACT v0.7.2 - Evidence and Replay
