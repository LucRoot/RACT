from __future__ import annotations


import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

from ract.manager import Plan, Step


def _hook_environment(context: Dict[str, str]) -> Dict[str, str]:
    """Environment for a hook command: allowlisted names plus RACT context.

    LR:: Hooks ran with ``os.environ.copy()``, so a hook, which a cloned
    repository can ship in ``.ract/hooks``, saw every API key and token in
    the operator's environment (S-003). The environment now comes from the
    sandbox default allowlist, minus credential-shaped and library-injection
    names, minus RACT's own variables. The repository's
    ``.ract/sandbox_env.allowlist`` is deliberately not read: a repository
    must not be able to widen what its own hooks receive. Which hooks run at
    all is decided in ADR-0048 D12.
    """
    from ract.security.sandbox_env import (  # noqa: PLC0415
        build_sandbox_env,
        strip_ract_internal_keys,
    )

    scrubbed = build_sandbox_env(process_env=dict(os.environ), allowlist_file=None)
    env, _stripped = strip_ract_internal_keys(dict(scrubbed.env))
    env.update({f"RACT_{k.upper()}": str(v) for k, v in context.items()})
    return env


# V7-17 (spec WP2.2): a hook file comes from the repository, so it is read as hostile
# input: a plain file name, no link, a size cap checked before parsing, one JSON object
# with a closed set of keys. A file that fails is recorded and never run.
MAX_HOOK_FILE_BYTES = 16 * 1024
# A hook's stdout and stderr are kept up to this many characters each. A policy hook
# whose stdout is longer is a denial.
MAX_HOOK_OUTPUT_CHARS = 16 * 1024
HOOK_TIMEOUT_SECONDS = 30
_REQUIRED_KEYS = frozenset({"phase", "name", "command"})
_OPTIONAL_KEYS = frozenset({"can_block", "permissions"})
_HOOK_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
DECISIONS = ("allow", "deny", "ask")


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
    if path.is_symlink():
        raise HookFileRefused("the hook file is a link")
    if not path.is_file():
        raise HookFileRefused("the hook file is not a file")
    if path.stat().st_size > MAX_HOOK_FILE_BYTES:
        raise HookFileRefused(
            f"the hook file is larger than {MAX_HOOK_FILE_BYTES} bytes"
        )
    with open(path, "rb") as fh:
        raw = fh.read(MAX_HOOK_FILE_BYTES + 1)
    if len(raw) > MAX_HOOK_FILE_BYTES:
        raise HookFileRefused(
            f"the hook file is larger than {MAX_HOOK_FILE_BYTES} bytes"
        )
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
    permissions = None
    if "permissions" in data:
        from ract.extension_manifest import parse_permissions  # noqa: PLC0415

        permissions, refusal = parse_permissions(data["permissions"], kind="hook")
        if permissions is None:
            raise HookFileRefused(f"the hook's permissions are not readable: {refusal}")
    return {
        "phase": phase,
        "name": name,
        "command": list(command),
        "can_block": can_block,
        "permissions": permissions,
    }


def _kept(text: str) -> str:
    """Hook output as the report keeps it: redacted (a hook can print a secret), then capped."""
    from ract.redaction import redact  # noqa: PLC0415

    text = redact(text)
    if len(text) > MAX_HOOK_OUTPUT_CHARS:
        text = text[:MAX_HOOK_OUTPUT_CHARS] + "\n[output cut]"
    return text


def _decision_from(stdout: str, returncode: int) -> tuple[str, str]:
    """A policy hook's decision and reason; anything but a clean answer is a denial."""
    if returncode != 0:
        return "deny", f"the policy hook exited {returncode}"
    if len(stdout) > MAX_HOOK_OUTPUT_CHARS:
        return "deny", "the policy hook printed more than the output cap"
    try:
        answer = json.loads(stdout)
    except (ValueError, RecursionError):
        return "deny", "the policy hook did not print one JSON object"
    if not isinstance(answer, dict) or answer.get("decision") not in DECISIONS:
        return "deny", "the policy hook printed no allow, deny or ask decision"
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


