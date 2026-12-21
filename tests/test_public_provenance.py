"""Public provenance statement + independence lint.

Asserts that ``docs/PROVENANCE.md`` exists, is concise, names the real
provenance symbols, and that no source file under ``src/ract/`` imports from
a private or internal package. This is the load-bearing independence claim:
if a forbidden import appears, the public statement is false and the build
must fail.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
DOCS_DIR = REPO_ROOT / "docs"
SRC_DIR = REPO_ROOT / "src" / "ract"
PROVENANCE_DOC = DOCS_DIR / "PROVENANCE.md"

# Roots that may legitimately appear in src/ract imports. Everything else is
# treated as a forbidden (private/internal/undeclared) dependency. This list
# mirrors the declared dependencies in pyproject.toml plus the stdlib modules
# the package actually uses. It is intentionally maintained by hand so that
# adding a new third-party dep is a conscious, reviewed act.
ALLOWED_IMPORT_ROOTS = {
    # first-party
    "ract",
    # declared third-party (pyproject.toml [project].dependencies + [dev])
    "yaml",
    "httpx",
    "zstandard",
    "rich",
    "cryptography",
    # module_05 (ADR-0015): OpenTelemetry API/SDK/OTLP-HTTP exporter is
    # a runtime dep for the event-trace substrate. Imported lazily
    # inside ``ract.trace.otel``; declared in pyproject.toml.
    "opentelemetry",
    # threading is stdlib; the writer uses a Lock for the
    # single-writer-per-run contract (see writer.py docstring).
    "threading",
    # _thread: interrupt_main hands Ctrl-C to the main thread from the type-ahead reader (B-033s).
    "_thread",
    # dev-only libs that some modules import for optional features
    "pytest",
    "pydantic",
    "fastapi",
    "email_validator",
    "hypothesis",
    "respx",
    # future annotations + stdlib actually used by the package
    "__future__",
    "typing",
    "dataclasses",
    "pathlib",
    "json",
    # stdlib: the operator key reads its passphrase without echo (B-111)
    "getpass",
    # stdlib: the hidden-text scan looks up pictographic ranges by bisection
    "bisect",
    # stdlib: the trace item key tells "already exists" from other link errors
    "errno",
    # stdlib: the trace anchor decodes the pinned key strictly (binascii.Error)
    "binascii",
    "html",
    # stdlib: the symbol renamer refuses new names that are Python keywords
    "keyword",
    "socket",
    "re",
    "subprocess",
    "sys",
    "collections",
    "os",
    "datetime",
    "ast",
    "atexit",  # G-239 C10: the private hooks folder is removed at exit
    # stdlib parsers the write gate uses to check a replaced file (S-026)
    "configparser",
    "tomllib",
    # stdlib: is a provider URL on this machine (B-043)
    "ipaddress",
    "hashlib",
    "argparse",
    "time",
    "shutil",
    "enum",
    "difflib",
    "abc",
    "tempfile",
    "concurrent",
    "math",
    "tokenize",
    "uuid",
    "string",
    "statistics",
    "io",
    "importlib",
    "logging",
    "builtins",
    "copy",
    "base64",
    "hmac",
    "platform",
    "urllib",
    "sqlite3",
    "textwrap",
    "functools",
    "itertools",
    "contextlib",
    "operator",
    # ALM module_01: deterministic byte-shuffle for the non-triviality
    # check in ``ract.antilazy.holdout`` and deterministic sampling in
    # ``ract.antilazy.mutation``. Both use ``random.Random(seed)`` so
    # the perturbation and the per-file cap are reproducible.
    "random",
    # ALM module_01 second-pass fix (finding 1): ``ract.core.predicate``
    # scopes a predicate-id redaction flag via ``contextvars.ContextVar``
    # so held-out predicate ids do not leak into ``predicate.evaluated``
    # trace events. Stdlib.
    "contextvars",
    # The loop decodes its test command's output (UTF-16 by mark, else
    # UTF-8, else the locale's code page): ``codecs`` and ``locale``. Stdlib.
    "codecs",
    "locale",
    # security substrate (module_03) — small stdlib deps used by the
    # OS-enforced sandbox backends
    "fnmatch",
    "shlex",
    # tree_snapshot: the runs whose first loop iteration was snapshotted,
    # held weakly so a finished run is forgotten. Stdlib.
    "weakref",
    # module_06: Rootknot.signature deprecation alias emits a
    # ``DeprecationWarning`` via stdlib ``warnings``; provenance.py
    # emits the same at RK-3-skipped-for-v1 sites. Both stdlib.
    "warnings",
    # v0.5 memory-discipline module_02: symbol_index uses stdlib
    # ``types`` for the read-only-mapping proxy.
    "types",
    # v0.5 memory-discipline module_02 (ADR-0032): symbol-index parsers
    # depend on tree-sitter core + per-language grammar packages; the
    # walker uses pathspec for gitignore parity; the watcher uses
    # watchdog observers/events. All four are runtime deps declared in
    # pyproject.toml [project].dependencies (with pinned upper bounds).
    "tree_sitter",
    "tree_sitter_python",
    "tree_sitter_typescript",
    "tree_sitter_rust",
    "tree_sitter_go",
    "pathspec",
    "watchdog",
    # v0.5 memory-discipline module_03 (ADR-0033): graph-index LSP
    # wrapper depends on multilspy; import is lazy inside
    # ``ract.memory.lsp._load_multilspy`` so callers who only want
    # the fallback path do not pay the import cost. Runtime dep in
    # pyproject.toml.
    "multilspy",
    # v0.5 memory-discipline module_04 (ADR-0034): semantic index
    # depends on lancedb + pyarrow for the vector store (both
    # runtime deps in pyproject.toml). sentence_transformers is an
    # OPTIONAL extra (``embedding``) and is imported lazily inside
    # ``ract.memory.embedding._SentenceTransformerBase._ensure_loaded``;
    # offline / CI runs use SyntheticHashEmbedding and never touch
    # it. All three roots are allowlisted here because the AST scan
    # sees the lazy imports regardless of runtime execution.
    "lancedb",
    "pyarrow",
    "sentence_transformers",
    # stdlib helpers first surfaced by module_04 that were not
    # previously imported anywhere under src/ract: ``struct`` for
    # the synthetic-hash embedder's byte-to-float unpack, ``math``
    # for norms + tanh compression, ``types`` already listed under
    # module_02.
    "struct",
    # v0.5.1 external-review response (module_03): RFC 8785 JCS
    # serialiser at ``src/ract/canonical.py`` normalises strings with
    # NFC via stdlib ``unicodedata``. Stdlib, no runtime dep.
    "unicodedata",
    # v0.5.1 external-review response (modules 01/04/06/07): the
    # cross-platform exclusive-lock helpers in ``assumptions_wal.py``,
    # ``suite_chain.py``, ``workspace_digest.py``, ``manifest_ledger.py``,
    # and ``loop_controller._resolve_or_mint_run_id`` use
    # ``msvcrt.locking`` on Windows and ``fcntl.flock`` on POSIX.
    # Both are stdlib platform-conditional imports.
    "msvcrt",
    "fcntl",
    # Policy hooks (``ract.hook_system._drop_typed_ahead``): keys typed before
    # a policy question are dropped with ``termios.tcflush`` on POSIX
    # (``msvcrt`` on Windows). Stdlib, platform-conditional.
    "termios",
    # Interactive session (``ract.repl``): stdlib ``readline`` gives line
    # editing, history and tab completion where the platform has it. The
    # import is optional and falls back to plain ``input()``.
    "readline",
    # v0.5.1 external-review response (module_06): the ambient-run_id
    # mint path in ``core/workspace_digest.py`` and the operator-key
    # HMAC path in ``core/intent_recompile.py`` use stdlib ``secrets``
    # for cryptographic-quality byte generation.
    "secrets",
    # v0.5.1 external-review response (module_05): process-group
    # tree-kill in ``executor/process_group.py`` uses stdlib ``signal``
    # for SIGTERM/SIGKILL and stdlib ``ctypes`` for the Windows Job
    # Object API surface (CreateJobObject, TerminateJobObject).
    "signal",
    "ctypes",
    # B-093: ``ract -p`` polls piped stdin without a reader thread: stdlib
    # ``select`` on POSIX (Windows uses ``ctypes`` PeekNamedPipe) and stdlib
    # ``stat`` to tell a pipe from a regular file.
    "select",
    "stat",
    # v0.5.1 external-review response (module_08): polyglot G5/G6 via
    # tree-sitter loads three additional grammar packages beyond the
    # memory-discipline module_02 set. All three are optional-dep
    # ``[polyglot]`` group members in pyproject.toml; imports live
    # inside ``ract.parsers.tree_sitter_backend._load_grammar`` and
    # are gated by ``tree_sitter_available()`` probes at call sites.
    "tree_sitter_javascript",
}


def test_provenance_doc_exists() -> None:
    assert PROVENANCE_DOC.is_file(), f"Public provenance doc missing: {PROVENANCE_DOC}"


def test_provenance_doc_is_concise() -> None:
    # v0.5.1 wiring completion module_01 raised the cap 800 -> 1000
    # to accommodate the new sidecar/v4 row + backward-read note +
    # Historical Manifest Ledger cross-reference. v0.5.2 hardening
    # module_01 raised 1000 -> 1300 to document the three new
    # signature-hardening surfaces (known-schema allowlist, v4-label
    # gate, min-schema policy) with the operator-visible CLI
    # examples they require to be actionable. v0.5.2 hardening
    # module_06 raised 1300 -> 1500 for the two additional
    # load-bearing surfaces the module ships: the read-boundary
    # RootknotUnknownSidecarFormat refusal (module_01 Q3 fold) +
    # the ambient run_id boundary regex documenting
    # RunIdFormatError (module_04 C-6 fold). Both sections carry
    # exception name + rationale + regression-test pointer per the
    # doc's existing pattern. The doc remains "commands + source
    # symbols rather than prose" per its own intent; the added
    # lines are load-bearing pointers, not prose.
    text = PROVENANCE_DOC.read_text(encoding="utf-8")
    word_count = len(text.split())
    assert word_count <= 1500, f"PROVENANCE.md is {word_count} words; limit is 1500"


@pytest.mark.parametrize(
    "phrase",
    [
        "Rootknot",
        "ed25519",
        "PROVENANCE_FAILURE",
        "independent",
        "verify_workspace",
        "RK-1",
        "RK-2",
        # module_03 (v0.4.1 intent-fidelity Second Pass Q2): the public
        # attestation surface must name the v0.4 extended attestations so
        # readers do not conclude Rootknots stop at the v0.2/v0.3 shape.
        "RK-3",
        "AL-1",
        "environment_signature",
        "antilazy_signature",
    ],
)
def test_provenance_doc_names_real_symbols(phrase: str) -> None:
    text = PROVENANCE_DOC.read_text(encoding="utf-8")
    assert phrase in text, (
        f"PROVENANCE.md must reference '{phrase}' so every claim is grounded "
        "in a real symbol or invariant."
    )


def test_no_forbidden_imports_in_source() -> None:
    """No src/ract module may import from a private/internal/undeclared root.

    The independence claim in PROVENANCE.md is only true if the source does
    not reach into a private package. This scans every ``.py`` file under
    ``src/ract`` via AST (not regex) and fails on any import root not in
    ALLOWED_IMPORT_ROOTS.
    """
    forbidden: list[tuple[Path, str]] = []
    for path in SRC_DIR.rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            forbidden.append((path, f"<unparseable: {exc}>"))
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root not in ALLOWED_IMPORT_ROOTS:
                        forbidden.append((path, alias.name))
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    root = node.module.split(".")[0]
                    if root not in ALLOWED_IMPORT_ROOTS:
                        forbidden.append((path, node.module))
    assert not forbidden, (
        "Forbidden imports found in src/ract (not in ALLOWED_IMPORT_ROOTS); "
        "either add a declared dependency to pyproject.toml and this allowlist, "
        "or remove the import: " + ", ".join(f"{p}:{m}" for p, m in forbidden)
    )


# RACT v0.7.0 - Evidence and Replay
