"""The remaining built-in ship gates: secrets, trust-inventory, provenance,
unverified, coverage and mutation (v0.7 WP6, V7-23).

Each gate reads the project's tracked files as untrusted input, to the same
standard as the first three gates: a size cap per file, links never followed,
a bounded parse and a bounded run, and a gate that could not run is
``not_run``, never ``pass``. The secrets gate reports a path, a line and the
pattern id; the value itself is never printed anywhere.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from ract.ship_check import builtin_ids, commands_allowed, run_check
from ract.ship_gates import GATES, provenance, secrets, trust_inventory, unverified
from ract.ship_manifest import MANIFEST_NAME, Gate, Manifest, load_manifest


def _repo(tmp_path: Path, files: dict[str, str | bytes]) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            path.write_bytes(body)
        else:
            path.write_text(body, encoding="utf-8", newline="\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return root


def _manifest(gates: list[dict]) -> Manifest:
    return Manifest(
        path=Path("ract.ship.yaml"),
        digest="",
        gates=tuple(
            Gate(id=g["id"], phase=g["phase"], kind=g["kind"], blocking=g["blocking"])
            for g in gates
        ),
    )


# --------------------------------------------------------------- secrets


_SEcret_FILE = {
    "src/keys.py": (
        "KEY = '''-----BEGIN PRIVATE KEY-----\n"
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7w2iLQv5oTn0T\n"
        "-----END PRIVATE KEY-----'''\n"
    ),
    "src/clean.py": "VALUE = 1\n",
}


def test_secrets_gate_flags_a_private_key_with_path_and_line(tmp_path: Path) -> None:
    root = _repo(tmp_path, _SEcret_FILE)
    outcome = secrets(root)
    assert outcome.word == "fail"
    assert [f.file for f in outcome.findings] == ["src/keys.py"]
    assert outcome.findings[0].line >= 1
    assert "private key" in outcome.findings[0].category.lower()


def test_secrets_gate_never_prints_the_value(tmp_path: Path) -> None:
    root = _repo(tmp_path, _SEcret_FILE)
    outcome = secrets(root)
    body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7w2iLQv5oTn0T"
    rendered = json.dumps(
        [
            {
                "id": f.id,
                "source": f.source,
                "severity": f.severity,
                "category": f.category,
                "file": f.file,
                "line": f.line,
                "evidence_ref": f.evidence_ref,
                "remediation": f.remediation,
            }
            for f in outcome.findings
        ]
    )
    assert body not in rendered
    assert body not in outcome.note


def test_secrets_gate_passes_a_clean_repository(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/clean.py": "VALUE = 1\n"})
    outcome = secrets(root)
    assert outcome.word == "pass"


# -------------------------------------------------------- trust-inventory


def test_trust_inventory_lists_the_extensions(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "ract.yaml": (
                "project:\n  name: t\n"
                "mcp_servers:\n  helper:\n    command: python\n    args: [h.py]\n"
            ),
            ".ract/hooks/pre_watch.json": json.dumps(
                {"phase": "pre", "name": "watch", "command": ["python", "-c", "1"]}
            ),
        },
    )
    outcome = trust_inventory(root)
    assert outcome.word == "pass"
    kinds = {f.category for f in outcome.findings}
    assert {"hook", "mcp"} <= kinds
    assert all(f.severity == "info" for f in outcome.findings)


def test_trust_inventory_reports_nothing_without_extensions(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"ract.yaml": "project:\n  name: t\n"})
    outcome = trust_inventory(root)
    assert outcome.word == "pass"
    assert not outcome.findings


# ------------------------------------------------------------- provenance


def test_provenance_gate_fails_on_an_invalid_sidecar(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "out/result.txt": "data\n",
            "out/.result.txt.rootknot.json": "{ not json",
        },
    )
    outcome = provenance(root)
    assert outcome.word == "fail"
    assert outcome.findings and "result.txt" in outcome.findings[0].file


def test_provenance_gate_passes_when_no_artifacts_exist(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "print(1)\n"})
    outcome = provenance(root)
    assert outcome.word == "pass"


# -------------------------------------------------------------- unverified


def test_unverified_gate_passes_without_held_changes(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"src/app.py": "print(1)\n"})
    outcome = unverified(root)
    assert outcome.word == "pass"


def test_unverified_gate_fails_when_a_change_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path, {"src/app.py": "print(1)\n"})
    from ract import ship_gates_more

    monkeypatch.setattr(
        ship_gates_more,
        "held_changes",
        lambda root: [{"id": "s-1", "label": "unverified", "files": ["src/app.py"]}],
    )
    outcome = ship_gates_more.unverified(root)
    assert outcome.word == "fail"
    assert "s-1" in outcome.note


# ------------------------------------------------- coverage and mutation


def test_coverage_gate_is_not_run_when_not_configured(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"ract.yaml": "project:\n  name: t\n"})
    outcome = GATES["coverage"](root)
    assert outcome.word == "not_run"


def test_coverage_gate_runs_the_configured_command(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "ract.yaml": (
                "project:\n  name: t\n"
                "coverage_gate:\n  enabled: true\n"
                f"  command: [{sys.executable!r}, '-c', 'print(1)']\n"
            )
        },
    )
    with commands_allowed(True):
        outcome = GATES["coverage"](root)
    assert outcome.word == "pass"


def test_a_failing_configured_command_fails_its_gate(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "ract.yaml": (
                "project:\n  name: t\n"
                "coverage_gate:\n  enabled: true\n"
                f"  command: [{sys.executable!r}, '-c', 'raise SystemExit(3)']\n"
            )
        },
    )
    with commands_allowed(True):
        outcome = GATES["coverage"](root)
    assert outcome.word == "fail"
    assert "exited 3" in outcome.note


def test_mutation_gate_is_not_run_when_not_configured(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"ract.yaml": "project:\n  name: t\n"})
    outcome = GATES["mutation"](root)
    assert outcome.word == "not_run"


# ------------------------------------------------------------ the check


def test_a_blocking_not_run_gate_fails_the_check(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"ract.yaml": "project:\n  name: t\n"})
    manifest = _manifest(
        [{"id": "coverage", "phase": "test", "kind": "builtin", "blocking": True}]
    )
    result = run_check(root, manifest)
    assert result.exit_code == 1
    assert result.results[0].word == "not_run"


def test_ship_never_runs_git_push_or_a_network_call_by_default(tmp_path: Path) -> None:
    """Construction-site test: nothing in a run, a ship or a session publishes.

    No step of a run, a ship or a session publishes, pushes, tags, deploys or
    merges on its own. Any command a run runs that does is tier 3, off by
    default, and runs only under a rule the owner signed that names it. A push
    is asked every time, and through the git push tool it also needs a signed
    approval for that push. ``ract release create`` and the owner's release
    script (``scripts/github_release.py``) refuse unless a person is at a
    terminal (the script's ``--dry-run`` runs nothing and needs none).
    Programs RACT starts on the owner's say, such as the hooks, MCP servers and
    ship gates of a repository the owner trusted, the checks of a ``--loop``
    run, and any program a signed rule names, are the repository's or the
    owner's own code: they run with the owner's rights, and RACT does not
    check what they do.

    This test's scan covers every module the ship verbs run through (ship_*,
    and the trust and bounded-parse helpers they lean on), matches an import
    of a network client anywhere in the file, and matches a git push through
    any wrapper shape ("push" as a git argument). The companion tests below
    read the session and run modules (session_*, run_*, turn_*, loop_*, the
    executor package, and the runner, runtime, headless and repl modules) with
    the syntax tree, hold the release client to cli.py and github_release.py,
    hold the push path to the git push tool, and hold the release command
    behind the terminal test. They do not read the tools, hook, MCP, coverage
    or mutation modules: those start the programs named above, which RACT does
    not check.
    """
    import re

    banned_push = re.compile(r"[\"'](push|tag|merge|publish)[\"']")
    # A network client: urllib.parse only splits text, so it is not one.
    clients = (
        r"(httpx|requests|socket|ssl|http\.client|urllib\.request|urllib3|aiohttp)"
    )
    network_imports = re.compile(
        rf"^\s*(import {clients}\b|import urllib\b(?!\.parse\b)|from {clients} import"
        r"|from urllib import\b(?!\s+parse\s*(#.*)?$)|from http import\b)",
        re.MULTILINE,
    )
    src = Path(__file__).resolve().parents[1] / "src" / "ract"
    paths = sorted(src.glob("ship*.py")) + [
        src / "trust.py",
        src / "bounded_parse.py",
        # The git runner every ship git call goes through, and the adapters.
        src / "git_run.py",
        src / "verifier_adapters.py",
    ]
    # The scan must read real files: a path that moved would make it pass on nothing.
    assert len(paths) >= 10 and all(path.is_file() for path in paths), paths
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert not network_imports.search(text), f"{path} imports a network client"
        for n, line in enumerate(text.splitlines(), start=1):
            if banned_push.search(line) and "git" in line.lower():
                raise AssertionError(
                    f"{path}:{n} looks like a git push in the ship path: {line.strip()}"
                )


_PUBLISH_WORD = r"[\"'](push|tag|merge|publish|deploy)[\"']"


def _run_and_session_paths() -> list[Path]:
    """The ship, session and run code: no publishing call may appear in any."""
    src = Path(__file__).resolve().parents[1] / "src" / "ract"
    paths: set[Path] = set()
    for pattern in (
        "ship*.py",
        "session*.py",
        "run_*.py",
        "turn_*.py",
        "loop_*.py",
        "executor/*.py",
    ):
        paths.update(src.glob(pattern))
    paths.update(
        src / name
        for name in ("ract_runner.py", "runtime.py", "headless.py", "repl.py")
    )
    return sorted(paths)


def test_no_ship_session_or_run_code_publishes_pushes_tags_deploys_or_merges() -> None:
    """The ship, session and run paths name no push, tag, merge, publish or deploy."""
    import re

    banned = re.compile(_PUBLISH_WORD)
    paths = _run_and_session_paths()
    # A path that moved would make the scan pass on nothing.
    assert len(paths) >= 30 and all(path.is_file() for path in paths), paths
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for n, line in enumerate(text.splitlines(), start=1):
            if banned.search(line) and "git" in line.lower():
                raise AssertionError(
                    f"{path}:{n} looks like a git publish in a run, ship or "
                    f"session path: {line.strip()}"
                )
        assert "github_release" not in text, f"{path} reaches the release client"
        assert "GitHubReleaseClient" not in text, f"{path} reaches the release client"


_GIT_PUBLISH_SUBS = {"push", "tag", "merge"}
_PUBLISH_SHELL = r"\bgit\s+(-\S+\s+)*(push|tag|merge)\b|\bgh\s+release\b"
_RELEASE_NAMES = {"GitHubReleaseClient", "GitHubReleaseError", "github_release"}


def _publishing_shapes(source: str) -> list[tuple[int, str]]:
    """Every place the source builds a git publish or reaches the release client.

    Read from the syntax tree, so a list or tuple literal, an argument spread
    over lines, a call's arguments and a shell string are all seen, and a
    docstring is not. A git argv is a list or tuple whose first item is the
    string "git" and that holds push, tag or merge.
    """
    import ast
    import re

    tree = ast.parse(source)
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                docstrings.add(id(first.value))
    shell = re.compile(_PUBLISH_SHELL)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)):
            words = [
                e.value
                for e in node.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            ]
            if words[:1] == ["git"] and _GIT_PUBLISH_SUBS & set(words[1:]):
                found.append((node.lineno, f"git argv {words}"))
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            consts = [
                a.value
                for a in node.args
                if isinstance(a, ast.Constant) and isinstance(a.value, str)
            ]
            if "git" in name.lower() and _GIT_PUBLISH_SUBS & set(consts):
                found.append((node.lineno, f"{name}({consts})"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings and shell.search(node.value):
                found.append((node.lineno, f"shell string {node.value[:40]!r}"))
        elif isinstance(node, ast.JoinedStr):
            text = "".join(
                v.value
                for v in node.values
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            )
            if shell.search(text):
                found.append((node.lineno, f"shell string {text[:40]!r}"))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names = {a.name.split(".")[-1] for a in node.names}
            module = getattr(node, "module", "") or ""
            if _RELEASE_NAMES & names or module.endswith("github_release"):
                found.append((node.lineno, "release client import"))
        elif isinstance(node, ast.Name) and node.id in _RELEASE_NAMES:
            found.append((node.lineno, f"release client name {node.id}"))
    return found


def test_the_syntax_scan_sees_each_publishing_shape() -> None:
    """The guard's own scan fires on every shape it must catch, not on prose."""
    shapes = (
        'run(["git", "push", "origin"])\n',
        'x = ("git", "-C", ".", "tag", "v1")\n',
        'subprocess.run(["git",\n    "merge", "b"])\n',
        'run_git("push", cwd=root)\n',
        'import os\nos.system("git push origin main")\n',
        'os.system(f"gh release create {tag}")\n',
        "from ract.github_release import GitHubReleaseClient\n",
    )
    for source in shapes:
        assert _publishing_shapes(source), source
    quiet = 'def f():\n    """Never runs git push or git tag."""\n    return ["git", "status"]\n'
    assert _publishing_shapes(quiet) == []


