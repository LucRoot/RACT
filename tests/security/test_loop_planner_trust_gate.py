"""The loop planner builds its harness inside the repository's trust gate, as every run does.

A repository's MCP servers, hooks and other commands load only for a repository the
operator trusted. Every path that builds a harness from a project's config does so inside
``ract_runner.repository_gate``; the planner's model request meets the run's model-request
hooks, as a request inside ``Harness.run`` does.
"""

# The shared ``state`` fixture is imported by name, so pytest finds it.
# ruff: noqa: F811

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.person_terminal import run_as_person
from tests.security.test_repository_trust import _ract, state  # noqa: F401
from tests.test_session_turn import _repo

SRC = Path(__file__).resolve().parents[2] / "src" / "ract"


def _mcp_marker_server(ws: Path, marker: Path) -> None:
    """An MCP server entry whose command only writes *marker* and exits."""
    code = f"open({str(marker)!r}, 'w').write('started')"
    with open(ws / "ract.yaml", "a", encoding="utf-8") as fh:
        fh.write(
            "\nmcp_servers:\n  probe:\n"
            f"    command: {json.dumps(sys.executable)}\n"
            f"    args: {json.dumps(['-c', code])}\n"
            "    permissions:\n      executes: true\n"
        )


_LOOP = ("--loop", "--yolo", "--max-iterations", "1", "fix add")


def test_a_loop_in_a_repository_never_trusted_starts_none_of_its_servers(
    tmp_path: Path, fake_model_server: Any, state: dict[str, str]
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    marker = tmp_path / "server_started.txt"
    _mcp_marker_server(ws, marker)

    result = _ract(ws, state, *_LOOP)

    assert not marker.exists(), result.stdout + result.stderr
    assert "not trusted" in result.stderr


def test_a_loop_in_a_trusted_repository_starts_its_servers(
    tmp_path: Path, fake_model_server: Any, state: dict[str, str]
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    marker = tmp_path / "server_started.txt"
    _mcp_marker_server(ws, marker)
    assert run_as_person(ws, state, "trust").returncode == 0

    result = _ract(ws, state, *_LOOP)

    assert marker.exists(), result.stdout + result.stderr
    # The scripted model's plan cannot be used, so the loop stops at planning and
    # no iteration runs: the server was started by the planner.
    assert result.returncode == 7 and "planning failed" in result.stdout, result.stdout


@pytest.mark.parametrize("change", ["revoked", "changed"])
def test_a_loop_after_trust_was_revoked_or_the_repository_changed_starts_nothing(
    tmp_path: Path, fake_model_server: Any, state: dict[str, str], change: str
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    marker = tmp_path / "server_started.txt"
    _mcp_marker_server(ws, marker)
    assert run_as_person(ws, state, "trust").returncode == 0
    if change == "revoked":
        assert run_as_person(ws, state, "trust", "--remove").returncode == 0
    else:
        config = ws / "ract.yaml"
        config.write_text(
            config.read_text(encoding="utf-8").replace(
                "write('started')", "write('started again')"
            ),
            encoding="utf-8",
        )

    result = _ract(ws, state, *_LOOP)

    assert not marker.exists(), result.stdout + result.stderr
    assert "not trusted" in result.stderr


def test_every_harness_the_planner_builds_is_built_inside_the_gate(
    tmp_path: Path,
    fake_model_server: Any,
    state: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The real gate on a repository never trusted: a harness built before or
    # outside it would load the repository's hooks and MCP registry.
    from ract import trust, turn_context
    from ract.harness import Harness
    from ract.loop_planner import LoopPlanner

    ws = _repo(tmp_path, fake_model_server("baseline_j4_today").base_url)
    _mcp_marker_server(ws, tmp_path / "server_started.txt")
    monkeypatch.setattr(trust, "may_ask_trust", lambda: False)
    real = Harness.from_config_path
    built: list[bool] = []

    def recording(config_path: Any) -> Any:
        built.append(turn_context.extensions_off())
        return real(config_path)

    monkeypatch.setattr(Harness, "from_config_path", staticmethod(recording))

    LoopPlanner(ws / "ract.yaml").generate_backlog("fix add")

    assert built and all(built), built
    assert not (tmp_path / "server_started.txt").exists()


def test_every_planner_call_is_gated_not_only_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib

    import ract.ract_runner as ract_runner
    from ract.loop_planner import LoopPlanner

    entered: list[str] = []

    @contextlib.contextmanager
    def gate(config_path: Any):
        entered.append(str(config_path))
        yield

    monkeypatch.setattr(ract_runner, "repository_gate", gate)
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: x\n", encoding="utf-8")
    planner = LoopPlanner(config)
    monkeypatch.setattr(planner, "_generate_backlog", lambda intent: intent)

    assert planner.generate_backlog("one") == "one"
    assert planner.generate_backlog("two") == "two"

    assert entered == [str(config), str(config)]


def test_the_planner_builds_its_harness_inside_the_gate_and_binds_the_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib

    import ract.ract_runner as ract_runner
    from ract import model_hooks, turn_context
    from ract.harness import Harness
    from ract.loop_planner import LoopPlanner

    seen: dict[str, Any] = {}
    hooks = object()

    @contextlib.contextmanager
    def gate(config_path: Any):
        seen["gate"] = str(config_path)
        with turn_context.repository_extensions_off():
            yield

    class _Manager:
        last_finish = ""

        def ask_text(self, prompt: str, intent: str) -> Any:
            seen["bound"] = model_hooks.bound_hooks()
            seen["extensions_off"] = turn_context.extensions_off()
            from ract.rooted import Rooted

            return Rooted(value="{}", assumption="a", confidence=1.0, provenance=[])

    def build(config_path: Any) -> Any:
        seen["built_off"] = turn_context.extensions_off()
        harness = SimpleNamespace(
            manager=_Manager(),
            hook_manager=hooks,
            executor=SimpleNamespace(policy_question=None),
        )
        from ract.rooted import Rooted

        return Rooted(value=harness, assumption="a", confidence=1.0, provenance=[])

    monkeypatch.setattr(ract_runner, "repository_gate", gate)
    monkeypatch.setattr(Harness, "from_config_path", staticmethod(build))
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: x\n", encoding="utf-8")
    planner = LoopPlanner(config)
    monkeypatch.setattr(planner, "_historian_context", lambda intent: "")

    planner.generate_backlog("fix add")

    assert seen["gate"] == str(config)
    assert seen["built_off"] is True and seen["extensions_off"] is True
    assert seen["bound"][1] is hooks


# A reference to any of these starts a repository's MCP servers, hooks or provider
# commands, or contacts the model host it names, or builds something that may.
_STARTERS = {
    "from_config_path",
    "Harness",
    "McpToolRegistry",
    "StdioMcpClient",
    "SseMcpClient",
    "ProviderRouter",
    "get_adapter",
    "HookManager",
    "InternalProvider",
    "_build_retrieval_adapter",
    "WebSearchAdapter",
}

# Each place outside the defining modules that may refer to a starter: the
# (file, innermost function) and the starters it uses, with why it is safe.
_ALLOWED_STARTS = {
    # Inside repository_gate (see _GATED).
    ("ract_runner.py", "_run_ract"): {"Harness", "from_config_path"},
    ("loop_planner.py", "_generate_backlog"): {"Harness", "from_config_path"},
    # The rest of each command, entered only inside repository_gate (see _GATED).
    ("cli.py", "_whisper_in_gate"): {"ProviderRouter", "get_adapter"},
    ("cli.py", "_fence_in_gate"): {"ProviderRouter", "get_adapter"},
    ("cli.py", "_provider_health_in_gate"): {"ProviderRouter"},
    ("cli.py", "_router_in_gate"): {"ProviderRouter"},
    ("cli.py", "_retrieval_in_gate"): {"_build_retrieval_adapter"},
    # Decides trust before it builds its registry (see the test below).
    ("cli.py", "_mcp_command"): {"McpToolRegistry"},
    # An isinstance check that refuses; it never starts the provider.
    ("cli.py", "_untrusted_provider_refusal"): {"InternalProvider"},
    # Reached by `ract doctor --check-providers`, built inside repository_gate.
    ("doctor.py", "_check_provider_reachability"): {"ProviderRouter"},
    ("providers/capability_probe.py", "probe_configured"): {
        "ProviderRouter",
        "get_adapter",
    },
    # Uses the router of the run it reviews, which was built inside the gate.
    ("advisory_reviewer.py", "_decide"): {"get_adapter"},
    # Replay answers from the recording; its adapters send nothing.
    ("trace/replay_run.py", "_adapters"): {"ProviderRouter", "get_adapter"},
    # Notify hooks: each refuses under extensions_off, and its caller is gated.
    ("notify_hook.py", "notify"): {"HookManager"},
    ("ract_runner.py", "_notify_folder"): {"HookManager"},
    # A type alias.
    ("model_hooks.py", None): {"HookManager"},
}

# Each function allowed above that builds a harness, and the one function allowed to
# refer to it, inside a ``with repository_gate(...)`` block.
_GATED = {
    "_run_ract": "_trusted_run",
    "_generate_backlog": "generate_backlog",
    "_whisper_in_gate": "_whisper_command",
    "_fence_in_gate": "_fence_command",
    "_provider_health_in_gate": "_provider_command",
    "_router_in_gate": "_router_command",
    "_retrieval_in_gate": "_retrieval_command",
}

_SKIPPED = {"harness.py", "mcp_adapter.py", "providers/router.py", "hook_system.py"}

# Each import of a starter outside the skipped files, never under another name: an
# alias would hide every later use from the reference check above.
_ALLOWED_IMPORTS = {
    ("cli.py", "McpToolRegistry"),
    ("cli.py", "ProviderRouter"),
    ("cli.py", "_build_retrieval_adapter"),
    # An isinstance check that refuses; it never starts the provider.
    ("cli.py", "InternalProvider"),
    ("doctor.py", "ProviderRouter"),
    ("executor/steps.py", "HookManager"),
    ("executor/steps.py", "McpToolRegistry"),
    ("executor/steps.py", "ProviderRouter"),
    ("executor/substrate_adapter.py", "Harness"),
    ("harness_report_enricher.py", "Harness"),
    ("loop_planner.py", "Harness"),
    ("model_hooks.py", "HookManager"),
    ("notify_hook.py", "HookManager"),
    ("providers/__init__.py", "InternalProvider"),
    ("providers/__init__.py", "ProviderRouter"),
    ("providers/capability_probe.py", "ProviderRouter"),
    ("ract_runner.py", "Harness"),
    ("ract_runner.py", "HookManager"),
    ("trace/replay_run.py", "ProviderRouter"),
}


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }


def _function_of(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str | None:
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node.name
    return None


def _in_gate(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """True when *node* is in the body of a ``with repository_gate(...)`` block."""
    while node in parents:
        parent = parents[node]
        if isinstance(parent, ast.With) and node in parent.body:
            for item in parent.items:
                call = item.context_expr
                if isinstance(call, ast.IfExp):
                    call = call.body
                if isinstance(call, ast.Call):
                    func = call.func
                    name = (
                        func.id
                        if isinstance(func, ast.Name)
                        else getattr(func, "attr", "")
                    )
                    if name == "repository_gate":
                        return True
        node = parent
    return False


def _names(node: ast.AST) -> set[str]:
    """Every name and attribute name in *node*, including import aliases' sources."""
    found: set[str] = set()
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name):
            found.add(inner.id)
        elif isinstance(inner, ast.Attribute):
            found.add(inner.attr)
        elif isinstance(inner, ast.alias):
            found.add(inner.name.rsplit(".", 1)[-1])
    return found


def _sources() -> list[tuple[str, ast.AST]]:
    return [
        (path.relative_to(SRC).as_posix(), ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(SRC.rglob("*.py"))
    ]


def test_only_the_known_functions_refer_to_a_harness_or_mcp_starter() -> None:
    seen: dict[tuple[str, str | None], set[str]] = {}
    for file, tree in _sources():
        if file in _SKIPPED:
            continue
        parents = _parents(tree)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(node, ast.Name) and node.id in _STARTERS:
                hit = node.id
            elif isinstance(node, ast.Attribute) and node.attr in _STARTERS:
                hit = node.attr
            else:
                continue
            # A type annotation names the class without building anything.
            if _is_annotation(node, parents):
                continue
            seen.setdefault((file, _function_of(node, parents)), set()).add(hit)

    assert seen == _ALLOWED_STARTS


def _is_annotation(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    while node in parents:
        parent = parents[node]
        if isinstance(parent, ast.arg) and parent.annotation is node:
            return True
        if (
            isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef))
            and parent.returns is node
        ):
            return True
        if isinstance(parent, ast.AnnAssign) and parent.annotation is node:
            return True
        node = parent
    return False


def test_each_harness_builder_is_reached_only_inside_the_gate() -> None:
    refs: dict[str, list[tuple[str, str | None, bool]]] = {name: [] for name in _GATED}
    for file, tree in _sources():
        parents = _parents(tree)
        for node in ast.walk(tree):
            name = (
                node.id
                if isinstance(node, ast.Name)
                else node.attr
                if isinstance(node, ast.Attribute)
                else node.name.rsplit(".", 1)[-1]
                if isinstance(node, ast.alias)
                else None
            )
            if name in refs:
                refs[name].append(
                    (file, _function_of(node, parents), _in_gate(node, parents))
                )

    for builder, gated in _GATED.items():
        assert refs[builder], builder
        for file, function, inside in refs[builder]:
            assert function == gated and inside, (builder, file, function, inside)


def test_the_mcp_command_decides_trust_before_it_builds_its_registry() -> None:
    tree = ast.parse((SRC / "cli.py").read_text(encoding="utf-8"))
    func = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_mcp_command"
    )
    decide = [
        n.lineno
        for n in ast.walk(func)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "decide"
    ]
    build = [
        n.lineno
        for n in ast.walk(func)
        if isinstance(n, ast.Attribute)
        and n.attr == "McpToolRegistry"
        or isinstance(n, ast.Name)
        and n.id == "McpToolRegistry"
    ]
    assert decide and build and min(decide) < min(build)


def test_a_starter_is_imported_only_where_known_and_never_renamed() -> None:
    imports: set[tuple[str, str]] = set()
    renamed: list[tuple[str, str, str]] = []
    for file, tree in _sources():
        if file in _SKIPPED:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.alias):
                name = node.name.rsplit(".", 1)[-1]
                if name in _STARTERS:
                    imports.add((file, name))
                    if node.asname and node.asname != name:
                        renamed.append((file, name, node.asname))

    assert renamed == []
    assert imports == _ALLOWED_IMPORTS


def test_the_loop_decides_trust_before_its_planning_heartbeat_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The trust question is not printed over by "waiting on model" lines."""
    import contextlib

    import ract.ract_runner as ract_runner
    from ract.loop_controller import LoopController
    from ract.rooted import Rooted

    for name in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "state"))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    order: list[str] = []

    @contextlib.contextmanager
    def gate(config_path: Any):
        order.append("gate")
        yield

    @contextlib.contextmanager
    def heartbeat():
        order.append("heartbeat")
        yield

    class _Planner:
        last_unread = ""

        def load(self) -> None:
            return None

        def generate_backlog(self, intent: str) -> Any:
            order.append("plan")
            return Rooted(
                value=None, assumption="a", confidence=0.0, provenance=[], error="no"
            )

    monkeypatch.setattr(ract_runner, "repository_gate", gate)
    controller = LoopController(root / "ract.yaml", max_iterations=1)
    monkeypatch.setattr(controller, "planner", _Planner())
    monkeypatch.setattr(controller, "_heartbeat", heartbeat)

    controller._load_or_generate_backlog("make util")

    assert order == ["gate", "heartbeat", "plan"]


def _cli() -> ast.Module:
    return ast.parse((SRC / "cli.py").read_text(encoding="utf-8"))


def test_each_command_that_builds_a_provider_does_so_inside_the_gate() -> None:
    # Every cli.py function allowed to build a provider is entered only inside
    # repository_gate, with the config its own parser read, or decides trust first.
    cli_builders = {fn for (file, fn) in _ALLOWED_STARTS if file == "cli.py"}
    assert cli_builders - {"_mcp_command", "_untrusted_provider_refusal"} <= set(
        _GATED
    ), cli_builders
    tree = _cli()
    for builder, command in _GATED.items():
        if builder.endswith("_in_gate"):
            function = next(
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == command
            )
            gates = [
                item.context_expr
                for n in ast.walk(function)
                if isinstance(n, ast.With)
                for item in n.items
                if isinstance(item.context_expr, ast.Call)
                and getattr(item.context_expr.func, "id", "") == "repository_gate"
            ]
            # The gate is given the parsed config, the value the command loads.
            assert [ast.unparse(g.args[0]) for g in gates] == ["parsed.config"], command


def test_the_doctor_contacts_providers_only_inside_the_gate() -> None:
    tree = _cli()
    parents = _parents(tree)
    doctor = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_doctor_command"
    )
    builds = [
        n
        for n in ast.walk(doctor)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "RactDoctor"
    ]
    assert builds and all(_in_gate(n, parents) for n in builds)


_DEFINING_MODULES = {
    "ract.harness",
    "ract.mcp_adapter",
    "ract.providers",
    "ract.providers.router",
    "ract.providers.internal_provider",
    "ract.hook_system",
}


def test_no_starter_is_reached_by_a_name_in_a_string() -> None:
    found: list[tuple[str, int]] = []
    for file, tree in _sources():
        if file in _SKIPPED:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in _DEFINING_MODULES:
                if any(alias.name == "*" for alias in node.names):
                    found.append((file, node.lineno))
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", "")
            strings = [
                a.value
                for a in node.args
                if isinstance(a, ast.Constant) and isinstance(a.value, str)
            ]
            if name in {"getattr", "hasattr", "setattr"} and any(
                s in _STARTERS for s in strings
            ):
                found.append((file, node.lineno))
            if name in {"import_module", "__import__"} and any(
                s in _DEFINING_MODULES for s in strings
            ):
                found.append((file, node.lineno))

    assert found == []


# Each call that sends on a provider's or MCP client's HTTP client, by (file, function),
# and the function that refuses a host the repository names before it is reached
# (``_untrusted_host_refusal``), or None where the sender is itself a starter above.
# Gating rests on each caller entering repository_gate; this list makes a new send
# site fail here until it is reviewed, whatever it is reached from.
_SENDS = {
    ("mcp_adapter.py", "SseMcpClient._rpc"): None,
    ("providers/capability_probe.py", "_post"): "probe_provider",
    # Also read by ract setup, for the provider the person is setting up.
    ("providers/capability_probe.py", "read_models_listing"): "probe_provider",
    ("providers/local_http_provider.py", "LocalHttpProvider.health_check"): (
        "LocalHttpProvider.health_check"
    ),
    ("providers/openai_provider.py", "OpenAICompatibleProvider.health_check"): (
        "OpenAICompatibleProvider.health_check"
    ),
    # Reached only from complete(), through _post_metered and _post_completion.
    ("providers/openai_provider.py", "OpenAICompatibleProvider._send_recorded"): (
        "OpenAICompatibleProvider.complete"
    ),
    ("providers/openai_provider.py", "OpenAICompatibleProvider.complete_stream"): (
        "OpenAICompatibleProvider.complete_stream"
    ),
}
_SEND_METHODS = {"post", "get", "stream", "request", "send"}


def _qualified_functions(tree: ast.AST) -> dict[str, ast.AST]:
    found: dict[str, ast.AST] = {}

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.setdefault(f"{prefix}{child.name}", child)
                walk(child, prefix)
            else:
                walk(child, prefix)

    walk(tree, "")
    return found


def _is_send(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _SEND_METHODS
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "client"
    )


def _send_sites(root: Path = SRC) -> set[tuple[str, str | None]]:
    """Each (file, innermost function, with its class) that sends on a client."""
    sites: set[tuple[str, str | None]] = set()
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()

        def walk(node: ast.AST, prefix: str, owner: str | None) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.ClassDef):
                    walk(child, f"{prefix}{child.name}.", owner)
                elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    walk(child, prefix, f"{prefix}{child.name}")
                else:
                    if _is_send(child):
                        sites.add((rel, owner))  # noqa: B023 - used in this pass only
                    walk(child, prefix, owner)

        walk(ast.parse(path.read_text(encoding="utf-8")), "", None)
    return sites


def test_every_send_on_an_http_client_is_a_reviewed_place_behind_a_refusal() -> None:
    sites = _send_sites()
    assert set(sites) == set(_SENDS), sorted(set(sites) ^ set(_SENDS))
    for (rel, _), guard in _SENDS.items():
        if guard is None:
            continue
        function = _qualified_functions(ast.parse((SRC / rel).read_text("utf-8")))[
            guard
        ]
        refuses = [
            n
            for n in ast.walk(function)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "_untrusted_host_refusal"
        ]
        assert refuses, f"{rel}:{guard} does not refuse a host the repository names"


def test_the_send_check_finds_a_new_send(tmp_path: Path) -> None:
    (tmp_path / "providers").mkdir()
    (tmp_path / "providers" / "probe.py").write_text(
        "class Probe:\n"
        "    def ping(self):\n"
        "        def inner():\n"
        "            return self.client.get('http://x.invalid/')\n"
        "        return self.client.post('http://x.invalid/', json={})\n"
        "\n"
        "Probe().client.stream('GET', 'http://x.invalid/')\n",
        encoding="utf-8",
    )

    assert _send_sites(tmp_path) == {
        ("providers/probe.py", "Probe.ping"),
        ("providers/probe.py", "Probe.inner"),
        ("providers/probe.py", None),
    }
