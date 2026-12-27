from __future__ import annotations


"""Core Management LM interface for RACT.

The manager turns a user intent into a structured plan by calling a configured
provider with a system prompt. The plan is Rooted because its validity depends
on the assumption that the provider returned well-formed JSON.
"""

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ract import egress_ledger, hidden_text
from ract.model_output import describe_output_problem, finish_reason, strip_reasoning
from ract.providers.base import ProviderAdapter
from ract.providers.model_reply import alias_finish
from ract.rooted import DEFAULT_CONFIDENCE_FLOOR, Rooted
from ract.temperature_router import TemperatureRouter


def _artifact_name(raw: object) -> str:
    """The planned file name, without line endings (package 5, H2).

    A trailing space is kept on purpose: it is a name Windows drops, and the path check
    refuses it with a sentence rather than writing a different file. Leading spaces are
    removed as the old strip did (a kept one wrote into a new folder whose name starts
    with a space), and a name of only spaces is no file, as before.
    """
    if raw is None:
        return ""
    text = str(raw).strip(chr(13) + chr(10))
    if not text.strip():
        return ""
    return text.lstrip()


@dataclass(frozen=True)
class Step:
    """One step in a RACT plan.

    A step normally asks a provider to produce an artifact. When *tool_call* is
    set, the step is dispatched to an MCP tool instead of a language model.
    """

    action: str
    provider_hint: str
    expected_artifact: str
    tool_call: dict[str, Any] | None = None
    # B-137: the request run as one step through the step agent loop, because
    # the model answered the planning request with tool calls or prose.
    # ``opening`` is that reply, given to the loop as its first turn.
    agent: bool = False
    opening: dict[str, Any] | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class Plan:
    """A structured plan produced by the management LM."""

    assumption: str
    confidence: float
    steps: list[Step]
    # B-137: False when the model went straight to tools (or answered in prose
    # twice) and the request became the one step.
    planned: bool = True


def _has_tool_calls(raw: dict[str, Any] | None) -> bool:
    """True when a chat-completion reply carries native tool calls."""
    if not isinstance(raw, dict):
        return False
    choices = raw.get("choices") or [{}]
    message = (choices[0] or {}).get("message") or {}
    return bool(message.get("tool_calls"))


# B-086: the second request after a reply with no plan steps, and the
# sentence the user sees when the second reply has none either.
NO_STEPS_HINT = "no_plan_steps"
# The hint of a plan RACT refuses as unusable (a reply with no plan, a cut one,
# an unfit confidence, a tool_call step with no tools). The loop reads it, not
# the words, which may quote the model.
PLAN_UNUSABLE_HINT = "plan_unusable"
# The hint of a plan whose steps depend on each other in a circle, after the
# model was asked once for a plan without one.
PLAN_CYCLE_HINT = "plan_dependency_cycle"
# The hint of a plan reply the provider cut at its output limit, so the stop
# can say the model ran out of room (often while thinking), not only that the
# plan could not be used.
PLAN_CUT_HINT = "plan_cut"
PLAN_UNUSABLE_HINTS = frozenset(
    {NO_STEPS_HINT, PLAN_UNUSABLE_HINT, PLAN_CYCLE_HINT, PLAN_CUT_HINT, "mcp"}
)
_REPLY_ECHO_CHARS = 4000
PLAN_SHAPE_REQUEST = (
    "That reply has no plan steps. Reply with only one JSON object of this shape, "
    "and nothing else: "
    '{"assumption": "<what you assume>", "confidence": <0 to 1>, "steps": '
    '[{"action": "<what this step does>", "provider_hint": "<a provider name>", '
    '"expected_artifact": "<the file it writes, or empty for an answer>"}]}'
)
NO_PLAN_SENTENCE = (
    "The model did not return a plan, also when asked again; try a larger model "
    "or /model."
)


