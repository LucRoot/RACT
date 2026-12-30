"""A config value RACT cannot use is named by its field, never shown.

A key pasted into the wrong field of ract.yaml (a number field, a mode, a
path) must not reach the terminal or a file when RACT refuses the value.
Each field below is set, alone, to a sentinel with no shape the redaction
knows, and each command that reads the config runs on it; stdout, stderr and
every file under the project and the profile are searched for the sentinel.

RACT has no config schema to list the fields from, so the list is written out
here: each field a command of this version reads (found by reading the code
and by a reader's probe of 86 fields), with the provider fields under one slot.
Fields whose value is a name RACT prints and records by design (a provider, a
skill, a project, a model, a path, an owner, a URL) are listed in NAMES and not
run: showing that name is what the field is for.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.security.test_yaml_error_sweep_every_verb import _env, _ract

SENTINEL = "ZQsentinelVALUEabcdefgh"
BASE: dict[str, Any] = {
    "project": {"name": "demo"},
    "manager_provider": "m",
    "providers": {
        "m": {
            "adapter": "openai_compatible",
            "base_url": "http://127.0.0.1:9/v1",
            "model": "x",
            "api_key": "x",
        }
    },
}
FIELDS = """
agent agent.max_steps agent.step_tools allow_novelty_overrun brainstorm
brainstorm.enabled chestertons_fence chestertons_fence.enabled
context_budget_tokens coverage_gate coverage_gate.badge_path
coverage_gate.command coverage_gate.enabled coverage_gate.hard_fail
coverage_gate.min_percent coverage_gate.per_file_min_percent
coverage_gate.update_baseline dead_code_auction dead_code_auction.enabled
dead_code_auction.min_age_days egress git_mode github.owner github.repo
held_out hooks inference_router inference_router.endpoints legacy_whisperer
legacy_whisperer.enabled limits limits.max_cost limits.max_iterations
limits.max_minutes limits.max_tokens limits.token_budget manager_provider mcp
mcp.servers mcp_servers memory memory.path mutation_gate mutation_gate.command
mutation_gate.enabled mutation_gate.min_score mutation_gate.timeout
notify.channel novelty_budget plan project.name prompts_dir
providers.m.adapter providers.m.api_key_env providers.m.base_url
providers.m.capabilities providers.m.context_budget_tokens
providers.m.context_window providers.m.headers providers.m.input_cost_per_1k
providers.m.max_retries providers.m.max_tokens providers.m.model
providers.m.output_cost_per_1k providers.m.reasoning_effort
providers.m.retry_backoff providers.m.retry_delay providers.m.retry_max_delay
providers.m.score_weights providers.m.temperature providers.m.timeout
providers.m.token_budget providers.m.url providers.m.wsl_distro
reasoning_effort release release.channel release.owner release.repo
retrieval retrieval.host retrieval.timeout retrieval.url sandbox sandbox.mode
skill substrate_loop temperature trace trace.dir trace.keep_prompts trust
verify token_budget advisory_reviewer.timeout_seconds legacy_whisperer.top_k
legacy_whisperer.max_history_lines retrieval.top_k temperature.code
temperature.plan coverage_gate.timeout coverage_gate.per_file
mutation_gate.per_file mutation_gate.hard_fail
""".split()
NAMES = {
    "manager_provider",
    "skill",
    "project.name",
    "providers.m.model",
    "providers.m.api_key_env",
    "providers.m.wsl_distro",
    "github.owner",
    "github.repo",
    "release.owner",
    "release.repo",
    "memory.path",
    "trace.dir",
    "prompts_dir",
    "coverage_gate.badge_path",
    "coverage_gate.command",
    "mutation_gate.command",
    "notify.channel",
    "release.channel",
    "retrieval.host",
    "retrieval.url",
    "providers.m.url",
    "providers.m.base_url",
}
COMMANDS = [
    ["-p", "x"],
    ["run", "x"],
    ["run", "--loop", "--yolo", "--max-iterations", "1", "x"],
    ["doctor"],
    ["doctor", "--check-providers"],
    ["config", "validate"],
    ["provider", "health"],
    ["router", "health"],
    ["audit"],
    ["mcp", "list"],
    ["retrieval", "search", "x"],
    ["fence", "inspect", "--file", "README.md"],
    ["coverage", "status"],
    ["infer", "x"],
    ["status"],
    ["trust"],
]


def _config(field: str) -> str:
    data = yaml.safe_load(yaml.safe_dump(BASE))
    *parents, leaf = field.split(".")
    node = data
    for part in parents:
        child = node.get(part)
        if not isinstance(child, dict):
            child = node[part] = {}
        node = child
    node[leaf] = SENTINEL
    return yaml.safe_dump(data, sort_keys=False)


def _workspace(root: Path, text: str) -> tuple[Path, dict[str, str]]:
    import subprocess

    ws, profile = root / "ws", root / "profile"
    for folder in (ws, profile / "local", profile / "roaming", profile / "home"):
        folder.mkdir(parents=True)
    (profile / "tmp").mkdir()
    (ws / "README.md").write_text("# demo\n", encoding="utf-8")
    (ws / "ract.yaml").write_text(text, encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=d", "-c", "user.email=d@example.invalid"]
        + ["commit", "-q", "-m", "c"],
        cwd=ws,
        check=True,
        capture_output=True,
    )
    return ws, _env(profile)


def test_the_field_list_has_no_repeats() -> None:
    assert len(FIELDS) == len(set(FIELDS))
    assert NAMES <= set(FIELDS)


@pytest.mark.parametrize("field", [f for f in FIELDS if f not in NAMES])
def test_a_value_ract_cannot_use_is_never_shown(tmp_path: Path, field: str) -> None:
    import subprocess

    text = _config(field)

    def one(index: int) -> tuple[str, str]:
        root = tmp_path / f"c{index}"
        ws, env = _workspace(root, text)
        args = [*COMMANDS[index], "--config", "ract.yaml"]
        try:
            done = _ract(*args, cwd=ws, env=env)
        except subprocess.TimeoutExpired:
            return " ".join(args), "timed out"
        found = [s for s in ("stdout", "stderr") if SENTINEL in getattr(done, s)]
        found += _holding_sentinel(root)
        return " ".join(args), ", ".join(found)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(one, range(len(COMMANDS))))
    shown = {command: where for command, where in results if where}
    assert shown == {}, shown


def _holding_sentinel(root: Path) -> list[str]:
    return [
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file()
        and path.name != "ract.yaml"
        and ".git" not in path.parts
        and SENTINEL.encode() in path.read_bytes()
    ]
