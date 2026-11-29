"""Shared pytest fixtures for the RACT test suite.

v0.5.2 CI-fix follow-up (was v0.6 C-8 in the backlog): the ambient
run_id lives in a :class:`contextvars.ContextVar` (``_CURRENT_RUN_ID``
in :mod:`ract.runtime`) and in the ``RACT_RUN_ID`` env var that
:meth:`SubstrateLoop.spawn_step_subprocess` injects into child
processes. Tests that bind or leak either surface poison the next
test's spawn: ``_inject_ract_run_id_env`` sees the leaked ambient and
re-injects ``RACT_RUN_ID`` into the child env, changing the env shape
the leaked-into test asserts on (three subprocess-spawn tests +
one Windows-stub integration test).

The fixture is autouse so every test starts + ends with a clean
ambient. It resets the ContextVar and strips ``RACT_*`` keys from
``os.environ`` at both bracket edges.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile

import pytest


def pytest_configure(config: pytest.Config) -> None:
    """Give the whole run its own user state directory.

    The state directory holds the repository trust store and the egress
    ledger (B-044). A test run must neither read the operator's trust
    decisions nor write its requests into the operator's ledger, and CLI
    subprocesses inherit the environment, so it is set once for the run.
    """
    state = tempfile.mkdtemp(prefix="ract-test-state-")
    os.environ["LOCALAPPDATA"] = state
    os.environ["XDG_STATE_HOME"] = state
    # B-111: the user config directory holds the operator key and its pin
    # (ADR-0048 D2). No test may reach the operator's real key.
    user_config = tempfile.mkdtemp(prefix="ract-test-config-")
    os.environ["APPDATA"] = user_config
    os.environ["XDG_CONFIG_HOME"] = user_config
    # B-134: no test waits on the stdin it inherited from the run. A child
    # process that is given no stdin of its own reads the null device and
    # gets end of input at once (the Linux run stalled 40 minutes on one).
    # Kept when the run is debugged with --pdb, which reads the terminal.
    config.addinivalue_line(
        "markers", "uses_tty: the test reads a real terminal on stdin (B-134)"
    )
    # B-138: tests that read this repository's own git state (tests/repository_state.py).
    config.addinivalue_line(
        "markers", "needs_repository: skipped where git cannot open this checkout"
    )
    config.addinivalue_line(
        "markers",
        "needs_history: skipped in a shallow clone or a copied tree (tags, old commits)",
    )
    config.addinivalue_line(
        "markers",
        "slow: runs real runs end to end for a minute or more; -m 'not slow' leaves it out",
    )
    if not config.getoption("usepdb", False):
        null = os.open(os.devnull, os.O_RDONLY)
        os.dup2(null, 0)
        os.close(null)


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """B-138: skip a needs_* test, with the reason, where its checkout lacks it."""
    marked = [
        item
        for item in items
        if item.get_closest_marker("needs_repository")
        or item.get_closest_marker("needs_history")
    ]
    if not marked:
        return
    from tests.repository_state import skip_reason, this_repository  # noqa: PLC0415

    state = this_repository()
    for item in marked:
        for name in ("needs_repository", "needs_history"):
            reason = item.get_closest_marker(name) and skip_reason(name, state)
            if reason:
                item.add_marker(pytest.mark.skip(reason=reason))
                break


class _NoStdin(io.TextIOBase):
    """``sys.stdin`` for a test: reading it fails and says what to do (B-134)."""

    _WHY = (
        "this test read the run's stdin; give the code its own stdin (a pipe, "
        "io.StringIO or a monkeypatched read_line), or mark it uses_tty"
    )

    def readable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return False

    @property
    def buffer(self) -> "_NoStdin":
        return self

    @property
    def encoding(self) -> str:
        return "utf-8"

    def read(self, size: int | None = -1) -> str:
        raise RuntimeError(self._WHY)

    def readline(self, size: int | None = -1) -> str:
        raise RuntimeError(self._WHY)


@pytest.fixture(autouse=True)
def _no_inherited_stdin(request: pytest.FixtureRequest, monkeypatch) -> object:
    """Every test but a ``uses_tty`` one reads a stdin that fails loudly (B-134)."""
    if request.node.get_closest_marker("uses_tty") is None:
        monkeypatch.setattr(sys, "stdin", _NoStdin())
    yield


@pytest.fixture
def operator_signer(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
):
    """A throwaway operator key, pinned in a temporary user config (B-111, R2).

    Returns ``(key_id, private_key)``, what ``update_status(..., signer=)``
    takes. Never the operator's real key: the config folder is the test's.
    """
    from ract.policy.operator_key import generate, unlock

    folder = tmp_path_factory.mktemp("operator-config")
    monkeypatch.setenv("APPDATA", str(folder))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(folder))
    passphrase = "throwaway passphrase for a test"
    key = generate(passphrase)
    return key.key_id, unlock(passphrase)


@pytest.fixture(autouse=True)
def _forget_known_values() -> object:
    """V7-05: a key one test's provider registered is not masked in the next test."""
    yield
    from ract import redaction

    redaction.clear_known()


@pytest.fixture(autouse=True)
def _forget_advisory_reviewer_binding() -> object:
    """A turn run in the test's own thread leaves its per-turn holder in that
    thread's context; the next test starts with no reviewer binding."""
    from ract import advisory_reviewer

    bound = advisory_reviewer._bound.set(None)
    turn = advisory_reviewer._turn.set(None)
    yield
    advisory_reviewer._turn.reset(turn)
    advisory_reviewer._bound.reset(bound)


@pytest.fixture(autouse=True)
def _forget_ledger_run() -> object:
    """V7-08: a turn run in the test's own thread does not attribute the next test's requests."""
    yield
    from ract import egress_ledger

    egress_ledger.set_run("")


@pytest.fixture(autouse=True)
def _new_session_per_test(monkeypatch) -> object:
    """Each test is a new session: the external-content flag starts clear.

    The product has no call that clears it; a test gets a fresh one the way
    a new process does.
    """
    from ract import external_content, turn_context  # noqa: PLC0415

    monkeypatch.setattr(external_content, "_latch", external_content._Latch())
    # The per-turn record of external text (B-149) starts empty too: a test
    # that fetched and did not rebind the turn must not tag the next test's
    # proposals.
    turn_context.approved_after_external()
    yield


@pytest.fixture(autouse=True)
def _reset_ambient_run_id_and_env() -> object:
    """Clear the ambient ``RACT_RUN_ID`` ContextVar and env keys.

    Runs before AND after every test. Uses direct set/reset on the
    ContextVar rather than the public :func:`bind_run_id` (which
    refuses ``None``) so the reset path is total, not scoped.
    """
    from ract.runtime import _CURRENT_RUN_ID  # noqa: PLC0415

    # Snapshot + scrub before the test.
    _pre_ract_env = {
        k: v for k, v in os.environ.items() if k.upper().startswith("RACT_")
    }
    for k in list(_pre_ract_env):
        del os.environ[k]
    token = _CURRENT_RUN_ID.set(None)

    try:
        yield
    finally:
        # Reset the ContextVar unconditionally, even if the test bound
        # its own value on top (that inner token is on a stack we do
        # not own; the outer reset returns the var to its
        # pre-fixture state).
        try:
            _CURRENT_RUN_ID.reset(token)
        except (ValueError, LookupError):
            _CURRENT_RUN_ID.set(None)
        # Strip RACT_* keys the test may have injected.
        for k in [k for k in os.environ if k.upper().startswith("RACT_")]:
            del os.environ[k]
        # Restore any pre-existing RACT_* env the operator or shell had set.
        for k, v in _pre_ract_env.items():
            os.environ[k] = v


@pytest.fixture
def fake_model_server() -> object:
    """Factory for the scripted fake model server (``tests/fixtures``).

    ``server = fake_model_server("j3_ask_code")`` starts a server on an
    ephemeral 127.0.0.1 port and returns it; ``server.base_url`` ends in
    ``/v1`` and ``server.requests`` holds what the client sent. Every server
    the test starts is stopped at teardown.
    """
    from tests.fixtures.fake_model_server import FakeModelServer  # noqa: PLC0415

    started: list[FakeModelServer] = []

    def _start(scenario: object) -> FakeModelServer:
        server = FakeModelServer(scenario).start()  # type: ignore[arg-type]
        started.append(server)
        return server

    try:
        yield _start
    finally:
        for server in started:
            server.stop()


# RACT 0.5.2 (CI-fix)
