"""Tier-3 commands under an enforcing sandbox where one exists (B-114 slice e, B-025, ADR-0048 D7).

LR:: The Linux backend renders a bubblewrap command; until now nothing ran
it. A tier-3 command now runs inside it when, and only when, this machine
has proved it confines: ``enforcing_backend`` resolves the backend for the
platform and runs a self-test inside it once per process (a write into a
read-only system folder must fail, a host file outside the workspace must
not be visible, only the loopback interface may exist, and the probe must
reach its end). If the backend is missing, or the self-test does not prove
both, nothing claims enforcement: the command runs as before, the grant must
say ``sandbox: best_effort`` and the interface says so. Windows has no
backend here (B-028 is its own card); macOS's Seatbelt profile is rendered
but not yet run, so macOS stays best effort too.

Inside the sandbox the step worktree is ``/workspace`` (read-write), the
system folders and the executable's own prefix are read-only, ``/tmp`` is
empty, the network is unshared unless the rule says ``network: true``, and
the environment is the command's (the same allowlist ``run_command``
builds) with HOME pointed at ``/tmp``.

With ``sandbox.strict`` on in the user configuration (V7-R08,
``strict_refusal``) there is no unconfined fallback: a command that cannot
run inside the enforcing backend is refused and nothing runs, and where no
enforcing backend exists every tier-3 command is refused.
"""

from __future__ import annotations

import os
import platform
from pathlib import Path
from typing import Any

# Read-only inside the sandbox, so the usual tools and their libraries work.
# G-237 L3: from /etc only what the loader, TLS and user lookups need; the
# whole of /etc would show /etc/shadow to a command run as root (WSL).
SYSTEM_READ = (
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/alternatives",
    "/etc/ssl/certs",
    "/etc/passwd",
    "/etc/group",
    "/etc/localtime",
    "/etc/nsswitch.conf",
)
# Name resolution, bound only for a rule with the network on.
NETWORK_READ = ("/etc/resolv.conf", "/etc/hosts")
# The self-test (one shell line, POSIX sh): a write into a read-only system
# folder must fail, a host file outside the workspace must not be visible,
# and only the loopback interface may exist in an unshared network namespace.
SELF_TEST = (
    "touch /usr/ract-probe 2>/dev/null && echo WROTE; "
    '[ -e "$1" ] && echo SEEN; '
    '[ "$(grep -c : /proc/net/dev)" -le 1 ] || echo NET; '
    # In its own pid namespace the probe sees a handful of processes at most.
    '[ "$(ls /proc | grep -c "^[0-9]")" -le 8 ] || echo PROC; '
    # G-237 L3: the host's password hashes are not bound in.
    "[ -e /etc/shadow ] && echo SHADOW; "
    "echo DONE"
)
_checked: dict[str, Any] = {}


def _prefix_binds(executable: str) -> list[str]:
    """What of *executable*'s install prefix is bound read-only.

    The path as given, not its link target: a venv's python links into /usr,
    while its packages sit under the venv. Only the prefix's bin and lib
    folders and a venv's ``pyvenv.cfg`` are bound, never the whole prefix
    (``~/.local`` would expose ``~/.local/share``).
    """
    path = Path(os.path.abspath(executable))
    if path.parent.name != "bin" or str(path.parent.parent) in ("/", "/usr"):
        return []
    prefix = path.parent.parent
    return [
        str(prefix / name)
        for name in ("bin", "lib", "lib64", "pyvenv.cfg")
        if (prefix / name).exists()
    ]


def manifest_for(run_id: str, *, network: bool, executable: str | None) -> Any:
    """The capability manifest a tier-3 command runs under."""
    from ract.security.manifest import CapabilityManifest

    read = list(SYSTEM_READ) + (list(NETWORK_READ) if network else [])
    for path in _prefix_binds(executable) if executable else []:
        if path not in read:
            read.append(path)
    return CapabilityManifest.model_validate(
        {
            "run_id": run_id,
            "filesystem": {"read": read, "write": []},
            # The manifest is an allowlist by design (deny_default must be
            # True); a rule with network on is shared at render time instead.
            "network": {"deny_default": True, "allow_hosts": []},
        }
    )


