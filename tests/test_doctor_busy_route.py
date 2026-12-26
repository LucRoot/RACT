"""A chat probe that gets no answer in time is unknown, not failed.

A busy cloud route can take longer than doctor's short wait right after
setup, which waited longer and passed. The check waits the provider's
timeout from ract.yaml and cannot say the route is broken, so its row
passes and the exit code stays 0. A real HTTP error still fails the row.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from ract import cli
from ract.doctor import RactDoctor
from ract.providers import capability_probe
from tests.fixtures.fake_model_server import FakeModelServer, Scenario

WORDS = "did not answer within 15 s; the route may be busy, run doctor again"


def _config(tmp_path: Path, url: str, timeout: float = 15) -> Path:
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
        f"    timeout: {timeout:g}\n"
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
    first = {"kind": "fault", "fault": "never_respond", "hold_seconds": 600}
    with FakeModelServer(_scenario(first)) as server:
        config = _config(tmp_path, server.base_url, 0.5)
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


@pytest.mark.parametrize(
    ("raised", "passes", "status", "code"),
    [
        (httpx.ReadTimeout("slow"), True, "unknown", 0),
        (httpx.WriteTimeout("slow"), True, "unknown", 0),
        (httpx.ConnectTimeout("dropped"), False, "failed", 1),
        (httpx.PoolTimeout("none free"), False, "failed", 1),
    ],
)
def test_only_a_timeout_after_connecting_counts_as_busy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    raised: Exception,
    passes: bool,
    status: str,
    code: int,
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise raised

    monkeypatch.setattr(capability_probe, "_post", refuse)
    first = {"kind": "text", "content": "ok"}
    with FakeModelServer(_scenario(first)) as server:
        config = _config(tmp_path, server.base_url)
        doctor = RactDoctor(config)
        results = doctor.diagnose(check_providers=True)
        exit_code = cli._doctor_command(["--config", str(config), "--check-providers"])
    row = next(r for r in results if r.name == "provider_capabilities:main")
    chat = next(f for f in doctor.probes[0].findings if f.label == "chat")
    assert row.passed is passes
    assert chat.status == status
    if passes:
        assert chat.detail == WORDS
    else:
        assert chat.detail.startswith("could not connect within 15 s")
    assert exit_code == code
    capsys.readouterr()


def test_a_tool_probe_connect_timeout_says_could_not_connect() -> None:
    import httpx as _httpx

    scrub = capability_probe._Scrubber("")

    class Adapter:
        pass

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise _httpx.ConnectTimeout("dropped")

    original = capability_probe._post
    capability_probe._post = refuse  # type: ignore[assignment]
    try:
        finding = capability_probe._probe_tools(Adapter(), "main", "m", scrub)
    finally:
        capability_probe._post = original
    assert finding.status == "unknown"
    assert finding.detail.startswith("could not connect within 15 s")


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
