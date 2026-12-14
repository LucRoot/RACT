"""Run RACT in a fresh process as if a person sat at a terminal.

A verb that records consent refuses when no person is at a terminal, and a
test's subprocess has its input closed. A test about what the verb does for a
person (what it prints, what it records) needs the refusal out of the way, and
only in that one process: this starts the command line in a new interpreter
that has first answered the terminal test with yes. Nothing in the product
reads an environment variable or a flag for this, so there is no switch a
model could set; the refusal itself is tested in tests/security.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_BOOT = (
    "import sys; import ract.terminal_gate as g; "
    "g.person_at_terminal = lambda: True; "
    "from ract.cli import main; sys.exit(main(sys.argv[1:]))"
)


def run_as_person(
    ws: Path, env: dict[str, str], *args: str, timeout: int = 240
) -> subprocess.CompletedProcess[str]:
    """``ract <args>`` in *ws* with the terminal test answered yes, output captured."""
    return subprocess.run(
        [sys.executable, "-c", _BOOT, *args],
        cwd=ws,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )
