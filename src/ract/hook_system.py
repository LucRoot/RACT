from __future__ import annotations


import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List

from ract.manager import Plan, Step


# V7-17 (spec WP2.2): a hook file comes from the repository, so it is read as hostile
# input: a plain file name, no link, a size cap checked before parsing, one JSON object
# with a closed set of keys. A file that fails is recorded and never run.
MAX_HOOK_FILE_BYTES = 16 * 1024
# A hook's stdout and stderr are kept up to this many characters each. A policy hook
# whose stdout is longer is a denial.
MAX_HOOK_OUTPUT_CHARS = 16 * 1024
HOOK_TIMEOUT_SECONDS = 30
# V7-R02, V7-R22: a model-request observer hook gets at most this long, so an
# observer cannot stall a run (a policy hook keeps HOOK_TIMEOUT_SECONDS). A
# hooks folder can be given a shorter limit, never a longer one.
OBSERVER_TIMEOUT_SECONDS = 5.0
# How often a running hook checks whether its turn was cancelled.
_CANCEL_POLL_SECONDS = 0.2


class HookInterrupted(Exception):
    """A hook stopped because its turn was cancelled; the action it guarded is denied."""


_REQUIRED_KEYS = frozenset({"phase", "name", "command"})
_OPTIONAL_KEYS = frozenset({"can_block", "permissions", "on"})
_HOOK_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
# The event a notify hook names in its ``on`` key: a plain dotted kind.
_EVENT_NAME = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){0,7}")
DECISIONS = ("allow", "deny", "ask")
# The hook phases. ``pre`` and ``post`` run around each step; ``before-request``
# and ``after-request`` run around each model request (V7-R22); ``notify`` runs
# when the event its ``on`` key names happens; ``pre-compact`` runs before an
# agent loop's conversation is compacted (V7-R17). A hook with ``can_block``
# is a policy hook only in a blocking phase (pre, before-request,
# pre-compact); elsewhere it observes. A notify hook is always an observer:
# one that asks to block is refused.
BEFORE_REQUEST = "before-request"
AFTER_REQUEST = "after-request"
NOTIFY = "notify"
# V7-R17: runs before an agent loop's conversation is compacted. A policy hook
# here can only veto the compaction (deny, ask or any failure); it never adds
# to the context. ``ract.context_keeper`` runs it.
PRE_COMPACT = "pre-compact"
PHASES = ("pre", "post", BEFORE_REQUEST, AFTER_REQUEST, NOTIFY, PRE_COMPACT)
BLOCKING_PHASES = frozenset({"pre", BEFORE_REQUEST, PRE_COMPACT})
MODEL_PHASES = frozenset({BEFORE_REQUEST, AFTER_REQUEST})
# The phases whose observer hooks are stopped after the observer timeout.
OBSERVER_PHASES = MODEL_PHASES | {NOTIFY, PRE_COMPACT}


class HookFileRefused(ValueError):
    """A hook file that is not run; the message says why."""


_BOMS: tuple[tuple[bytes, str], ...] = (
    (b"\x00\x00\xfe\xff", "utf-32-be"),
    (b"\xff\xfe\x00\x00", "utf-32-le"),
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xfe\xff", "utf-16-be"),
    (b"\xff\xfe", "utf-16-le"),
)


def _may_block(path: Path) -> bool:
    """False only when a refused hook file is surely an observer, else True (it then denies).

    Surely an observer: the file decodes (UTF-8, or UTF-8, UTF-16 or UTF-32 with a
    byte order mark) as one JSON object whose can_block is absent or false. Any other
    refused file, unreadable, too large, not JSON or not an object, may have been
    meant as a policy hook, so a pre-phase one denies instead of failing open. A
    link or anything but a regular file is never opened (a pipe would wait forever).
    """
    if path.is_symlink() or not path.is_file():
        return True
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_HOOK_FILE_BYTES + 1)
    except OSError as exc:
        print(f"[hooks] could not read a refused hook file: {exc}", flush=True)
        return True
    if len(raw) > MAX_HOOK_FILE_BYTES:
        return True
    encoding = "utf-8"
    for bom, name in _BOMS:
        if raw.startswith(bom):
            raw, encoding = raw[len(bom) :], name
            break
    try:
        data = json.loads(raw.decode(encoding))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return True
    return not isinstance(data, dict) or data.get("can_block", False) is not False


