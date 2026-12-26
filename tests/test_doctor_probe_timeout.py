"""The doctor probe waits the provider's timeout, not a fixed 15 s.

A probe that waited a fixed 15 s, whatever ``timeout`` said in ract.yaml,
gave a person with a slow local model no fix to try. Now each probe request
(chat, tool calling and the models listing) waits the provider's own
timeout, and the words name that wait and say to raise it. An unknown chat
still passes its row, as before: the server may only be slow.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ract import cli
from ract.doctor import CheckResult, RactDoctor
from ract.providers import capability_probe
from ract.providers.capability_probe import Finding
from tests.fixtures.fake_model_server import FakeModelServer, Scenario

NEVER = {"kind": "fault", "fault": "never_respond", "hold_seconds": 600}


def _config(tmp_path: Path, url: str, timeout: float) -> Path:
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


def _scenario(reply: dict[str, Any]) -> Scenario:
    return Scenario.from_dict({"turns": [{"reply": reply, "repeat": True}]})


def _row(results: list[CheckResult]) -> CheckResult:
    return next(r for r in results if r.name == "provider_capabilities:main")


def _finding(doctor: RactDoctor, label: str) -> Finding:
    return next(f for f in doctor.probes[0].findings if f.label == label)


def test_every_probe_request_waits_the_provider_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[tuple[str, float | None]] = []
    post = capability_probe._post
    listing = capability_probe.read_models_listing

    def spy_post(
        adapter: Any, name: str, payload: dict[str, Any], timeout: Any = None
    ) -> Any:
        waits.append(("tools" if payload.get("tools") else "chat", timeout))
        return post(adapter, name, payload, timeout)

    def spy_listing(adapter: Any, timeout: Any = None) -> Any:
        waits.append(("models", timeout))
        return listing(adapter, timeout)

    monkeypatch.setattr(capability_probe, "_post", spy_post)
    monkeypatch.setattr(capability_probe, "read_models_listing", spy_listing)
    with FakeModelServer(_scenario({"kind": "text", "content": "ok"})) as server:
        doctor = RactDoctor(_config(tmp_path, server.base_url, 42.0))
        doctor.diagnose(check_providers=True)
    assert [kind for kind, _ in waits] == ["chat", "tools", "models"]
    assert all(wait == 42.0 for _, wait in waits), waits


def test_a_chat_that_never_answers_names_the_provider_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The fixed wait is set far below the provider's: a probe that still used
    # it would name 0.1 s.
    monkeypatch.setattr(capability_probe, "PROBE_TIMEOUT_S", 0.1)
    with FakeModelServer(_scenario(NEVER)) as server:
        config = _config(tmp_path, server.base_url, 0.6)
        doctor = RactDoctor(config)
        results = doctor.diagnose(check_providers=True)
        code = cli._doctor_command(["--config", str(config), "--check-providers"])
    chat = _finding(doctor, "chat")
    assert chat.status == "unknown"
    assert chat.detail == capability_probe.busy_route_detail(0.6)
    assert chat.next_step == capability_probe.slow_chat_next_step(0.6)
    assert "0.6 s" in chat.next_step and "raise timeout" in chat.next_step
    assert "whatever" not in chat.next_step
    # The unknown row still passes and the run still exits 0, as before.
    row = _row(results)
    assert row.passed
    assert row.message == f"chat unknown: {chat.detail}"
    assert code == 0
    capsys.readouterr()


def test_a_tool_call_that_never_starts_names_the_provider_timeout() -> None:
    import httpx

    scrub = capability_probe._Scrubber("")

    class Adapter:
        timeout = 7.0

    seen: list[float | None] = []

    def slow(adapter: Any, name: str, payload: Any, timeout: Any = None) -> Any:
        seen.append(timeout)
        raise httpx.ReadTimeout("slow")

    original = capability_probe._post
    capability_probe._post = slow  # type: ignore[assignment]
    try:
        finding = capability_probe._probe_tools(Adapter(), "main", "m", scrub)
    finally:
        capability_probe._post = original
    assert seen == [7.0]
    assert finding.status == "unknown"
    assert finding.detail == capability_probe.busy_route_detail(7.0)
    assert "7 s" in finding.next_step and "raise timeout" in finding.next_step
    assert "whatever" not in finding.next_step


def test_setup_keeps_its_own_tool_wait() -> None:
    scrub = capability_probe._Scrubber("")

    class Adapter:
        timeout = 7.0

    seen: list[float | None] = []

    def record(adapter: Any, name: str, payload: Any, timeout: Any = None) -> Any:
        seen.append(timeout)
        raise ValueError("stop here")

    original = capability_probe._post
    capability_probe._post = record  # type: ignore[assignment]
    try:
        capability_probe.probe_tool_calling(
            "main",
            Adapter(),
            model="m",
            timeout=capability_probe.SETUP_TOOL_PROBE_TIMEOUT_S,
        )
        capability_probe._probe_tools(Adapter(), "main", "m", scrub, 3.0)
    finally:
        capability_probe._post = original
    assert seen == [capability_probe.SETUP_TOOL_PROBE_TIMEOUT_S, 3.0]


@pytest.mark.parametrize(
    "value", [None, "60", float("nan"), float("inf"), 0.0, -1.0, True]
)
def test_an_adapter_without_a_usable_timeout_falls_back_to_the_probe_wait(
    value: Any,
) -> None:
    class Adapter:
        pass

    adapter = Adapter()
    if value is not None:
        adapter.timeout = value  # type: ignore[attr-defined]
    assert capability_probe.probe_wait(adapter) == capability_probe.PROBE_TIMEOUT_S


def test_a_usable_timeout_is_the_wait() -> None:
    class Adapter:
        timeout = 600

    assert capability_probe.probe_wait(Adapter()) == 600.0


def test_a_slow_stream_and_a_slow_models_listing_name_the_provider_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    scrub = capability_probe._Scrubber("")

    class Adapter:
        timeout = 7.0
        _retry_policy = None

        def complete_stream(self, *args: Any, **kwargs: Any) -> Any:
            raise httpx.ReadTimeout("slow")

    def slow_listing(adapter: Any, timeout: Any = None) -> Any:
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(capability_probe, "read_models_listing", slow_listing)
    stream = capability_probe._probe_streaming(Adapter(), "main", "m", scrub)
    context = capability_probe._probe_context(Adapter(), "m", scrub)
    assert stream.detail == "did not answer within 7 s"
    assert context.detail == "could not read /models: did not answer within 7 s"
