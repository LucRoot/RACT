"""V7-04T: the tool-layer hardening lines of spec WP2.1 as tests (v0.7).

Tests only; no code under src/ract changes. A line the code does not meet is a strict expected
failure whose reason begins "V7-04T FOUND:", and each is a defect card for the senior lane. A line the
code meets is a plain test. The strict marks come off when the defect is fixed.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import BaseModel

import ract.tools.command  # noqa: F401  (registers its tools)
import ract.tools.git_tools  # noqa: F401
import ract.tools.read  # noqa: F401
import ract.tools.web_tools  # noqa: F401
from ract import tools as tool_layer
from ract.core.threat_model import CapabilityTier
from ract.tools import ToolSpec
from ract.trace import sink

SRC = Path(__file__).resolve().parents[1] / "src" / "ract"
FORBIDDEN_IMPORTS = ("subprocess", "socket", "httpx", "urllib.request")
FORBIDDEN_FIELD_WORDS = (
    "approval",
    "force",
    "override",
    "yolo",
    "budget",
    "limit",
    "policy",
)


class _Writer:
    def __init__(self) -> None:
        self.kinds: list[str] = []

    def emit(self, kind, payload, *, step_id=None, parent_id=None, timestamp_ns=None):  # noqa: ANN001
        self.kinds.append(str(kind))
        return None


class _WriteLikeArgs(BaseModel):
    model_config = {"extra": "forbid"}
    path: str
    content: str


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


@pytest.mark.xfail(
    strict=True,
    raises=(AssertionError, pytest.fail.Exception),
    reason="V7-04T FOUND: no pinned gate chain exists; run_tool checks arguments, tier, the tier-3 grant, prepare and the tier-2 approval in that order, with no extension slot and no audit stage (defect card for the senior lane)",
)
def test_gate_chain_order_is_pinned() -> None:
    assert getattr(tool_layer, "GATE_CHAIN", None) == (
        "argument schema",
        "tier and policy",
        "extension slot",
        "approval",
        "audit",
    )


@pytest.mark.xfail(
    strict=True,
    raises=(AssertionError, pytest.fail.Exception),
    reason="V7-04T FOUND: run_tool writes no trace event for its decision before it runs the tool (defect card for the senior lane)",
)
def test_decision_event_precedes_execution(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    writer = _Writer()
    sink.set_writer(writer)
    try:
        tool_layer.run_tool(tmp_path, "read_file", {"path": "a.txt"})
    finally:
        sink.clear_writer()
    assert any("decision" in kind for kind in writer.kinds), writer.kinds


@pytest.mark.xfail(
    strict=True,
    raises=(AssertionError, pytest.fail.Exception),
    reason="V7-04T FOUND: ToolSpec accepts a read-only tier with a write field such as content; registration does not refuse it (defect card for the senior lane)",
)
def test_read_only_tool_with_a_write_field_is_refused() -> None:
    with pytest.raises(ValueError, match="content"):
        ToolSpec(
            name="probe_read",
            tier=CapabilityTier.TIER_0_READ,
            args_model=_WriteLikeArgs,
            mutates=False,
            result_cap_bytes=1024,
            run=lambda root, args: None,
        )


@pytest.mark.xfail(
    strict=True,
    raises=(AssertionError, pytest.fail.Exception),
    reason="V7-04T FOUND: tool modules import OS APIs or read os.environ (command.py, git_tools.py, read.py, web_tools.py); the capability helpers that own those calls are not separated (defect card for the senior lane)",
)
def test_tool_modules_import_no_os_apis() -> None:
    offenders: dict[str, list[str]] = {}
    for path in sorted((SRC / "tools").glob("*.py")):
        hits = sorted(
            name
            for name in _imports(path)
            if any(
                name == bad or name.startswith(bad + ".") for bad in FORBIDDEN_IMPORTS
            )
        )
        if "os.environ" in path.read_text(encoding="utf-8"):
            hits.append("os.environ")
        if hits:
            offenders[path.name] = hits
    assert not offenders, offenders


# A field whose name matches a forbidden word but is not a policy field. Each entry says why.
REVIEWED_FIELDS = {
    (
        "read_file",
        "limit",
    ): "a line count for one read; the tool's result cap still applies, so it cannot widen a budget",
}


def test_no_model_visible_schema_carries_a_policy_field() -> None:
    offenders: dict[str, list[str]] = {}
    for name, spec in tool_layer.REGISTRY.items():
        bad = sorted(
            field
            for field in spec.args_model.model_fields
            if any(word in field.lower() for word in FORBIDDEN_FIELD_WORDS)
            and (name, field) not in REVIEWED_FIELDS
        )
        if bad:
            offenders[name] = bad
    assert not offenders, offenders


@pytest.mark.xfail(
    strict=True,
    raises=(AssertionError, pytest.fail.Exception),
    reason="V7-04T FOUND: no tool schema digest exists in src/ract, so a sandbox backend swap cannot be shown to leave the model-visible schema unchanged",
)
def test_backend_swap_keeps_the_tool_schema_digest() -> None:
    assert hasattr(tool_layer, "schema_digest")


def test_verifier_path_has_no_provider_import() -> None:
    verifier = [SRC / "verification.py", *sorted((SRC / "tools").glob("run_tests*.py"))]
    checked = [path for path in verifier if path.exists()]
    assert checked, (
        "the verifier path's modules were not found; the test would check nothing"
    )
    for path in checked:
        provider_imports = sorted(
            name
            for name in _imports(path)
            if name.startswith("ract.providers") or name == "httpx"
        )
        assert not provider_imports, (
            f"{path.name} imports a provider module: {provider_imports}"
        )


@pytest.mark.xfail(
    strict=True,
    raises=(AssertionError, pytest.fail.Exception),
    reason="V7-04T FOUND: no trace event kind records a reviewer finding that disagrees with the editor (defect card for the senior lane)",
)
def test_a_reviewer_disagreement_is_recorded_as_an_event() -> None:
    assert "disagree" in (SRC / "trace" / "events.py").read_text(encoding="utf-8")
