"""FT-03: what `ract setup` does when no model server answers, as the README says it.

The README sentence (README.md, the setup paragraph) claims that setup suggests a local
model that fits the machine. That is true only in the interactive path. Without a
terminal, setup writes a config for Ollama's default address and then fails its own check.
The two cases are pinned here so the README cannot drift from the code.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from ract.setup import wizard
from tests.setup.test_wizard import _git_init, _io


def test_without_a_terminal_nothing_answering_writes_ollama_and_exits_6(
    tmp_path: Path,
) -> None:
    # src/ract/setup/wizard.py _choose_provider: "none found; writing a config for ..."
    # and EXIT_PROVIDER = 6 when the health check fails.
    _git_init(tmp_path)
    io, said, asked = _io([], [], health_ok=False)

    code = wizard.run(tmp_path, interactive=False, io=io)

    text = "\n".join(said)
    assert "none found; writing a config for Ollama's default address" in text
    assert asked == []  # no question is asked without a terminal
    assert code == wizard.EXIT_PROVIDER == 6
    config = yaml.safe_load((tmp_path / "ract.yaml").read_text(encoding="utf-8"))
    assert config["providers"]["local"]["url"] == "http://127.0.0.1:11434/v1"


def test_with_a_terminal_setup_suggests_a_model_and_downloads_nothing(
    tmp_path: Path,
) -> None:
    # src/ract/setup/wizard.py _local_guidance: asks for the memory to use, then prints
    # "Suggested model: ..." and the install steps; "setup does not download anything".
    _git_init(tmp_path)
    io, said, asked = _io(["", "l", "", "skip"], [])

    code = wizard.run(tmp_path, interactive=True, io=io)

    text = "\n".join(said)
    assert code == 0
    assert "Suggested model: Qwen2.5-Coder 7B Instruct" in text
    assert "(setup does not download anything)" in text
    assert len(asked) == 4
    assert (tmp_path / "ract.yaml").exists()
