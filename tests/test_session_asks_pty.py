"""An MCP tool call is asked in a real session, and only the answer decides.

Runs the installed ``ract`` in a pseudo-terminal against the fake model
server, in a trusted repository with one MCP server. The session accepts
file edits, so no step question covers the call: the tool definitions
are asked about first, then the call itself. A "y" typed while the turn
was still planning is dropped and never answers the call's question.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

from ract import mcp_tool_pins, trust
from tests.fixtures.fake_model_server import FakeModelServer, Scenario
from tests.test_session_asks import _mcp, _workspace
from tests.ux import run_baseline as rb
from tests.ux.terminal_driver import spawn

pytestmark = [
    pytest.mark.uses_tty,
    pytest.mark.skipif(
        sys.platform != "win32" and not hasattr(os, "openpty"),
        reason="needs a pseudo-terminal",
    ),
]

SRC = Path(__file__).resolve().parents[1] / "src"
DEFINITIONS = r"default s\): "
TOOL_CALL = r"Run this MCP tool call\? \[y/N\]"


def _scenario() -> Scenario:
    plan = {
        "assumption": "the docs answer it",
        "confidence": 0.9,
        "steps": [
            {
                "action": "Search the docs",
                "provider_hint": "local",
                "expected_artifact": "",
                "tool_call": {"name": "probe/search", "arguments": {"q": "add"}},
            }
        ],
    }
    return Scenario.from_dict(
        {
            "turns": [
                {
                    "reply": {
                        "kind": "text",
                        "content": json.dumps(plan),
                        # Time to type ahead while the turn plans.
                        "first_byte_delay": 3,
                    }
                },
                {"reply": {"kind": "text", "content": "Done."}, "repeat": True},
            ]
        }
    )


def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Temporary user folders, the same in this process and in the session."""
    home = tmp_path / "home"
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        (home / name.lower()).mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(home / name.lower()))
    trust._DECIDED.clear()
    mcp_tool_pins._SESSION.clear()
    mcp_tool_pins._ANSWERS.clear()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    env.pop("NO_COLOR", None)
    env["TERM"] = "xterm"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(SRC), *filter(None, [os.environ.get("PYTHONPATH")])]
    )
    return env


@pytest.mark.parametrize("answer", ["y", "n", "ctrl-c"])
def test_an_mcp_tool_call_is_asked_in_a_real_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    env = _env(tmp_path, monkeypatch)
    with FakeModelServer(_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        marker = _mcp(ws, tmp_path)
        trust.trust(ws)
        session = spawn([str(rb.RACT)], cwd=str(ws), env=env, cols=80, rows=40)
        try:
            assert session.expect(r"ract> ", 30), session.recording.plain[-2000:]
            session.send_line("/mode auto-accept")
            assert session.expect(r"auto-accept", 15)
            session.send_line("search the docs")
            assert session.expect(DEFINITIONS, 60), session.recording.plain[-3000:]
            session.send_line("a")
            time.sleep(0.5)
            # Typed while the plan is still on its way: not an answer.
            session.send_line("y")
            assert session.expect(TOOL_CALL, 60), session.recording.plain[-3000:]
            time.sleep(1.5)
            assert not marker.exists(), "typed-ahead input answered the question"
            if answer == "ctrl-c":
                session.ctrl_c()
                assert session.expect(r"still needs your answer", 10)
                session.ctrl_c()
            else:
                session.send_line(answer)
            # The prompt's trailing space may not be drawn yet.
            assert session.expect(r"ract>", 60), session.recording.plain[-3000:]
        finally:
            if session.alive():
                session.send_line("/exit")
            session.close(timeout=15)
    plain = session.recording.plain
    assert "probe/search" in plain
    assert marker.exists() is (answer == "y")
    assert "nobody could be asked" not in plain
