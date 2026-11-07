"""A temporary state folder for the test drivers that run outside pytest (V7-11).

Under pytest, ``tests/conftest.py`` points the user state and config folders at
temporary ones for the whole session. A driver started as a script
(``python -m tests.ux.run_baseline``, ``python tests/docs/doc_commands.py``)
gets no conftest, so a real run it starts would write its trace into the
operator's own state folder. Every driver builds its child environment through
:func:`isolated_state`, which points those folders at one temporary folder per
process.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

STATE_KEYS = (
    "LOCALAPPDATA",
    "XDG_STATE_HOME",
    "APPDATA",
    "XDG_CONFIG_HOME",
    "HOME",
    "USERPROFILE",
)
_FOLDER: Path | None = None


def driver_folder() -> Path:
    """This process's temporary folder for the drivers' state, made on first use."""
    global _FOLDER
    if _FOLDER is None:
        _FOLDER = Path(tempfile.mkdtemp(prefix="ract-driver-state-"))
    return _FOLDER


def isolated_state(env: dict[str, str]) -> dict[str, str]:
    """*env* with every user state and config folder moved into :func:`driver_folder`."""
    root = driver_folder()
    places = {
        "LOCALAPPDATA": root / "state",
        "XDG_STATE_HOME": root / "state",
        "APPDATA": root / "config",
        "XDG_CONFIG_HOME": root / "config",
        "HOME": root / "home",
        "USERPROFILE": root / "home",
    }
    for key in STATE_KEYS:
        places[key].mkdir(parents=True, exist_ok=True)
        env[key] = str(places[key])
    return env