def read_hook_file(path: Path, phase: str) -> Dict[str, Any]:
    """The hook definition in *path*, or HookFileRefused."""
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted  # noqa: PLC0415

    if path.is_symlink():
        raise HookFileRefused("the hook file is a link")
    if not path.is_file():
        raise HookFileRefused("the hook file is not a file")
    try:
        raw = read_untrusted(path, max_bytes=MAX_HOOK_FILE_BYTES)
    except UntrustedFileRefused as exc:
        if "larger than" in exc.reason:
            raise HookFileRefused(
                f"the hook file is larger than {MAX_HOOK_FILE_BYTES} bytes"
            ) from None
        raise HookFileRefused(f"the hook file {exc.reason}") from None
    if raw is None:
        raise HookFileRefused("the hook file is not a file")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise HookFileRefused("the hook file is not JSON") from None
    if not isinstance(data, dict):
        raise HookFileRefused("the hook file is not one JSON object")
    keys = set(data)
    missing = sorted(_REQUIRED_KEYS - keys)
    unknown = sorted(keys - _REQUIRED_KEYS - _OPTIONAL_KEYS)
    if missing:
        raise HookFileRefused(f"the hook file has no {', '.join(missing)}")
    if unknown:
        raise HookFileRefused(f"the hook file has unknown keys: {', '.join(unknown)}")
    if data["phase"] != phase:
        raise HookFileRefused(f"the hook file's phase is not {phase}")
    if phase == NOTIFY:
        event = data.get("on")
        # fullmatch: a trailing newline is refused, as "$" would let it pass.
        if not isinstance(event, str) or not _EVENT_NAME.fullmatch(event):
            raise HookFileRefused("a notify hook names its event in on")
    elif "on" in data:
        raise HookFileRefused("only a notify hook has an on key")
    name = data["name"]
    if not isinstance(name, str) or not _HOOK_NAME.match(name):
        raise HookFileRefused("the hook's name is not a plain name")
    if path.name != f"{phase}_{name}.json":
        raise HookFileRefused(
            f"the hook's name is not the one in its file name {path.name}"
        )
    command = data["command"]
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(part, str) and part for part in command)
    ):
        raise HookFileRefused("the hook's command is not a list of words")
    can_block = data.get("can_block", False)
    if not isinstance(can_block, bool):
        raise HookFileRefused("the hook's can_block is not true or false")
    if phase == NOTIFY and can_block:
        raise HookFileRefused("a notify hook is an observer and cannot block")
    permissions = None
    if "permissions" in data:
        from ract.extension_manifest import parse_permissions  # noqa: PLC0415

        permissions, refusal = parse_permissions(data["permissions"], kind="hook")
        if permissions is None:
            raise HookFileRefused(f"the hook's permissions are not readable: {refusal}")
        if permissions.model_body and phase not in MODEL_PHASES:
            raise HookFileRefused(
                "the hook declares model_body, which only a before-request or "
                "after-request hook can declare"
            )
    hook: Dict[str, Any] = {
        "phase": phase,
        "name": name,
        "command": list(command),
        "can_block": can_block,
        "permissions": permissions,
    }
    if phase == NOTIFY:
        hook["on"] = data["on"]
    return hook


def _kept(text: str) -> str:
    """Hook output as the report keeps it: redacted (a hook can print a secret), then capped."""
    from ract.redaction import redact  # noqa: PLC0415

    text = redact(text)
    if len(text) > MAX_HOOK_OUTPUT_CHARS:
        text = text[:MAX_HOOK_OUTPUT_CHARS] + "\n[output cut]"
    return text


def _failure_of(stdout: str, returncode: int) -> str:
    """Why a policy hook gave no clean answer, in words; empty when it gave one.

    A crash or any other non-zero exit, a timeout (exit -1), a command that
    could not start, output past the cap, output that is not one JSON object
    and an unknown decision are each a failure, and a failure is a denial.
    """
    if returncode == -1:
        return f"the policy hook timed out after {HOOK_TIMEOUT_SECONDS}s"
    if returncode != 0:
        return f"the policy hook exited {returncode}"
    if len(stdout) > MAX_HOOK_OUTPUT_CHARS:
        return "the policy hook printed more than the output cap"
    try:
        answer = json.loads(stdout)
    except (ValueError, RecursionError):
        return "the policy hook did not print one JSON object"
    if not isinstance(answer, dict) or answer.get("decision") not in DECISIONS:
        return "the policy hook printed no allow, deny or ask decision"
    return ""


def _decision_from(stdout: str, returncode: int) -> tuple[str, str]:
    """A policy hook's decision and reason; anything but a clean answer is a denial."""
    failure = _failure_of(stdout, returncode)
    if failure:
        return "deny", failure
    answer = json.loads(stdout)
    reason = answer.get("reason", "")
    if not isinstance(reason, str):
        reason = ""
    return str(answer["decision"]), reason


def _drop_typed_ahead() -> None:
    """Drop keys typed before the question, so only an answer typed after it counts.

    A console that is not a terminal (a pipe, a redirected run) has no
    type-ahead to drop, and the attempt only prints noise there, so it does
    not run.
    """
    import sys  # noqa: PLC0415

    from ract import console_interrupt  # noqa: PLC0415

    if not sys.stdin.isatty():
        return
    try:
        if sys.platform == "win32":
            import ctypes  # noqa: PLC0415
            import msvcrt  # noqa: PLC0415

            handle = msvcrt.get_osfhandle(sys.stdin.fileno())
            ctypes.windll.kernel32.FlushConsoleInputBuffer(handle)
        else:
            import termios  # noqa: PLC0415

            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        # Whatever was waiting is gone; a paste burst ends here.
        console_interrupt.note_input_flushed()
    except (OSError, ValueError, AttributeError) as exc:
        print(f"[hooks] could not drop typed-ahead input: {exc}", flush=True)


def person_can_answer(stream: Any = None) -> bool:
    """Whether a person can be asked a question now.

    In a run that reports to a session (a reporter is bound), only when a
    person is at that session's terminal: the turn then reads the answer
    from the session's console, as the step and plan questions do. A
    headless run binds a reporter with nobody there, so nobody is asked.
    A thread that carries no run's binding while a run is open (a thread
    started without the run's context) is never asked: it cannot say whose
    question it is. Otherwise, with no reporter, only at a real terminal:
    stdin and *stream* (stdout unless given) are both consoles and the run
    marker is absent (``terminal_gate.console_read_allowed``).
    """
    from ract import model_hooks, terminal_gate, turn_context  # noqa: PLC0415

    if turn_context.has_reporter():
        return turn_context.person_at_terminal()
    if model_hooks.outside_open_run():
        return False
    return terminal_gate.console_read_allowed(stream)


def record_operator_answer(
    kind: str,
    allowed: bool,
    *,
    tool: str = "",
    arguments: Any = None,
    cancelled: bool = False,
) -> bool:
    """Write the decision on a question of *kind* to the run's trace.

    One ``policy.decided`` event, through the tool gate's record helper:
    verdict ``allow`` or ``deny``, layer ``operator`` (the person
    answered), the kind as the rule, *tool* (an MCP tool call's qualified
    name, else empty) and the length of *arguments* only (0 when there are
    none). With *cancelled*, the turn was stopped before the question was
    asked: a ``deny`` with layer ``harness`` and reason ``cancelled``.
    With no trace open nothing is written and this returns True. Returns
    False when the event could not be written, for any reason (the reason
    is printed, escaped and masked, then cut); the caller then treats the
    answer as no, so nothing runs without its answer on record. It never
    raises.
    """
    # TraceUnavailable derives from BaseException, so it is named here too;
    # the run still stops at its next require_trace.
    from ract.trace.run_trace import TraceUnavailable  # noqa: PLC0415

    try:
        from ract.core.threat_model import CapabilityTier  # noqa: PLC0415
        from ract.tools import _record_decision  # noqa: PLC0415

        if cancelled:
            verdict, layer, reason = "deny", "harness", "cancelled"
        else:
            verdict = "allow" if allowed else "deny"
            layer = "operator"
            reason = f"the person answered {'yes' if allowed else 'no'}"
        _record_decision(
            tool[:200],
            arguments if isinstance(arguments, dict) else None,
            CapabilityTier.TIER_2_ENV,
            verdict,
            layer,
            kind,
            reason,
        )
    except (TraceUnavailable, Exception) as exc:  # noqa: BLE001 -- an unrecorded answer is a no, never a raise
        from ract import redaction  # noqa: PLC0415
        from ract.session_events import safe_text  # noqa: PLC0415

        why = redaction.body(
            " ".join(safe_text(f"{type(exc).__name__}: {exc}").split()), 300
        )
        print(
            f"[hooks] the answer could not be recorded ({why}); "
            "what it was for does not run",
            flush=True,
        )
        return False
    return True


