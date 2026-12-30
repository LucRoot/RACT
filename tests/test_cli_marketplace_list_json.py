"""Tests for the ract skills marketplace list --json CLI output."""

from __future__ import annotations


import json
import subprocess
import sys


def test_cli_marketplace_list_json_reads_catalog(tmp_path):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps(
            {
                "skills": [
                    {
                        "name": "demo-skill",
                        "description": "A demonstration skill.",
                        "author": "test",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "skills",
            "marketplace",
            "list",
            "--json",
            "--catalog",
            str(catalog),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert isinstance(data, list)
    assert any(item.get("name") == "demo-skill" for item in data)


# RACT v0.7.2 - Evidence and Replay
