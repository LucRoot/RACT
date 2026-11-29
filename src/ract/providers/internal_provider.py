import subprocess
from typing import Any

from ract import egress_scan, redaction, turn_context, wall_clock
from ract.providers.base import ProviderAdapter
from ract.rooted import Rooted


class InternalProvider(ProviderAdapter):
    """Provider that routes prompts to a local command via stdin/stdout."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.command = config.get("command", [])

    @property
    def name(self) -> str:
        return "internal"

    def models(self) -> list[str]:
        return ["internal"]

    def capabilities(self) -> set[str]:
        return {"chat"}

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        max_tokens: int = 512,
        temperature: float = 0.3,
    ) -> Rooted[dict[str, Any]]:
        if not self.command:
            return Rooted(
                value=None,
                assumption="Internal provider has a configured command.",
                confidence=0.0,
                provenance=["internal_provider"],
                error="No command configured for internal provider.",
            )
        if turn_context.extensions_off():
            # The command comes from the repository's ract.yaml; an untrusted
            # (headless) run does not run it (S-025).
            return Rooted(
                value=None,
                assumption="The internal provider's command may run here.",
                confidence=0.0,
                provenance=["internal_provider"],
                error=(
                    "refused: the internal provider runs a command from this "
                    "repository's ract.yaml, and an untrusted run does not run it"
                ),
                hint="use an HTTP provider for headless runs, or run interactively",
            )
        if wall_stop := wall_clock.stop_if_exhausted():
            return Rooted(
                value=None,
                assumption="The run is within its wall-clock limit.",
                confidence=0.0,
                provenance=["internal_provider"],
                error=wall_stop,
            )
        last_user = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                last_user = msg.get("content", "")
                break
        # S-022: the same last-line scan as every other provider request.
        last_user, redacted = egress_scan.scan_text(last_user)
        egress_scan.notify(redacted, "the internal provider command")
        # V7-11 (ADR-0051 D3): the bytes given to the command are the request
        # body; its stdout is the reply. The trace is checked first (D6).
        from ract.trace import model_record  # noqa: PLC0415

        body = last_user.encode("utf-8")
        try:
            model_record.record_request(
                provider=self.name,
                model="internal",
                adapter=type(self).__name__,
                body=body,
                messages=list(messages),
            )
        except model_record.RequestRefused as exc:
            # Refused before the command ran (V7-11), or denied by a model hook
            # (V7-R22): in words, never a traceback.
            return Rooted(
                value=None,
                assumption="The request can be recorded and its hooks allow it.",
                confidence=0.0,
                provenance=["internal_provider"],
                error=str(exc),
            )
        from ract import tree_snapshot

        # The provider command is a program that can change the tree: the
        # turn's snapshot finishes first.
        try:
            tree_snapshot.wait_for_snapshot()
        except tree_snapshot.SnapshotWaitStopped as exc:
            return Rooted(
                value=None,
                assumption="The turn is still running.",
                confidence=0.0,
                provenance=["internal_provider"],
                error=str(exc),
            )
        try:
            proc = subprocess.run(
                self.command,
                input=body,
                capture_output=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            try:
                model_record.record_response(b"", None)
            except OSError as record_exc:  # the trace marked itself failed
                print(
                    f"[internal_provider] reply not recorded: {record_exc}", flush=True
                )
            return Rooted(
                value=None,
                assumption="Internal command executes successfully.",
                confidence=0.0,
                provenance=["internal_provider"],
                error=f"Internal command failed: {redaction.redact(str(exc))}",
            )
        model_record.record_response(
            proc.stdout,
            {"choices": [{"finish_reason": "stop"}]} if proc.returncode == 0 else None,
        )
        stdout = proc.stdout.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            return Rooted(
                value=None,
                assumption="Internal command exits with status 0.",
                confidence=0.0,
                provenance=["internal_provider"],
                error=f"Internal command exited {proc.returncode}: "
                f"{redaction.redact(stderr or stdout)}",
            )
        return Rooted(
            value={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": stdout,
                        }
                    }
                ]
            },
            assumption="Internal command output is the assistant response.",
            confidence=0.9,
            provenance=["internal_provider"],
            provider="internal",
        )