def read_person_answer(prompt: str) -> str:
    """The person's answer to a question already announced, read at the console.

    The same channel as every other approval question: the question mark
    is held open while it waits (``question_gate``), so the session's
    type-ahead reader takes no key and the heartbeat prints nothing on the
    line; keys typed before the question are dropped first; a first Ctrl-C
    asks again and never answers (``console_interrupt.read_answer``).
    Raises ``EOFError`` when the console closed or a hard stop ended the
    read; the caller takes that as no. While it waits, a hard stop of the
    turn (``CancelSignal.set``) ends the read on Windows, through the same
    console cancel a Ctrl-C uses (``console_interrupt.cancel_thread_read``),
    so a question left waiting by a stopped turn does not keep the console.
    Elsewhere, at a terminal, a Ctrl-C or a hard stop ends the read
    (``console_interrupt.cancel_open_read``); when stdin is not a terminal
    the read waits for its answer.
    """
    import threading  # noqa: PLC0415

    from ract import console_interrupt, question_gate, turn_context  # noqa: PLC0415

    reader = threading.get_native_id()

    def end_read() -> None:
        console_interrupt.cancel_thread_read(reader)

    question_gate.open_question()
    try:
        _drop_typed_ahead()
        with turn_context.on_abort(end_read):
            return console_interrupt.read_answer(prompt)
    finally:
        question_gate.close_question()


def ask_operator(
    question: str, *, kind: str, tool: str = "", arguments: Any = None
) -> bool | None:
    """A policy hook's ask, put to the person (V7-17).

    Asked at a real terminal, or in a session turn with a person at the
    session's terminal (``person_can_answer``). Returns True only for "y"
    or "yes", False for any other answer, a closed console or Ctrl-C, and
    None when no one can be asked (no terminal, or a headless run). A turn
    already cancelled is not asked: the answer is False, recorded as a
    harness deny with reason ``cancelled``. It never reads a
    mode, a plan approval or an earlier answer: an ask is a question of its
    own, and keys typed before it is shown are dropped. When it is asked,
    the run's notify hooks hear ``approval.requested`` with *kind* first,
    and the answer is written to the trace (``record_operator_answer``,
    with *tool* and the length of *arguments*); an answer the trace cannot
    take is False.
    """
    from ract import approval_notice, turn_context  # noqa: PLC0415

    if not person_can_answer():
        # Nobody can be asked: the question resolves as denied and is listed.
        action = question.strip()
        if action.endswith("[y/N]"):
            action = action[: -len("[y/N]")].rstrip()
        approval_notice.unanswered(kind, action)
        return None
    if turn_context.cancelled():
        # The turn was stopped: nobody is asked for it any more. The deny is
        # recorded as the harness's; if that record fails, the deny stands.
        record_operator_answer(
            kind, False, tool=tool, arguments=arguments, cancelled=True
        )
        return False
    approval_notice.requested(kind)
    try:
        # The one question reader: a first Ctrl-C never answers for the operator.
        allowed = read_person_answer(question).strip().lower() in ("y", "yes")
    except EOFError:
        allowed = False
    if not record_operator_answer(kind, allowed, tool=tool, arguments=arguments):
        return False
    return allowed