def _self_test(backend: Any) -> str | None:
    """None when *backend* confines; else what the probe showed."""
    import subprocess
    import tempfile

    with (
        tempfile.TemporaryDirectory(prefix="ract-sandbox-probe-") as work,
        tempfile.TemporaryDirectory(prefix="ract-sandbox-outside-") as outside,
    ):
        marker = Path(outside) / "marker"
        marker.write_text("outside", encoding="utf-8")
        rendered = backend.render(
            manifest_for("self-test", network=False, executable=None),
            Path(work),
            ("/bin/sh", "-c", SELF_TEST, "probe", str(marker)),
        )
        try:
            done = subprocess.run(
                list(rendered.argv),
                stdin=subprocess.DEVNULL,
                env=rendered.env,
                capture_output=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"the self-test did not run: {exc}"
    out = done.stdout.decode("utf-8", errors="replace")
    if "DONE" not in out:
        return f"the self-test did not finish (exit {done.returncode})"
    if "WROTE" in out:
        return "a write into a read-only system folder was not refused"
    if "SEEN" in out:
        return "a file outside the workspace was visible inside"
    if "NET" in out:
        return "the network namespace has more than the loopback interface"
    if "PROC" in out:
        return "the host's processes were visible inside"
    if "SHADOW" in out:
        return "/etc/shadow was visible inside"
    return None


def enforcing_backend(*, system: str | None = None) -> tuple[Any | None, str]:
    """``(backend, "")`` when commands run confined here; ``(None, why not)`` otherwise."""
    name = system or platform.system()
    if name in _checked:
        return _checked[name]
    from ract.security.sandbox import SandboxNotAvailable, resolve_backend

    result: tuple[Any | None, str]
    if name != "Linux":
        result = (
            None,
            "no backend runs commands confined on this platform yet "
            "(Windows: no backend yet; macOS: its profile is rendered, not run)",
        )
    else:
        try:
            backend = resolve_backend(platform_override=name)
        except SandboxNotAvailable as exc:
            result = (None, str(exc))
        else:
            why = _self_test(backend)
            result = (None, why) if why else (backend, "")
    _checked[name] = result
    return result


def share_network(argv: list[str], network: bool) -> list[str]:
    """The rendered argv with the network shared when the rule allows it."""
    if not network:
        return argv
    return ["--share-net" if a == "--unshare-net" else a for a in argv]


class SandboxedRunner:
    """Runs the command inside the enforcing backend, through the real runner."""

    name = "process"
    streams = True

    def __init__(self, backend: Any, *, network: bool, run_id: str) -> None:
        self.backend = backend
        self.network = network
        self.run_id = run_id
        self.sandbox = getattr(backend, "name", "sandbox")
        # The step worktree, set by run_command: mounted at /workspace, so a
        # rule's sub-folder cwd stays inside it.
        self.worktree: Path | None = None

    def run(
        self,
        argv: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout_s: float,
        keep_bytes: int | None = None,
    ):
        from ract.tools.command import DEFAULT_OUTPUT_BYTES, ProcessRunner

        from ract.security.sandbox_env import build_sandbox_env

        # The command's environment once more through the sandbox allowlist,
        # as every backend does (wiring module_04): run_command built it from
        # the same allowlist, so this only ever drops.
        scrubbed = build_sandbox_env(
            process_env=dict(env),
            manifest_passthrough=tuple(env),
            allowlist_file=None,
        ).env
        inside = {**scrubbed, "HOME": "/tmp", "TMPDIR": "/tmp"}
        for name in list(inside):
            if name.upper().startswith("XDG_"):
                inside[name] = "/tmp"
        setenv: list[str] = []
        for name, value in sorted(inside.items()):
            setenv += ["--setenv", name, value]
        worktree = Path(self.worktree or cwd)
        inner_cwd = "/workspace"
        try:
            rel = Path(cwd).resolve().relative_to(worktree.resolve())
            if rel.parts:
                inner_cwd = "/workspace/" + rel.as_posix()
        except ValueError:
            inner_cwd = "/workspace"  # a cwd outside the worktree starts at its top
        program = argv[0]
        try:
            # An executable inside the project is reached through the mount.
            inside_rel = Path(program).resolve().relative_to(worktree.resolve())
            program = "/workspace/" + inside_rel.as_posix()
        except (ValueError, OSError):
            program = argv[0]  # a system executable keeps its own path
        rendered = self.backend.render(
            manifest_for(self.run_id, network=self.network, executable=argv[0]),
            worktree,
            (*setenv, "--chdir", inner_cwd, program, *argv[1:]),
        )
        return ProcessRunner().run(
            share_network(list(rendered.argv), self.network),
            cwd=Path(cwd),
            env=rendered.env,
            timeout_s=timeout_s,
            keep_bytes=keep_bytes or DEFAULT_OUTPUT_BYTES,
        )


def runner_for(rule: Any, *, run_id: str = "") -> SandboxedRunner | None:
    """A sandboxed runner when this machine confines commands, else None."""
    backend, _why = enforcing_backend()
    if backend is None:
        return None
    return SandboxedRunner(
        backend,
        network=bool(getattr(rule, "network", False)),
        run_id=run_id or os.environ.get("RACT_RUN_ID", "") or "run",
    )


STRICT_HINT = (
    "run RACT inside WSL2 or a Linux machine where the bubblewrap self-test "
    "passes (ract doctor --sandbox), or set sandbox.strict: false in your "
    "user configuration"
)


def strict_refusal(
    runner: Any = None,
    *,
    user: Any = None,
    system: str | None = None,
    unconfined: str = "",
) -> tuple[str, str]:
    """``("", "")`` when a command may run under the strict setting; else (why, hint).

    V7-R08: with ``sandbox.strict`` on in the user configuration a tier-3
    command runs only inside an enforcing backend whose self-test passed.
    *runner* is the runner the caller was given; None means the default
    one (``tools.command.default_runner``). Only the sandboxed runner and
    the scripted runner (it runs nothing) are taken; any other runner is
    refused, whatever it says about itself. *unconfined* names a route
    that has no sandboxed path at all (the loop's test run, mutation and
    coverage runs, ship command gates): under strict it never runs. A user
    file that cannot be used is refused here as it is at the tier-3 entry:
    the setting is never read as off.
    """
    if user is None:
        from ract.policy.layers import load_user_rules

        user = load_user_rules()
    if user.refusal and unconfined:
        cause = user.refusal.removesuffix("; tier 3 is refused until it is fixed")
        return (
            f"{cause}; strict is taken as on, so {unconfined} did not run",
            "fix your user configuration",
        )
    if user.refusal:
        return user.refusal, "fix your user configuration to run tier 3"
    if not user.sandbox_strict:
        return "", ""
    if unconfined:
        return (
            "sandbox.strict is on in your user configuration and "
            f"{unconfined} runs outside any sandbox; nothing ran",
            "set sandbox.strict: false in your user configuration to run it unconfined",
        )
    if runner is not None:
        from ract.tools.command import ScriptedRunner

        if isinstance(runner, (SandboxedRunner, ScriptedRunner)):
            return "", ""
        why = "the runner given here does not run commands inside a sandbox"
    else:
        if os.environ.get("RACT_FAKE_RUNNER"):
            return "", ""
        backend, why = enforcing_backend(system=system)
        if backend is not None:
            return "", ""
    return (
        "sandbox.strict is on in your user configuration and the sandbox "
        f"cannot start here ({why}); nothing ran, and nothing runs outside it",
        STRICT_HINT,
    )


class StrictRefused(RuntimeError):
    """A route with no sandboxed path was asked to start a process under strict."""


def refuse_unconfined(route: str) -> None:
    """Raise :class:`StrictRefused` when strict stops *route* (V7-R08).

    For the routes that converge on one process starter (the bounded ship
    runner): the starter calls this first, so no caller can reach the
    process without the check.
    """
    why, _hint = strict_refusal(unconfined=route)
    if why:
        raise StrictRefused(why)


def _reset_for_tests() -> None:
    _checked.clear()


__all__ = [
    "STRICT_HINT",
    "SYSTEM_READ",
    "SandboxedRunner",
    "StrictRefused",
    "enforcing_backend",
    "refuse_unconfined",
    "manifest_for",
    "runner_for",
    "strict_refusal",
]