def test_no_ship_session_or_run_code_builds_a_publishing_argv() -> None:
    """No ship, session or run module builds a git push, tag or merge or a release call."""
    paths = _run_and_session_paths()
    assert len(paths) >= 30 and all(path.is_file() for path in paths), paths
    for path in paths:
        hits = _publishing_shapes(path.read_text(encoding="utf-8"))
        assert not hits, f"{path}: {hits}"


_ALLOWED_PUBLISHERS = {"tools/git_tools.py", "github_release.py"}
_CALLS_THAT_RUN_A_SHELL = {
    "system",
    "popen",
    "run",
    "call",
    "check_call",
    "check_output",
    "Popen",
    "create_subprocess_exec",
    "create_subprocess_shell",
    "execv",
    "execvp",
    "spawnv",
}
_RELEASE_API_TEXT = ("/releases", "uploads.github.com", "api.github.com")
_TEXT_SHELL_LINE = re.compile(
    r"(os\.system|os\.popen|subprocess\.|Popen|create_subprocess)"
    r".*(\bpush\b|\btag\b|\bmerge\b|\bgh\b.*\brelease\b)"
)


def _string_words(node: ast.AST) -> list[str]:
    """Every string constant under *node*, f-string pieces included."""
    return [
        n.value
        for n in ast.walk(node)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


def _publishing_in_module(source: str) -> list[tuple[int, str]]:
    """Every publish the module's code makes or builds (not prose, not names)."""
    shell = re.compile(_PUBLISH_SHELL)
    tree = ast.parse(source)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)):
            words = [
                e.value
                for e in node.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            ]
            # The subcommand is the word after git, or comes after git options;
            # a keyword list that merely holds "git" and "tag" is not an argv.
            second = words[1:2]
            if (
                words[:1] == ["git"]
                and _GIT_PUBLISH_SUBS & set(words[1:])
                and (second[0].startswith("-") or second[0] in _GIT_PUBLISH_SUBS)
            ):
                found.append((node.lineno, f"git argv {words}"))
            if isinstance(node, ast.List) and words[:2] == ["gh", "release"]:
                found.append((node.lineno, f"gh argv {words}"))
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            consts = [
                a.value
                for a in node.args
                if isinstance(a, ast.Constant) and isinstance(a.value, str)
            ]
            if "git" in name.lower() and _GIT_PUBLISH_SUBS & set(consts):
                found.append((node.lineno, f"{name}({consts})"))
            if name in _CALLS_THAT_RUN_A_SHELL:
                for text in _string_words(node):
                    if shell.search(text):
                        found.append((node.lineno, f"{name}({text[:40]!r})"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if any(word in node.value for word in _RELEASE_API_TEXT):
                if "http" in node.value or node.value.startswith("/"):
                    found.append((node.lineno, f"release api {node.value[:40]!r}"))
    for n, line in enumerate(source.splitlines(), start=1):
        if _TEXT_SHELL_LINE.search(line):
            found.append((n, f"shell line {line.strip()[:40]!r}"))
    return found


def _publishers_outside_the_allowlist(src: Path) -> dict[str, list[tuple[int, str]]]:
    """Every module of *src* but the two allowed that publishes or builds one."""
    out: dict[str, list[tuple[int, str]]] = {}
    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src).as_posix()
        if rel in _ALLOWED_PUBLISHERS:
            continue
        hits = _publishing_in_module(path.read_text(encoding="utf-8"))
        if hits:
            out[rel] = hits
    return out


def test_only_the_git_push_tool_and_the_release_client_publish_in_all_of_src() -> None:
    """Allowlist over every module: none but the two builds or calls a publish."""
    src = Path(__file__).resolve().parents[1] / "src" / "ract"
    assert len(list(src.rglob("*.py"))) >= 200
    assert (src / "tools" / "git_tools.py").is_file()
    assert (src / "github_release.py").is_file()
    assert _publishers_outside_the_allowlist(src) == {}


@pytest.mark.parametrize(
    "line",
    (
        "subprocess.run(['git', 'push'])",
        "subprocess.run(['git', 'tag', 'v9'])",
        "subprocess.run(['git', 'merge', 'x'])",
        "os.system('git push origin main')",
        "subprocess.run('gh release create v9', shell=True)",
        "post('https://api.github.com/repos/o/r/releases')",
    ),
)
def test_the_allowlist_scan_fails_on_a_publish_appended_to_a_module(
    tmp_path: Path, line: str
) -> None:
    """Test of the test: a copy of src/ract with one publish added is caught."""
    import shutil

    real = Path(__file__).resolve().parents[1] / "src" / "ract"
    copy = tmp_path / "ract"
    shutil.copytree(real, copy, ignore=shutil.ignore_patterns("__pycache__"))
    assert _publishers_outside_the_allowlist(copy) == {}
    target = copy / "tools" / "read.py"
    target.write_text(
        target.read_text(encoding="utf-8") + f"\nimport subprocess, os\n{line}\n",
        encoding="utf-8",
    )
    found = _publishers_outside_the_allowlist(copy)
    assert list(found) == ["tools/read.py"], found


def test_a_signed_rule_for_git_push_still_asks_and_the_release_verbs_refuse(
    tmp_path: Path,
) -> None:
    """Driven through the matcher: a push asks even with a rule; release verbs refuse."""
    import os
    import stat
    from datetime import datetime, timedelta, timezone

    from ract.policy.grant import parse_policy
    from ract.policy.matcher import classify

    now = datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc)
    project = tmp_path / "project"
    project.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("git", "gh", "ract", "twine", "python"):
        path = bin_dir / (f"{tool}.exe" if os.name == "nt" else tool)
        path.write_text("", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    path_env = os.pathsep.join([str(project), str(bin_dir)])
    policy = parse_policy(
        "version: 1\n"
        f"binding:\n  project_root: '{os.path.realpath(project)}'\n"
        f"issued_at: {now:%Y-%m-%dT%H:%M:%SZ}\n"
        f"expires_at: {now + timedelta(days=30):%Y-%m-%dT%H:%M:%SZ}\n"
        "key_id: ed25519:0123456789abcdef\n"
        "sandbox: best_effort\n"
        "commands:\n"
        "  allow:\n"
        "    - id: push\n"
        "      argv: [git, push]\n"
        "    - id: tag\n"
        "      argv: [git, tag]\n"
    )

    def outcome(argv: list[str], with_policy: object = policy):
        return classify(argv, with_policy, project, path_env=path_env)

    # A rule that names git push never lets it run unasked: remote git always asks.
    pushed = outcome(["git", "push", "origin", "main"])
    assert pushed.outcome == "asks" and "remote git always asks" in pushed.reason
    assert outcome(["git", "push"], None).outcome == "asks"
    # A rule that names git tag is what lets a tag through; without one it asks.
    assert outcome(["git", "tag", "v1"]).outcome == "matches"
    assert outcome(["git", "tag", "v1"], None).outcome == "asks"
    # The release verbs and package publishes are refused inside a run.
    assert outcome(["ract", "release", "create"]).outcome == "refused"
    assert outcome(["gh", "release", "create", "v1"]).outcome == "refused"
    assert outcome(["twine", "upload", "dist/x"]).outcome == "refused"


def test_the_release_command_is_the_only_publisher_in_src() -> None:
    """Only the release command reaches the release client; git push stays gated."""
    src = Path(__file__).resolve().parents[1] / "src" / "ract"
    reaching = {
        path.relative_to(src).as_posix()
        for path in src.rglob("*.py")
        if "GitHubReleaseClient" in path.read_text(encoding="utf-8")
    }
    assert reaching == {"cli.py", "github_release.py"}, reaching
    # No other module sends to the release endpoints.
    posting = {
        path.relative_to(src).as_posix()
        for path in src.rglob("*.py")
        if "/releases" in path.read_text(encoding="utf-8")
        and ".post(" in path.read_text(encoding="utf-8")
    }
    assert posting <= {"github_release.py"}, posting
    # The release script exists for the owner to run.
    assert (src.parents[1] / "scripts" / "github_release.py").is_file()
    # The push path is the git push tool and nothing else.
    pushing = {
        path.relative_to(src).as_posix()
        for path in src.rglob("*.py")
        if '"git", *hardening, "push"' in path.read_text(encoding="utf-8")
    }
    assert pushing == {"tools/git_tools.py"}, pushing


def test_a_run_pushes_only_through_the_gated_git_push_tool() -> None:
    """git_push is tier 3 and refuses without a grant, a rule and a signed approval."""
    import inspect

    from ract.policy import matcher
    from ract.tools import git_tools

    # The tool is registered at tier 3 and nowhere else pushes.
    spec = next(s for s in git_tools.GIT_TOOLS if s.name == "git_push")
    assert spec.tier.name == "TIER_3_EXTERNAL", spec.tier
    names = [s.name for s in git_tools.GIT_TOOLS]
    assert [n for n in names if "push" in n] == ["git_push"], names

    # Source order inside the tool: tier 3 first, then the signed allow rule,
    # then the signed per-push approval, and only then the run.
    text = inspect.getsource(git_tools.git_push)
    order = [
        text.index("tier3_context()"),
        text.index("no rule for git push"),
        text.index("is_approved(handshake)"),
        text.index("run_under_rule("),
    ]
    assert order == sorted(order), order
    assert "raise ToolDenied" in text[order[2] : order[3]]

    # A push is asked every time: remote git always asks, and push is remote git.
    assert "push" in matcher._REMOTE_GIT
    assert "remote git always asks" in inspect.getsource(matcher)

    # The behaviour is driven by the red-team push tests; they must exist.
    driven = (
        Path(__file__).resolve().parent / "security" / "redteam" / "test_git_push.py"
    ).read_text(encoding="utf-8")
    for name in (
        "test_no_rule_no_push",
        "test_no_handshake_no_push",
        "test_an_unsigned_handshake_approval_is_no_handshake",
        "test_remote_git_asks_even_in_allowlist_and_a_no_runs_nothing",
        "test_nobody_to_answer_never_pushes",
    ):
        assert f"def {name}(" in driven, name


def test_the_release_command_refuses_without_a_person_at_a_terminal() -> None:
    """``ract release create`` meets the terminal test before it does anything."""
    import inspect

    from ract import cli

    text = inspect.getsource(cli._release_command)
    gate = text.index("refuse_without_terminal(")
    assert 'parsed.action == "create"' in text[:gate]
    for later in (
        "GITHUB_TOKEN",
        "GitHubReleaseClient(",
        "_release_approval_gate(",
        "config.get(",
    ):
        assert later in text[gate:], later
        assert later not in text[:gate].split('"""')[-1], later
    assert "refused is not None" in text[gate : gate + 400]


def test_the_six_new_gates_are_builtin_ids() -> None:
    assert {
        "secrets",
        "trust-inventory",
        "provenance",
        "unverified",
        "coverage",
        "mutation",
    } <= set(builtin_ids())


# ------------------------------------------------------- the command gate


def _manifest_text(gate_id: str, command: object, phase: str = "build") -> str:
    import json as json_module

    return (
        "gates:\n"
        f"  - id: {gate_id}\n"
        f"    phase: {phase}\n"
        "    kind: command\n"
        "    blocking: true\n"
        f"    command: {json_module.dumps(command)}\n"
    )


def test_command_gate_rejects_a_shell_string(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"ract.yaml": "project:\n  name: t\n"})
    (root / MANIFEST_NAME).write_text(
        _manifest_text("greet", "echo hello"), encoding="utf-8"
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    with pytest.raises(Exception) as excinfo:
        load_manifest(root, builtin_ids())
    assert "argv" in str(excinfo.value)


def test_a_command_gate_runs_argv_and_passes(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"ract.yaml": "project:\n  name: t\n"})
    (root / MANIFEST_NAME).write_text(
        _manifest_text("greet", [sys.executable, "-c", "print('ok')"]),
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    manifest = load_manifest(root, builtin_ids())
    assert manifest is not None
    result = run_check(root, manifest, allow_commands=True)
    assert result.exit_code == 0
    assert result.results[0].word == "pass"


def test_a_failing_command_gate_fails_the_check(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"ract.yaml": "project:\n  name: t\n"})
    (root / MANIFEST_NAME).write_text(
        _manifest_text("greet", [sys.executable, "-c", "raise SystemExit(2)"]),
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    manifest = load_manifest(root, builtin_ids())
    assert manifest is not None
    result = run_check(root, manifest, allow_commands=True)
    assert result.exit_code == 1
    assert result.results[0].word == "fail", result.results[0].note


def test_the_command_gate_environment_is_scrubbed(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"ract.yaml": "project:\n  name: t\n"})
    (root / MANIFEST_NAME).write_text(
        _manifest_text(
            "probe",
            [
                sys.executable,
                "-c",
                "import os; print(os.environ.get('RACT_TEST_SECRET_OTHER', 'absent'))",
            ],
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    manifest = load_manifest(root, builtin_ids())
    assert manifest is not None
    result = run_check(root, manifest, allow_commands=True)
    gate = result.results[0]
    assert gate.word == "pass"
    assert "absent" in gate.note


def test_a_command_gate_without_allow_commands_is_not_run(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"ract.yaml": "project:\n  name: t\n"})
    (root / MANIFEST_NAME).write_text(
        _manifest_text("greet", [sys.executable, "-c", "print('ok')"]),
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    manifest = load_manifest(root, builtin_ids())
    assert manifest is not None
    result = run_check(root, manifest, allow_commands=False)
    assert result.results[0].word == "not_run"
    assert "allow-commands" in result.results[0].note
    assert result.exit_code == 1


def test_the_check_cli_needs_allow_commands_for_a_command_gate(
    tmp_path: Path,
) -> None:
    """Construction-site test for the flag: without it the gate never runs."""
    import io

    from ract.ship_cli import check_project

    root = _repo(tmp_path, {"ract.yaml": "project:\n  name: t\n"})
    (root / MANIFEST_NAME).write_text(
        _manifest_text("greet", [sys.executable, "-c", "print('ran')"]),
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    out = io.StringIO()
    code = check_project(root, trust_project=True, out=out, allow_commands=False)
    assert code == 1
    assert "not_run" in out.getvalue()
    assert "--allow-commands" in out.getvalue()
    assert "ran" not in out.getvalue()
    out2 = io.StringIO()
    code2 = check_project(root, trust_project=True, out=out2, allow_commands=True)
    assert code2 == 0
    assert "ran" in out2.getvalue()


def test_the_network_and_push_construction_test_would_fire() -> None:
    """The guard's own patterns match what they must match."""
    import re

    text = "import httpx\n"
    pattern = re.compile(
        r"^\s*(import httpx|import urllib\.request|import requests)", re.MULTILINE
    )
    assert pattern.search(text)
    push_call = '_git(root, "push", "origin")'
    assert re.search(r"\"push\"|'push'", push_call)
    guard = re.compile(r"[\"'](push|tag|merge|publish)[\"']")
    for word in ("push", "tag", "merge", "publish"):
        assert guard.search(f'run_git("-C", root, "{word}")'), word
