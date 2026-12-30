"""Parse a repository file in a child process with a hard time limit.

A tracked file is hostile input, and a parser's running time is part of that input: one
``tomllib.loads`` of a crafted ``pyproject.toml`` can run for an hour, and a deadline checked
between files cannot interrupt it. Every parse of a repository file made by the ship gates goes
through :func:`parse`, which runs the parser in a separate Python process and kills it when the
limit passes. A file whose parse is killed, fails or answers in a shape that is not expected is
reported by :class:`Unparsed`; the caller counts it as unread, never as passed.

Run as a script, this file is the child. The child imports only the standard library and
``yaml``, reads the text on standard input and writes one JSON object on standard output. It is
started with ``-I`` (isolated mode), so neither the current folder, the script's folder nor any
``PYTHON*`` variable can change what it imports.
"""

from __future__ import annotations

import functools
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

PARSE_SECONDS = 5.0
"""The limit for one parse. An honest manifest or workflow file parses in milliseconds."""

CONFIG_PARSE_SECONDS = 30.0
"""The wait for a repository ``ract.yaml`` parse. The child's processing time cannot be read on every
platform, so this is a wall-clock wait, long enough for a heavily loaded machine; a parse that passes it
is stopped and the repository loads none of its extensions."""

KINDS = (
    "toml",
    "json",
    "json-definition",
    "yaml",
    "yaml-config",
    "yaml-definition",
    "workflow-uses",
)