def _extract_json(text: str) -> dict[str, Any] | None:
    """Extract the first JSON object from a model response.

    Uses json.JSONDecoder.raw_decode from each '{' position so trailing prose
    after the object does not break parsing. Falls back to a balanced-brace scan
    if the decoder cannot find a valid object.

    An object found after the first '{' counts only when it has a "steps" key:
    a plan cut inside a step otherwise yields a complete inner step object,
    which is not the plan.
    """
    decoder = json.JSONDecoder()
    first = text.find("{")
    start = 0
    while True:
        brace = text.find("{", start)
        if brace == -1:
            break
        try:
            obj, _idx = decoder.raw_decode(text, brace)
            if isinstance(obj, dict) and (brace == first or "steps" in obj):
                return obj
        except json.JSONDecodeError:
            pass
        start = brace + 1

    # LR:: Balanced-brace fallback for models that emit stray braces inside prose.
    depth = 0
    brace_start: int | None = None
    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                brace_start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and brace_start is not None:
                try:
                    obj = json.loads(text[brace_start : i + 1])
                except json.JSONDecodeError:
                    brace_start = None
                else:
                    if isinstance(obj, dict) and (
                        brace_start == first or "steps" in obj
                    ):
                        return obj
                    brace_start = None
    return None


class Manager:
    """Thin wrapper around the provider that produces structured plans."""

    def __init__(
        self,
        provider: ProviderAdapter,
        system_prompt: str,
        tools_description: str | None = None,
        temperature_router: TemperatureRouter | None = None,
    ) -> None:
        self.provider = provider
        self.system_prompt = system_prompt
        self.tools_description = tools_description or ""
        self.temperature_router = temperature_router or TemperatureRouter()
        # B-137: set by the harness when the step agent loop is on; prose twice
        # then becomes the one step, else it ends with the plain sentence (B-086).
        self.agent_steps = False

    def _full_system_prompt(self) -> str:
        """Return the system prompt with optional MCP tools appendix."""
        if self.tools_description:
            return f"{self.system_prompt}\n\n{self.tools_description}"
        # A line is dropped whole: in a custom prompt, a line that mixes
        # tool_call with other fields goes too.
        # No tools: the prompt must not offer tool_call steps at all. Lines
        # that describe them are left out, so the one notice below is the
        # only mention, and a model is not led to plan a step that is refused.
        base = "\n".join(
            line for line in self.system_prompt.splitlines() if "tool_call" not in line
        )
        return (
            f"{base}\n\n"
            "No MCP tools are configured for this project. Do not emit tool_call "
            "steps. Use normal provider steps with provider_hint values like 'local', "
            "'openai', or 'code'."
        )

    @classmethod
    def from_path(
        cls,
        provider: ProviderAdapter,
        prompt_path: Path,
        tools_description: str | None = None,
        temperature_router: TemperatureRouter | None = None,
    ) -> Rooted["Manager"]:
        """Build a Manager from a prompt file, returning Rooted failure if missing."""
        try:
            system_prompt = prompt_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return Rooted(
                value=None,
                assumption=f"Manager prompt file exists: {prompt_path}",
                confidence=0.0,
                provenance=["manager.from_path"],
                error=f"Prompt file not found: {prompt_path}",
            )
        except OSError as exc:
            return Rooted(
                value=None,
                assumption=f"Manager prompt file is readable: {prompt_path}",
                confidence=0.0,
                provenance=["manager.from_path"],
                error=f"Failed to read prompt file: {exc}",
            )
        # V7-R05: the prompt file can come from the repository. A direction or tag
        # character refuses it; other hidden characters reach the model escaped.
        try:
            system_prompt = hidden_text.for_model(
                system_prompt, f"prompt file {prompt_path}"
            )
        except hidden_text.HiddenTextRefused as exc:
            return Rooted(
                value=None,
                assumption=f"Prompt file holds no hidden characters: {prompt_path}",
                confidence=0.0,
                provenance=["manager.from_path"],
                error=str(exc),
            )
        return Rooted(
            value=cls(
                provider,
                system_prompt,
                tools_description=tools_description,
                temperature_router=temperature_router,
            ),
            assumption="Manager prompt loaded successfully.",
            confidence=1.0,
            provenance=["manager.from_path"],
        )

    def plan(self, intent: str) -> Rooted[Plan]:
        """Ask the management LM to produce a Rooted plan for the intent.

        LR:: A weak model often answers the intent in prose, and the user saw
        "Plan contains no steps." (B-086, J9). A reply with no plan steps gets
        one more request that quotes the JSON shape; a second reply with none
        ends with one plain sentence. Prose never runs as a plan.
        """
        messages = [
            {"role": "system", "content": self._full_system_prompt()},
            {"role": "user", "content": f"Intent: {intent}\nEmit the JSON plan now."},
        ]
        first = self._plan_once(intent, messages)
        if not first.is_ok() and _has_tool_calls(self._last_raw):
            # B-137: the model went straight to tools; nothing of its reply is lost.
            return self._agent_plan(intent, self._last_raw)
        if first.is_ok() or first.hint != NO_STEPS_HINT:
            return first
        reply = self._last_reply[:_REPLY_ECHO_CHARS]
        retry = [
            *messages,
            {"role": "assistant", "content": reply},
            {"role": "user", "content": PLAN_SHAPE_REQUEST},
        ]
        second = self._plan_once(intent, retry)
        if not second.is_ok() and _has_tool_calls(self._last_raw):
            return self._agent_plan(intent, self._last_raw)
        if second.is_ok() or second.hint != NO_STEPS_HINT:
            return second
        if self.agent_steps:
            # B-137: prose twice, and the step agent loop is on: the request is
            # the one step, and the loop asks the model again with the tools (a
            # prose reply replayed as its first turn would end the loop at once).
            return self._agent_plan(intent, None)
        return Rooted(
            value=None,
            assumption="The management LM returns a JSON plan with steps.",
            confidence=0.0,
            provenance=["manager.plan"],
            error=NO_PLAN_SENTENCE,
            hint=NO_STEPS_HINT,
        )

    def ask_text(self, prompt: str, *, intent: str = "") -> Rooted[str]:
        """One request whose reply is returned as it came, not read as a plan.

        LR:: The milestone planner needs the model's own words: the plan
        request carries the step shape, which is the wrong ask for a list of
        milestones, and it asks again when the reply has no steps. The reply
        is handed back exactly as received (reasoning and all); the caller
        decides what to read from it.
        """
        messages = [{"role": "user", "content": prompt}]
        self.last_finish = ""
        temperature = self.temperature_router.for_plan(intent)
        # 4096 is one of the harness's default sizes, which the provider does
        # not send as a cap (output limits belong on the input side): a model
        # that thinks first is not cut by a fixed limit. A max_tokens in the
        # provider block still applies, and a host whose API needs a cap gets
        # 4096. A reply the provider reports as cut is never used as a plan.
        with egress_ledger.purpose("plan", role="manager"):
            response = self.provider.complete(
                messages, max_tokens=4096, temperature=temperature
            )
        if not response.is_ok():
            return Rooted(
                value=None,
                assumption="The management LM provider is healthy.",
                confidence=0.0,
                provenance=["manager.ask_text"],
                error=f"Provider call failed: {response.error}",
            )
        raw = response.unwrap()
        # "length" when the provider says the reply was cut at its limit.
        self.last_finish = finish_reason(raw)
        try:
            content = raw["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError):
            content = ""
        return Rooted(
            value=content if isinstance(content, str) else "",
            assumption="The management LM answered.",
            confidence=1.0,
            provenance=["manager.ask_text"],
        )

    def _agent_plan(self, intent: str, opening: dict[str, Any] | None) -> Rooted[Plan]:
        """The request as the one step, through the step agent loop (B-137)."""
        return Rooted(
            value=Plan(
                assumption=(
                    "The model went straight to tools (or answered in prose); the "
                    "request is the one step."
                ),
                # The one step is the request itself, nothing guessed; the
                # Planner passes this on, and under 0.7 it is not ok.
                confidence=1.0,
                steps=[
                    Step(
                        action=intent,
                        provider_hint="",
                        expected_artifact="",
                        agent=True,
                        opening=opening,
                    )
                ],
                planned=False,
            ),
            assumption="planned: no (the model went straight to tools)",
            # Turning the request into its one step is certain, as for an asked
            # question. Below the floor (0.7) the harness read it as "Planning
            # failed: None" (the J4 flip, B-137).
            confidence=1.0,
            provenance=["manager.plan", "agent_plan"],
        )

    def _plan_once(self, intent: str, messages: list[dict[str, str]]) -> Rooted[Plan]:
        """One planning request; the reply's text is kept in ``_last_reply`` for a retry."""
        self._last_reply = ""
        self._last_raw: dict[str, Any] = {}
        temperature = self.temperature_router.for_plan(intent)
        with egress_ledger.purpose("plan", role="manager"):
            response_rooted = self.provider.complete(
                messages, max_tokens=1024, temperature=temperature
            )
        if not response_rooted.is_ok():
            return Rooted(
                value=None,
                assumption="The management LM provider is healthy and returns valid JSON.",
                confidence=0.0,
                provenance=["manager.plan"],
                error=f"Provider call failed: {response_rooted.error}",
            )

        raw = response_rooted.unwrap()
        message = raw.get("choices", [{}])[0].get("message", {})
        content = message.get("content") or ""
        self._last_reply = content
        self._last_raw = raw
        # Inline <think> blocks can contain JSON-looking fragments; parse only
        # what the model presented as its answer.
        finish = alias_finish(raw.get("choices", [{}])[0].get("finish_reason"))
        if finish == "length":
            # A reply the provider reports as cut at its output limit is never
            # used as a plan, even when its JSON closed, and is not asked for
            # again: one request, then the run stops with the plain reason.
            return Rooted(
                value=None,
                assumption="The management LM returns a whole JSON plan.",
                confidence=0.0,
                provenance=["manager.plan"],
                error=(
                    "Could not parse JSON plan from model response. "
                    + describe_output_problem(raw, wanted="JSON plan")
                    + " The cut reply was not used."
                ),
                hint=PLAN_CUT_HINT,
            )
        parsed = _extract_json(strip_reasoning(content))
        if parsed is None:
            # Prose that holds no plan: the caller asks once more (a format
            # problem, never a length stop).
            prose = bool(strip_reasoning(content).strip())
            return Rooted(
                value=None,
                assumption="The management LM returns a JSON plan matching the expected schema.",
                confidence=0.0,
                provenance=["manager.plan"],
                error=(
                    "Could not parse JSON plan from model response. "
                    + describe_output_problem(raw, wanted="JSON plan")
                ),
                hint=NO_STEPS_HINT if prose else PLAN_UNUSABLE_HINT,
            )

        steps = []
        mcp_available = bool(self.tools_description)
        for item in parsed.get("steps", []):
            tool_call = item.get("tool_call")
            if tool_call is not None and not isinstance(tool_call, dict):
                tool_call = None
            if tool_call is not None and not mcp_available:
                return Rooted(
                    value=None,
                    assumption="The plan respects the absence of configured MCP tools.",
                    confidence=0.0,
                    provenance=["manager.plan"],
                    error="Plan contains a tool_call step, but no MCP tools are configured.",
                    hint="mcp",
                )
            action = str(item.get("action", ""))
            # LR:: An empty expected_artifact is an answer step (B-042): the
            # reply is shown, nothing is written. It used to become output.txt
            # or test_results.txt, so a question wrote a file into the repo.
            expected_artifact = _artifact_name(item.get("expected_artifact"))
            steps.append(
                Step(
                    action=action,
                    provider_hint=str(item.get("provider_hint", "")),
                    expected_artifact=expected_artifact,
                    tool_call=tool_call,
                )
            )

        confidence = float(parsed.get("confidence", 1.0))
        if not math.isfinite(confidence):
            # B-8s: json.loads and float() both accept NaN and Infinity, and
            # a non-finite value sails through the floor check below. Such a
            # plan would poison the event stream and the session file with
            # literals that are not valid JSON, so it is refused here, like
            # any other malformed plan.
            return Rooted(
                value=None,
                assumption=parsed.get("assumption", ""),
                confidence=0.0,
                provenance=["manager.plan"],
                error=(
                    f"Plan confidence {parsed.get('confidence')!r} is not a "
                    "finite number."
                ),
                hint=PLAN_UNUSABLE_HINT,
            )
        if confidence < DEFAULT_CONFIDENCE_FLOOR:
            return Rooted(
                value=None,
                assumption=parsed.get("assumption", ""),
                confidence=confidence,
                provenance=["manager.plan"],
                error=f"Plan confidence {confidence} is below the floor.",
                hint=PLAN_UNUSABLE_HINT,
            )
        if not steps:
            # A plan with no steps: the caller asks once more too (B-086).
            return Rooted(
                value=None,
                assumption="The management LM returns a plan with at least one step.",
                confidence=0.0,
                provenance=["manager.plan"],
                error="Plan contains no steps.",
                hint=NO_STEPS_HINT,
            )

        return Rooted(
            value=Plan(
                assumption=parsed.get("assumption", ""),
                confidence=confidence,
                steps=steps,
            ),
            assumption=parsed.get("assumption", ""),
            confidence=confidence,
            provenance=["manager.plan"],
        )


# RACT v0.7.1 - Evidence and Replay
