"""V7-11: the drivers that run outside pytest give their runs a temporary state folder.

Run as scripts they have no conftest, so their child environment itself must
point the user state and config folders away from the operator's own.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests import driver_state
from tests.driver_state import STATE_KEYS


def _inside(env: dict[str, str]) -> None:
    root = driver_state.driver_folder().resolve()
    for key in STATE_KEYS:
        assert Path(env[key]).resolve().is_relative_to(root), (key, env[key])


def test_the_baseline_driver_isolates_the_state_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.ux.run_baseline import _env

    monkeypatch.setenv("LOCALAPPDATA", "C:/operator/real/state")
    _inside(_env())


def test_the_doc_commands_driver_isolates_the_state_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib.util
    import sys

    path = Path(__file__).parent / "docs" / "doc_commands.py"
    spec = importlib.util.spec_from_file_location("doc_commands_driver", path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["doc_commands_driver"] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    monkeypatch.setenv("LOCALAPPDATA", "C:/operator/real/state")
    _inside(module._child_env())