def operator_ask(
    kind: str, *, tool: str = "", arguments: Any = None
) -> Callable[[str], bool | None]:
    """``ask_operator`` for one kind of question, as a one-argument ask."""

    def ask(question: str) -> bool | None:
        return ask_operator(question, kind=kind, tool=tool, arguments=arguments)

    return ask


def _turn_cancelled() -> bool:
    """True once the turn this runs in was interrupted (Ctrl-C) or cancelled."""
    from ract import turn_context  # noqa: PLC0415

    return turn_context.cancelled() or turn_context.stop_requested()


def _run_bounded(
    command: List[str],
    env: Dict[str, str],
    stdin_bytes: bytes | None = None,
    *,
    timeout: float | None = None,
    out_limit: int | None = None,
    err_limit: int | None = None,
    cwd: Any = None,
    cancelled: Any = _turn_cancelled,
    on_start: Any = None,
    deadline: float | None = None,
) -> tuple[int, str, str, str]:
    """Run *command* keeping at most the output cap of each stream (P2: bounded memory).

    The last item names the stream that went past its cap (``out`` or
    ``err``), or is empty when neither did.

    *deadline* (a ``time.monotonic`` value) bounds the whole call: the wait
    for the process and the wait for its output after it is stopped. Output
    still open at the deadline (a process outside the tree holding the
    pipe) is not waited for.

    The hook gets no terminal: stdin is empty (or *stdin_bytes*, after which it
    is closed), and it runs in a session of its own (POSIX) or in a console of
    its own that has no window (Windows), not RACT's. (With no console at all,
    each console program it started would open a visible window of its own.)
    A program that reaches for RACT's console on its own (it
    can attach to it on Windows) is not stopped by this; a caller that asks
    a question after a hook drops the pending input first. A process that prints
    past the cap (*out_limit* and *err_limit* bytes, by default the hook output
    cap) is stopped and the result says so. When it ends, is stopped, times out
    (*timeout* seconds, ``TimeoutExpired``) or its turn is cancelled
    (*cancelled* returns True, ``HookInterrupted``), its whole process tree is
    stopped, so a child it left behind neither holds the output pipes nor
    outlives it. Undecodable bytes are replaced, never raised. *on_start*,
    when given, is called once the process exists (it must not raise).
    """
    import threading  # noqa: PLC0415

    from ract import tree_snapshot  # noqa: PLC0415
    from ract.executor import process_group  # noqa: PLC0415

    # A repository program (a hook, a stdio MCP server's call) can change the
    # tree: the turn's snapshot finishes first. A stop during the wait is a
    # hook stopped by its turn.
    try:
        tree_snapshot.wait_for_snapshot()
    except tree_snapshot.SnapshotWaitStopped as exc:
        raise HookInterrupted(str(exc)) from None
    if deadline is not None and time.monotonic() >= deadline:
        # The wait used up the time: a program with no time left never starts.
        raise subprocess.TimeoutExpired(command, 0)
    default_limit = MAX_HOOK_OUTPUT_CHARS * 4 + 1  # bytes; the cap in any encoding
    limits = {
        "out": default_limit if out_limit is None else out_limit,
        "err": default_limit if err_limit is None else err_limit,
    }
    wait_for = HOOK_TIMEOUT_SECONDS if timeout is None else timeout
    handle = process_group.spawn(
        command,
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL if stdin_bytes is None else subprocess.PIPE,
        extra_creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    proc = handle.popen
    if on_start is not None:
        on_start()
    if stdin_bytes is not None:
        stdin_stream = proc.stdin

        def feed() -> None:
            if stdin_stream is None:
                return
            try:
                stdin_stream.write(stdin_bytes)
            except (OSError, ValueError) as exc:
                # A hook that exits without reading its input is not a crash here.
                print(f"[hooks] a hook did not take its input: {exc}", flush=True)
            finally:
                try:
                    stdin_stream.close()
                except (OSError, ValueError) as exc:
                    print(f"[hooks] a hook's input did not close: {exc}", flush=True)

        threading.Thread(target=feed, daemon=True).start()
    kept: Dict[str, bytearray] = {"out": bytearray(), "err": bytearray()}
    over = threading.Event()
    overflowed: List[str] = []
    stopping = threading.Lock()

    def stop_tree() -> None:
        with stopping:
            process_group.stop_group(handle)

    def drain(stream: Any, key: str) -> None:
        while True:
            try:
                chunk = os.read(
                    stream.fileno(), 8192
                )  # returns what is there, no wait for a full block
            except (OSError, ValueError) as exc:
                print(f"[hooks] a hook's output stream closed: {exc}", flush=True)
                return
            if not chunk:
                return
            room = limits[key] - len(kept[key])
            if room > 0:
                kept[key] += chunk[:room]
            if len(chunk) > room:
                overflowed.append(key)
                over.set()
                stop_tree()
                return

    readers = [
        threading.Thread(target=drain, args=(proc.stdout, "out"), daemon=True),
        threading.Thread(target=drain, args=(proc.stderr, "err"), daemon=True),
    ]
    for reader in readers:
        reader.start()
    until = time.monotonic() + wait_for
    if deadline is not None:
        until = min(until, deadline)

    def join_wait(cap: float) -> float:
        """At most *cap* seconds, and never past the caller's deadline."""
        if deadline is None:
            return cap
        return max(0.0, min(cap, deadline - time.monotonic()))

    try:
        while True:
            remaining = until - time.monotonic()
            try:
                returncode = proc.wait(
                    timeout=max(0.0, min(_CANCEL_POLL_SECONDS, remaining))
                )
                break
            except subprocess.TimeoutExpired:
                if cancelled is not None and cancelled():
                    stop_tree()
                    raise HookInterrupted() from None
                if time.monotonic() >= until:
                    stop_tree()
                    raise
    finally:
        for reader in readers:
            reader.join(timeout=join_wait(1))
        stop_tree()
        for reader in readers:
            reader.join(timeout=join_wait(5))
        if not any(reader.is_alive() for reader in readers):
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
    stdout = kept["out"].decode("utf-8", errors="replace")
    stderr = kept["err"].decode("utf-8", errors="replace")
    if over.is_set():
        which = overflowed[0] if overflowed else "out"
        return (returncode if returncode != 0 else -3), stdout, stderr, which
    return returncode, stdout, stderr, ""


def policy_decision(results: List[Dict[str, Any]]) -> tuple[str, str]:
    """The step's decision from its policy hooks: deny wins, then ask, else allow.

    Observer hooks (no can_block) never count: their exit code and output cannot
    deny or approve anything. A policy hook can only add a denial or an approval
    request; ``allow`` changes nothing.
    """
    asks: List[str] = []
    for result in results:
        if not result.get("can_block"):
            continue
        decision = result.get("decision", "deny")
        reason = str(result.get("reason") or "")
        name = str(result.get("name", "?"))
        if decision == "deny":
            return "deny", f"policy hook {name}: {reason or 'denied'}"
        if decision == "ask":
            asks.append(f"policy hook {name}: {reason or 'asks for approval'}")
    if asks:
        return "ask", "; ".join(asks)
    return "allow", ""


@dataclass
class HookManager:
    """
    Register and run pre-step and post-step hooks.
    """

    base_dir: Path = field(default_factory=lambda: Path(".ract/hooks"))
    # Seconds a model-request observer hook may run; never above the default.
    observer_timeout: float = OBSERVER_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        self.base_dir = Path(self.base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        try:
            wanted = float(self.observer_timeout)
        except (TypeError, ValueError):
            wanted = OBSERVER_TIMEOUT_SECONDS
        if not wanted > 0:
            wanted = OBSERVER_TIMEOUT_SECONDS
        self.observer_timeout = min(wanted, OBSERVER_TIMEOUT_SECONDS)

    def _hook_path(self, phase: str, name: str) -> Path:
        return self.base_dir / f"{phase}_{name}.json"

    def register(self, phase: str, name: str, command: List[str]) -> None:
        """Persist a hook definition for a given phase."""
        # The operator registers it, so it declares that it executes its
        # command and receives no environment name beyond the minimal base.
        hook = {
            "phase": phase,
            "name": name,
            "command": command,
            "permissions": {"env": [], "executes": True},
        }
        self._hook_path(phase, name).write_text(json.dumps(hook), encoding="utf-8")

    def _load_hooks(self, phase: str) -> List[Dict[str, Any]]:
        """Each hook file of *phase*, read (V7-17), or a refusal record that is never run."""
        hooks: List[Dict[str, Any]] = []
        if not self.base_dir.exists():
            return hooks
        base = os.path.realpath(self.base_dir)
        expected = os.path.join(
            os.path.realpath(self.base_dir.parent), self.base_dir.name
        )
        if os.path.normcase(base) != os.path.normcase(expected):
            # The hooks folder is a link or junction: nothing in it is read.
            return [
                {
                    "phase": phase,
                    "name": "hooks-folder",
                    "refused": "the hooks folder is a link",
                    "policy_file": phase in BLOCKING_PHASES,
                }
            ]
        for path in sorted(self.base_dir.glob(f"{phase}_*.json")):
            try:
                hooks.append(read_hook_file(path, phase))
            except (HookFileRefused, OSError) as exc:
                hooks.append(
                    {
                        "phase": phase,
                        "name": path.stem[:64],
                        "refused": str(exc),
                        "policy_file": phase in BLOCKING_PHASES and _may_block(path),
                    }
                )
        return hooks

    def has_hooks(self, phase: str) -> bool:
        """True when any file of *phase* is in the hooks folder (cheap: no file is read).

        A hooks folder that is a link counts as having hooks, so that
        :meth:`run_hooks` refuses it (and a blocking phase denies).
        """
        if not self.base_dir.exists():
            return False
        if self.base_dir.is_symlink() or os.path.normcase(
            os.path.realpath(self.base_dir)
        ) != os.path.normcase(
            os.path.join(os.path.realpath(self.base_dir.parent), self.base_dir.name)
        ):
            return True
        return any(self.base_dir.glob(f"{phase}_*.json"))

    def run_hooks(
        self,
        phase: str,
        context: Dict[str, str],
        *,
        event: Dict[str, Any] | None = None,
        body: str | None = None,
        on: str | None = None,
        budget: float | None = None,
    ) -> List[Dict[str, Any]]:
        """Execute every hook for the given phase.

        In the notify phase only the hooks whose ``on`` key is *on* run; a
        refused notify file is still reported, since its event cannot be read.

        With *budget* (seconds), all the hooks of this call share that much
        time, the wait for each hook's output after it is stopped included:
        each is stopped when it runs out, and a hook not started by then is
        skipped, with a result that says so.

        Each result has the exit code and the kept output (capped and redacted). A
        refused hook file is a result with ``returncode`` -2 and the reason, and is
        not run, and so is a hook that declares no permissions. A policy
        hook (``can_block``, pre, before-request or pre-compact phase only) also has its
        ``decision`` and ``reason``; anything but a clean answer is ``deny``,
        and then ``failure`` says what went wrong (V7-R02).

        For a model-request hook (V7-R22) *event* is written to its stdin as
        one JSON object, a copy; *body* is added as ``body`` only when the
        hook's own declaration says ``model_body: true``. The result says
        whether it was given (``body_given``).
        """
        from ract.extension_manifest import cut_env_to_declaration  # noqa: PLC0415

        from ract import tree_snapshot  # noqa: PLC0415

        results: List[Dict[str, Any]] = []
        host_env = dict(os.environ)
        # The turn's snapshot finishes before the hooks' time starts, so no
        # hook's time is spent waiting for it. A stop during the wait stops
        # every hook of this call, as a stop during a hook does.
        try:
            tree_snapshot.wait_for_snapshot()
            stopped = False
        except tree_snapshot.SnapshotWaitStopped:
            stopped = True
        deadline = None if budget is None else time.monotonic() + max(0.0, budget)

        for hook in self._load_hooks(phase):
            if phase == NOTIFY and "refused" not in hook and hook.get("on") != on:
                continue
            policy = bool(hook.get("can_block")) and phase in BLOCKING_PHASES
            result: Dict[str, Any] = {"phase": phase, "name": hook["name"]}
            if "refused" in hook:
                result.update(
                    returncode=-2, stdout="", stderr=f"not run: {hook['refused']}"
                )
                if hook.get("policy_file"):
                    # A policy file that cannot be read still guards: it denies.
                    result.update(
                        can_block=True,
                        decision="deny",
                        reason=f"its file was refused ({hook['refused']})",
                    )
                results.append(result)
                continue
            declared = hook.get("permissions")
            if declared is None:
                # V7-18: a hook that declares no permissions is not run, an
                # observer as well as a policy hook: a hook must first say
                # what it needs. A refused policy hook denies.
                result.update(
                    returncode=-2,
                    stdout="",
                    stderr=(
                        "not run: it declares no permissions; a hook must "
                        "declare what it needs before it runs"
                    ),
                )
                if policy:
                    result.update(
                        can_block=True,
                        decision="deny",
                        reason="it declares no permissions",
                    )
                results.append(result)
                continue
            # V7-18: the hook receives the minimal base, its context and
            # exactly the names it declared, and nothing else (S-003). The
            # repository's sandbox_env.allowlist is not read: a repository
            # cannot widen what its own hooks receive.
            hook_env = cut_env_to_declaration(host_env, declared, context)
            stdin_bytes: bytes | None = None
            if event is not None:
                given = dict(event)
                if body is not None and declared.model_body:
                    given["body"] = body
                result["body_given"] = "body" in given
                stdin_bytes = json.dumps(given).encode("utf-8")
            stdout = ""
            over = ""
            interrupted = False
            observer = not policy and phase in OBSERVER_PHASES
            limit = self.observer_timeout if observer else HOOK_TIMEOUT_SECONDS
            if deadline is not None:
                # One time budget for every hook of this call: what is left.
                left = deadline - time.monotonic()
                if left <= 0.05:
                    result.update(
                        returncode=-2,
                        stdout="",
                        stderr="not run: skipped, the time for these hooks was used up",
                        failure="skipped: the time for these hooks was used up",
                    )
                    results.append(result)
                    continue
                limit = min(limit, left)
            try:
                if stopped:
                    raise HookInterrupted("the turn was stopped")
                returncode, stdout, stderr, over = _run_bounded(
                    hook["command"],
                    hook_env,
                    stdin_bytes=stdin_bytes,
                    timeout=limit,
                    deadline=deadline,
                )
            except subprocess.TimeoutExpired:
                returncode, stderr = -1, f"timed out after {limit:g}s"
            except HookInterrupted:
                interrupted = True
                returncode, stderr = -4, "stopped: the turn was interrupted"
            except FileNotFoundError as exc:
                returncode, stderr = 127, str(exc)
            except (OSError, ValueError) as exc:
                # A command that cannot be started (a folder, no permission, a null
                # byte): recorded, never a crash of the run (P2).
                returncode, stderr = 126, f"the hook could not be started: {exc}"
            result.update(
                returncode=returncode, stdout=_kept(stdout), stderr=_kept(stderr)
            )
            if over:
                result["stdout"] += (
                    "\n[the hook printed more than the output cap and was stopped]"
                )
            failure = _failure_of(stdout, returncode)
            if over:
                failure = "the hook printed more than the output cap and was stopped"
            elif interrupted:
                failure = "the hook was stopped because the turn was interrupted"
            elif returncode == -1:
                failure = f"the hook timed out after {limit:g}s"
            if policy:
                decision, reason = _decision_from(stdout, returncode)
                if failure:
                    decision, reason = "deny", failure
                result.update(
                    can_block=True, decision=decision, reason=_kept(reason)[:500]
                )
                if failure:
                    result["failure"] = failure
                if interrupted:
                    result["interrupted"] = True
            elif observer and (over or interrupted or returncode != 0):
                # Recorded, never acted on: an observer cannot deny.
                result["failure"] = (
                    failure
                    if over or interrupted or returncode == -1
                    else f"the hook exited {returncode}"
                )
            results.append(result)

        return results


_plan = Plan(
    assumption="hook_system must let users register pre/post-step hooks and run them with context env vars",
    confidence=0.95,
    steps=[
        Step(
            action="create HookManager class with register and run_hooks methods",
            provider_hint="internal",
            expected_artifact="src/ract/hook_system.py",
        )
    ],
)
# RACT v0.7.0 - Evidence and Replay
