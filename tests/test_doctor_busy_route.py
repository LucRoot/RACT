"""A chat probe that gets no answer in time is unknown, not failed.

A busy cloud route can take longer than doctor's short wait right after
setup, which waited longer and passed. The check cannot say the route is
broken, so its row passes and the exit code stays 0. A real HTTP error
still fails the row.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ract import cli
from ract.doctor import RactDoctor
from ract.providers import capability_probe
from tests.fixtures.fake_model_server import FakeModelServer, Scenario

WORDS = "did not answer within 15 s; the route may be busy, run doctor again"


def _config(tmp_path: Path, url: str) -> Path:
    path = tmp_path / "ract.yaml"
    path.write_text(
        "project:\n  name: demo\n"
        "manager_provider: main\n"
        "providers:\n"
        "  main:\n"
        "    adapter: openai_compatible\n"
        f"    url: {url}\n"
        "    model: fake-coder\n"
        "    api_key: k\n"
        "    max_retries: 0\n"
        "prompts_dir: prompts\n",
        encoding="utf-8",
    )
    return path


def _scenario(first: dict[str, Any]) -> Scenario:
    return Scenario.from_dict(
        {
            "turns": [
                {"reply": first, "repeat": True},
            ]
        }
    )


def test_a_chat_that_never_answers_is_unknown_and_exits_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(capability_probe, "PROBE_TIMEOUT_S", 0.5)
    first = {"kind": "fault", "fault": "never_respond", "hold_seconds": 600}
    with FakeModelServer(_scenario(first)) as server:
        config = _config(tmp_path, server.base_url)
        doctor = RactDoctor(config)
        results = doctor.diagnose(check_providers=True)
        code = cli._doctor_command(["--config", str(config), "--check-providers"])
    row = next(r for r in results if r.name == "provider_capabilities:main")
    assert row.passed
    assert row.message.startswith("chat unknown: ")
    chat = next(f for f in doctor.probes[0].findings if f.label == "chat")
    assert chat.status == "unknown"
    assert chat.detail == WORDS.replace("15 s", "0.5 s")
    out = capsys.readouterr().out
    assert "FAIL" not in out
    assert code == 0


def test_the_words_name_the_wait_and_the_next_step() -> None:
    assert capability_probe.PROBE_TIMEOUT_S == 15.0
    assert capability_probe.busy_route_detail(15.0) == WORDS


def test_an_http_500_still_fails_the_row_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = {"kind": "fault", "fault": "http_500"}
    with FakeModelServer(_scenario(first)) as server:
        config = _config(tmp_path, server.base_url)
        doctor = RactDoctor(config)
        results = doctor.diagnose(check_providers=True)
        code = cli._doctor_command(["--config", str(config), "--check-providers"])
    row = next(r for r in results if r.name == "provider_capabilities:main")
    assert not row.passed
    chat = next(f for f in doctor.probes[0].findings if f.label == "chat")
    assert chat.status == "failed"
    assert code == 1
    assert "FAIL" in capsys.readouterr().out