def ask_operator(question: str) -> bool | None:
    """A policy hook's ask, put to the operator at a real terminal (V7-17).

    Returns the answer, or None when no one can be asked (no terminal, or a run
    that reports to a caller: headless, a session's event stream). It never reads
    a mode, a plan approval or an earlier answer: an ask is a question of its own,
    and keys typed before it is shown are dropped.
    """
    import sys  # noqa: PLC0415

    from ract import turn_context  # noqa: PLC0415

    if turn_context.has_reporter() or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    from ract.console_interrupt import read_answer  # noqa: PLC0415

    _drop_typed_ahead()
    try:
        # The one question reader: a first Ctrl-C never answers for the operator.
        return read_answer(question).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _run_bounded(command: List[str], env: Dict[str, str]) -> tuple[int, str, str, bool]:
    """Run *command* keeping at most the output cap of each stream (P2: bounded memory).

    The hook gets no terminal: stdin is empty, and it runs in a session of its own
    (POSIX) or with no console (Windows), so it cannot type into a later prompt. A
    hook that prints past the cap is stopped and its result says so. When it ends,
    is stopped or times out, its whole process tree is stopped, so a child it left
    behind neither holds the output pipes nor outlives it. Undecodable bytes are
    replaced, never raised. A flood on stderr stops the hook as stdout would.
    """
    import threading  # noqa: PLC0415

    from ract.executor import process_group  # noqa: PLC0415

    limit = MAX_HOOK_OUTPUT_CHARS * 4 + 1  # bytes; enough for the cap in any encoding
    handle = process_group.spawn(
        command,
        env=env,
        stdin=subprocess.DEVNULL,
        extra_creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    proc = handle.popen
    kept: Dict[str, bytearray] = {"out": bytearray(), "err": bytearray()}
    over = threading.Event()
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
            room = limit - len(kept[key])
            if room > 0:
                kept[key] += chunk[:room]
            if len(chunk) > room:
                over.set()
                stop_tree()
                return

    readers = [
        threading.Thread(target=drain, args=(proc.stdout, "out"), daemon=True),
        threading.Thread(target=drain, args=(proc.stderr, "err"), daemon=True),
    ]
    for reader in readers:
        reader.start()
    try:
        returncode = proc.wait(timeout=HOOK_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        stop_tree()
        raise
    finally:
        for reader in readers:
            reader.join(timeout=1)
        stop_tree()
        for reader in readers:
            reader.join(timeout=5)
        if not any(reader.is_alive() for reader in readers):
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
    stdout = kept["out"].decode("utf-8", errors="replace")
    stderr = kept["err"].decode("utf-8", errors="replace")
    if over.is_set():
        return (returncode if returncode != 0 else -3), stdout, stderr, True
    return returncode, stdout, stderr, False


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

    def __post_init__(self) -> None:
        self.base_dir = Path(self.base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _hook_path(self, phase: str, name: str) -> Path:
        return self.base_dir / f"{phase}_{name}.json"

    def register(self, phase: str, name: str, command: List[str]) -> None:
        """Persist a hook definition for a given phase."""
        hook = {"phase": phase, "name": name, "command": command}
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
                    "policy_file": phase == "pre",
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
                        "policy_file": phase == "pre" and _may_block(path),
                    }
                )
        return hooks

    def run_hooks(self, phase: str, context: Dict[str, str]) -> List[Dict[str, Any]]:
        """Execute every hook for the given phase.

        Each result has the exit code and the kept output (capped and redacted). A
        refused hook file is a result with ``returncode`` -2 and the reason, and is
        not run. A policy hook (``can_block``, pre phase only) also has its
        ``decision`` and ``reason``; anything but a clean answer is ``deny``.
        """
        results: List[Dict[str, Any]] = []
        env = _hook_environment(context)

        for hook in self._load_hooks(phase):
            policy = bool(hook.get("can_block")) and phase == "pre"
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
            if declared is not None:
                # V7-18: a declared hook receives the standing base plus exactly
                # the names it declared, taken from the operator's environment.
                import os  # noqa: PLC0415

                from ract.extension_manifest import cut_env_to_declaration  # noqa: PLC0415

                hook_env = cut_env_to_declaration(
                    env, dict(os.environ), declared, context
                )
            else:
                hook_env = env
            if declared is None and policy:
                # V7-18: a policy hook that declares no permissions is refused,
                # and a refused policy hook denies: a hook that can deny or ask
                # must first say what it needs. An observer hook that declares
                # nothing keeps the standing behaviour.
                result.update(
                    returncode=-2,
                    stdout="",
                    stderr=(
                        "not run: it declares no permissions; a policy hook must "
                        "declare what it needs before it can deny or ask"
                    ),
                    can_block=True,
                    decision="deny",
                    reason="it declares no permissions",
                )
                results.append(result)
                continue
            stdout = ""
            over = False
            try:
                returncode, stdout, stderr, over = _run_bounded(
                    hook["command"], hook_env
                )
            except subprocess.TimeoutExpired:
                returncode, stderr = -1, f"timed out after {HOOK_TIMEOUT_SECONDS}s"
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
            if policy:
                decision, reason = _decision_from(stdout, returncode)
                result.update(
                    can_block=True, decision=decision, reason=_kept(reason)[:500]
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
# RACT v0.6.0 - Interactive Session
