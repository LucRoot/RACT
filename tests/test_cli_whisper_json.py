"""Tests for the ract whisper --json CLI output."""

from __future__ import annotations


import json
import subprocess
import sys


def test_cli_whisper_json_outputs_brief(tmp_path):
    script = tmp_path / "echo_brief.py"
    script.write_text(
        "import sys\n_ = sys.stdin.read()\nprint('Legacy Whisperer brief content.')\n",
        encoding="utf-8",
    )
    config = tmp_path / "ract.yaml"
    config.write_text(
        "project:\n"
        "  name: test\n"
        "manager_provider: echo\n"
        "providers:\n"
        "  echo:\n"
        "    adapter: internal\n"
        # B-136 (Linux): the interpreter running the tests, as a JSON (YAML
        # flow) list; a bare "python" is not there on many Linux systems.
        f"    command: {json.dumps([sys.executable, str(script)])}\n",
        encoding="utf-8",
    )
    src = tmp_path / "module.py"
    src.write_text("def foo():\n    pass\n", encoding="utf-8")
    # The provider is a command from this repository, so it runs only once the
    # repository is trusted (the test's own state folder holds the record).
    from ract import trust

    trust.trust(tmp_path, config_path=config)

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "whisper",
            "--intent",
            "refactor module",
            "--json",
            "--config",
            str(config),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert "brief" in data
    assert data["intent"] == "refactor module"


# RACT v0.7.2 - Evidence and Replay
