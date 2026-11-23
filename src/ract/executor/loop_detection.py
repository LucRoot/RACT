"""Loop detection over tool calls (V7-R14).

The detector watches the tool calls of one agent loop (a step, or an answer). It stops the run and asks the
operator when a call repeats with an unchanged result three times, when two
calls alternate (A, B, A, B) with unchanged results, when many calls return the
same output, or when one file is edited more often than the limit.

It is a pure check: it reads nothing, writes nothing and approves nothing. A
stop is a question to the operator, and the run does not continue past it. A
repeat whose result changes is polling, not a loop, and is not counted.
"""

from __future__ import annotations

import hashlib
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field

from ract.canonical import dumps_jcs

REPEATS = 3
STAGNATION_LIMIT = 5
EDIT_LIMIT = 8
HISTORY = 32

_ASK = {
    "identical_repeat": (
        "The same tool call returned the same result {n} times. "
        "RACT stopped the step; it goes on only if you ask again."
    ),
    "alternation": (
        "Two tool calls alternate with the same results each time. "
        "RACT stopped the step; it goes on only if you ask again."
    ),
    "stagnation": (
        "Several different tool calls returned the same output. "
        "RACT stopped the step; it goes on only if you ask again."
    ),
    "file_edits": (
        "One file was edited more than {n} times in this step. "
        "RACT stopped the step; it goes on only if you ask again."
    ),
}


def digest_of(value: object) -> str:
    """The SHA-256 of the canonical JSON form of *value*."""
    return hashlib.sha256(dumps_jcs(value)).hexdigest()


@dataclass(frozen=True)
class Call:
    """One tool call: the tool and the digest of its arguments."""

    tool_id: str
    args_digest: str


@dataclass(frozen=True)
class Observation:
    """What one call returned: the digest of its result."""

    result_digest: str


@dataclass(frozen=True)
class LoopVerdict:
    """Whether the run must stop, why, and the question to put to the operator."""

    stop: bool
    reason: str | None = None
    ask_text: str = ""
    # The same finding worded for the model (no instruction to the operator).
    model_text: str = ""


_GO_ON = LoopVerdict(stop=False)


@dataclass
class LoopDetector:
    """The state of one agent loop's tool calls (one step, or one answer)."""

    repeats: int = REPEATS
    stagnation_limit: int = STAGNATION_LIMIT
    edit_limit: int = EDIT_LIMIT
    _history: deque[tuple[Call, Observation]] = field(
        default_factory=lambda: deque(maxlen=HISTORY)
    )
    _edits: dict[str, int] = field(default_factory=dict)
    # Every (call, result) pair of the run, back to back or not: the same call
    # with the same result three times anywhere is a loop (A, B, A, C, A).
    _pairs: dict[tuple[Call, Observation], int] = field(default_factory=dict)
    _stopped: LoopVerdict | None = None

    def observe(
        self,
        call: Call,
        observation: Observation,
        *,
        edit_path: str | None = None,
        edit_paths: Iterable[str] = (),
    ) -> LoopVerdict:
        """Record one call and its result; return the verdict for the run so far.

        *edit_path* (or *edit_paths*, for a call that writes several files)
        names the files the call changed; each counts toward the edit limit.
        """
        if self._stopped is not None:
            return self._stopped
        self._history.append((call, observation))
        pair = (call, observation)
        self._pairs[pair] = self._pairs.get(pair, 0) + 1
        paths = [*edit_paths, *([edit_path] if edit_path is not None else [])]
        for path in dict.fromkeys(paths):
            self._edits[path] = self._edits.get(path, 0) + 1
        reason = self._reason(paths, pair)
        if reason is None:
            return _GO_ON
        text = _ASK[reason].format(n=self._count_for(reason))
        finding = text.split(" RACT stopped the step")[0]
        self._stopped = LoopVerdict(
            stop=True, reason=reason, ask_text=text, model_text=finding
        )
        return self._stopped

    def _count_for(self, reason: str) -> int:
        if reason == "identical_repeat":
            return self.repeats
        if reason == "file_edits":
            return self.edit_limit
        return 0

    def _reason(self, paths: list[str], pair: tuple[Call, Observation]) -> str | None:
        history = list(self._history)
        if self._pairs[pair] >= self.repeats:
            return "identical_repeat"
        if len(history) >= 4 and _alternates(history[-4:]):
            return "alternation"
        if len(history) >= self.stagnation_limit:
            window = history[-self.stagnation_limit :]
            same_output = len({obs.result_digest for _, obs in window}) == 1
            distinct_calls = len({call for call, _ in window}) > 1
            if same_output and distinct_calls:
                return "stagnation"
        if any(self._edits[path] > self.edit_limit for path in paths):
            return "file_edits"
        return None


def _alternates(window: list[tuple[Call, Observation]]) -> bool:
    """True for A, B, A, B where each call returns the same result every time."""
    (a, ra), (b, rb), (a2, ra2), (b2, rb2) = window
    if a == b or a != a2 or b != b2:
        return False
    return ra == ra2 and rb == rb2