class Unparsed(Exception):
    """The file could not be parsed within the limit, or not at all; the reason is printable."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def parse(kind: str, text: str, *, seconds: float = PARSE_SECONDS) -> Any:
    """Parse ``text`` as ``kind`` in a child process; raise :class:`Unparsed` on any failure.

    ``toml``, ``json`` and ``yaml`` return the parsed data (TOML dates come back as strings;
    YAML aliases are refused by the workflow walker, and ``yaml`` here is one ``safe_load`` of
    a size-capped read).
    ``yaml-config`` is the same load for a repository's config: anchors are
    allowed, and a file whose aliases would expand far past what its text
    could hold is refused before anything is built from it.
    ``yaml-definition`` is ``yaml-config`` that also refuses a key given twice
    in one mapping (a verifier adapter definition).
    ``json-definition`` is ``json`` that also refuses a key given twice in
    one object (an editor's MCP file read by ``ract mcp import``).
    ``workflow-uses`` returns ``[[value, line], ...]``, every ``uses`` key with a scalar value,
    sorted by line; a file that uses YAML aliases is refused (aliases are not followed).
    """
    return _run_child(kind, text, seconds)["data"]


def parse_with_scalars(
    kind: str, text: str, *, seconds: float = PARSE_SECONDS
) -> tuple[Any, list[dict[str, Any]]]:
    """``parse`` of a YAML config, with how each second-level scalar was written.

    Each entry is ``{"path": [key, key], "style": "", "raw": ..., "line": n}``
    for a scalar value under a mapping under the root mapping: its quoting
    style ("" for plain), the text it was written as (tags and anchors
    included, at most 64 characters) and its line. A key's own quoting does
    not matter (``path`` holds the key values). Only ``yaml-config`` and
    ``yaml-definition`` give scalars.
    """
    if kind not in ("yaml-config", "yaml-definition"):
        raise ValueError(f"no scalars for parse kind: {kind}")
    answer = _run_child(kind, text, seconds, scalars=True)
    scalars = answer.get("scalars")
    if not isinstance(scalars, list):
        raise Unparsed("the parser's answer could not be read")
    return answer["data"], scalars


def _run_child(
    kind: str, text: str, seconds: float, *, scalars: bool = False
) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"unknown parse kind: {kind}")
    if seconds <= 0:
        raise Unparsed("no time left to parse")
    argv = [sys.executable, "-I", str(Path(__file__).resolve()), kind]
    if scalars:
        argv.append("scalars")
    try:
        done = subprocess.run(  # noqa: S603 -- fixed argv: this interpreter, isolated, this file
            argv,
            input=text.encode("utf-8", "surrogatepass"),
            capture_output=True,
            timeout=seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        # subprocess.run kills the child before it raises: nothing is left running.
        raise Unparsed(f"the parse ran past {seconds:g} s and was stopped") from None
    except OSError as exc:
        raise Unparsed(f"the parser could not start: {type(exc).__name__}") from None
    if done.returncode != 0:
        raise Unparsed(f"the parser stopped with code {done.returncode}")
    try:
        answer = json.loads(done.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Unparsed("the parser's answer could not be read") from None
    if not isinstance(answer, dict):
        raise Unparsed("the parser's answer could not be read")
    if "error" in answer:
        raise Unparsed(str(answer["error"])[:200])
    if "data" not in answer:
        raise Unparsed("the parser's answer could not be read")
    return answer


# ---- the child ------------------------------------------------------------------------------


def _workflow_uses(text: str) -> list[list[Any]]:
    import yaml

    found: list[list[Any]] = []
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    stack = [root] if root is not None else []
    seen: set[int] = set()
    budget = (
        len(text) + 16
    )  # a file holds no more nodes than characters, without aliases
    while stack:
        node = stack.pop()
        if id(node) in seen:
            # An alias reaches a node twice: aliases are not followed (a nested-alias file
            # would otherwise take exponential time).
            raise ValueError("aliases are not followed")
        seen.add(id(node))
        if len(seen) > budget:
            raise ValueError("more nodes than the file can hold without aliases")
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if (
                    isinstance(key, yaml.ScalarNode)
                    and key.value == "uses"
                    and isinstance(value, yaml.ScalarNode)
                ):
                    found.append([str(value.value), key.start_mark.line + 1])
                stack.append(value)
        elif isinstance(node, yaml.SequenceNode):
            stack.extend(node.value)
    return sorted(found, key=lambda item: int(item[1]))


# How many nodes a config may expand to, per character of its text. An
# anchor used a few times stays far below it; nested aliases that multiply
# (a file a few hundred bytes long that expands to millions of nodes) do not.
_EXPANSION_PER_CHAR = 4


class DuplicateKey(ValueError):
    """A mapping gives one key twice; the message names the key and its line."""


@functools.cache
def _config_errors() -> Any:
    """``ract.config_errors``, read from its file beside this one.

    The child is this file run alone with ``-I``: it cannot import ``ract``
    (an installed RACT of another version would answer instead). That file
    imports only the standard library and ``yaml``, so loading it by its path
    keeps the child's imports to those, with one loader and one wording of a
    YAML problem for both sides.
    """
    if __package__:
        from ract import config_errors

        return config_errors
    import importlib.util

    path = Path(__file__).resolve().with_name("config_errors.py")
    spec = importlib.util.spec_from_file_location("_ract_config_errors", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def unique_key_loader() -> Any:
    """``yaml.SafeLoader`` that refuses a key given twice in one mapping.

    ``safe_load`` keeps the last value silently, so a reader of the file
    could see one value while the loader used another.
    """
    import yaml

    safe_loader = _config_errors().safe_loader

    class UniqueKeys(safe_loader()):  # type: ignore[misc]
        def construct_mapping(self, node: Any, deep: bool = False) -> Any:
            seen: set[str] = set()
            for key, _value in node.value:
                if isinstance(key, yaml.ScalarNode):
                    if key.value in seen:
                        raise DuplicateKey(
                            f"line {key.start_mark.line + 1}: key "
                            f"{str(key.value)[:64]!r} appears twice"
                        )
                    seen.add(key.value)
            return super().construct_mapping(node, deep=deep)

    return UniqueKeys


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """One JSON object; a key given twice is refused, as ``json.loads`` keeps the last."""
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise DuplicateKey(f"key {key[:64]!r} appears twice")
        seen[key] = value
    return seen


def _second_level_scalars(root: Any, text: str) -> list[dict[str, Any]]:
    """How each scalar under a mapping under the root mapping was written."""
    import yaml

    found: list[dict[str, Any]] = []
    if not isinstance(root, yaml.MappingNode):
        return found
    for key, value in root.value:
        if not (
            isinstance(key, yaml.ScalarNode) and isinstance(value, yaml.MappingNode)
        ):
            continue
        for inner_key, inner in value.value:
            if isinstance(inner_key, yaml.ScalarNode) and isinstance(
                inner, yaml.ScalarNode
            ):
                raw = text[inner.start_mark.index : inner.end_mark.index]
                found.append(
                    {
                        "path": [str(key.value), str(inner_key.value)],
                        "style": inner.style or "",
                        "raw": raw[:64],
                        "line": inner.start_mark.line + 1,
                    }
                )
    return found


def _yaml_config(
    text: str, loader_class: Any = None, scalars: list[dict[str, Any]] | None = None
) -> Any:
    """One YAML document. Anchors are allowed; an expansion past the budget is refused.

    The size each node would have once every alias is expanded is counted
    over the composed graph, each node once, so the count itself is fast
    even for a file built to explode. A file whose expanded size passes
    ``_EXPANSION_PER_CHAR`` nodes per character, or whose aliases loop
    back on themselves, is refused with "aliases are not followed".
    """

    safe_loader = _config_errors().safe_loader

    loader = (loader_class or safe_loader())(text)
    try:
        root = loader.get_single_node()
        if root is None:
            return None
        budget = _EXPANSION_PER_CHAR * len(text) + 64
        size: dict[int, int] = {}
        open_nodes: set[int] = set()
        stack: list[tuple[Any, bool]] = [(root, False)]
        while stack:
            node, children_done = stack.pop()
            key = id(node)
            if children_done:
                open_nodes.discard(key)
                total = 1 + sum(size[id(child)] for child in _children(node))
                if total > budget:
                    raise ValueError("aliases are not followed")
                size[key] = total
                continue
            if key in size:
                continue
            if key in open_nodes:
                raise ValueError("aliases are not followed")  # a loop
            open_nodes.add(key)
            stack.append((node, True))
            for child in _children(node):
                if id(child) not in size:
                    stack.append((child, False))
        if scalars is not None:
            scalars.extend(_second_level_scalars(root, text))
        return loader.construct_document(root)
    finally:
        loader.dispose()


def _children(node: Any) -> list[Any]:
    import yaml

    if isinstance(node, yaml.MappingNode):
        return [part for pair in node.value for part in pair]
    if isinstance(node, yaml.SequenceNode):
        return list(node.value)
    return []


def _child(kind: str, text: str, with_scalars: bool = False) -> dict[str, Any]:
    try:
        if kind == "toml":
            import tomllib

            return {"data": tomllib.loads(text)}
        if kind == "json":
            return {"data": json.loads(text)}
        if kind == "json-definition":
            return {"data": json.loads(text, object_pairs_hook=_unique_object)}
        if kind == "yaml":
            import yaml

            return {"data": _config_errors().load_yaml(text)}
        if kind in ("yaml-config", "yaml-definition"):
            import yaml

            loader_class = unique_key_loader() if kind == "yaml-definition" else None
            try:
                if with_scalars:
                    found: list[dict[str, Any]] = []
                    data = _yaml_config(text, loader_class, found)
                    return {"data": data, "scalars": found}
                return {"data": _yaml_config(text, loader_class)}
            except yaml.MarkedYAMLError as exc:
                # The line, column and the kind of problem, never text from the file.
                return {"error": _config_errors().yaml_problem(exc)}
        if kind == "workflow-uses":
            return {"data": _workflow_uses(text)}
        return {"error": f"unknown parse kind: {kind}"}
    except DuplicateKey as exc:
        return {"error": str(exc)}
    except ValueError as exc:
        # The two refusals of the walker are worded for the operator; parser errors by name.
        if str(exc) in (
            "aliases are not followed",
            "more nodes than the file can hold without aliases",
        ):
            return {"error": str(exc)}
        return {"error": f"not readable: {type(exc).__name__}"}
    except Exception as exc:  # noqa: BLE001 -- any parser failure is an answer, never a crash
        return {"error": f"not readable: {type(exc).__name__}"}


def _main() -> int:
    kind = sys.argv[1] if len(sys.argv) > 1 else ""
    text = sys.stdin.buffer.read().decode("utf-8", "surrogatepass")
    answer = _child(kind, text, len(sys.argv) > 2 and sys.argv[2] == "scalars")
    sys.stdout.write(json.dumps(answer, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
