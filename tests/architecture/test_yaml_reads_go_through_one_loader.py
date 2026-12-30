"""Every YAML read in ``src/ract`` goes through ``config_errors.load_yaml``.

``yaml.safe_load`` lets a tagged value's own converter error through
(``api_key: !!int <text>`` raises a ``ValueError`` that quotes the text), past
every ``except yaml.YAMLError``. RACT's loader turns that into a YAML error with
no value in it, so a new direct read would reopen the hole.

The check resolves names, not spellings: ``import yaml as y``, ``from yaml
import safe_load as s``, a star import, ``getattr(yaml, ...)``, an import of
``yaml`` by name, a loader class called directly, and any use of ``ruamel``
are all found.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import ract

SRC = Path(ract.__file__).resolve().parent
LOADER = SRC / "config_errors.py"
READS = {
    "safe_load",
    "safe_load_all",
    "load",
    "load_all",
    "full_load",
    "full_load_all",
    "unsafe_load",
    "unsafe_load_all",
    "compose",
    "compose_all",
    "parse",
    "scan",
}
LOADER_CLASSES = {
    "BaseLoader",
    "SafeLoader",
    "FullLoader",
    "Loader",
    "UnsafeLoader",
    "CBaseLoader",
    "CSafeLoader",
    "CFullLoader",
    "CLoader",
    "CUnsafeLoader",
}
# Reviewed reads: the ship manifest's strict loader and the duplicate-key
# loader are built on config_errors.safe_loader (tested below); the two
# compose calls only parse, and their callers catch every error.
REVIEWED = [
    "bounded_parse.py yaml.compose",
    "policy/grant.py yaml.compose",
    "ship_manifest.py yaml.load_all",
    "verifier_adapters.py yaml.load",
]


def _direct_reads(path: Path, root: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    where = path.relative_to(root).as_posix()
    modules: set[str] = set()  # names bound to the yaml module
    functions: dict[str, str] = {}  # local name -> the yaml name it is
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "yaml":
                    modules.add(alias.asname or "yaml")
                elif alias.name.split(".")[0] == "ruamel":
                    found.append(f"{where} import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            if top == "ruamel":
                found.append(f"{where} from {node.module}")
            elif node.module == "yaml":
                for alias in node.names:
                    if alias.name == "*":
                        found.append(f"{where} from yaml import *")
                    elif alias.name in READS | LOADER_CLASSES:
                        functions[alias.asname or alias.name] = alias.name
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in modules
            and func.attr in READS | LOADER_CLASSES
        ):
            found.append(f"{where} yaml.{func.attr}")
        elif isinstance(func, ast.Name) and func.id in functions:
            found.append(f"{where} yaml.{functions[func.id]}")
        elif (
            isinstance(func, ast.Name)
            and func.id == "getattr"
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id in modules
        ):
            found.append(f"{where} getattr(yaml)")
        elif _imports_yaml_by_name(node):
            found.append(f"{where} imports yaml by name")
    return found


def _imports_yaml_by_name(node: ast.Call) -> bool:
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return (
        name in ("import_module", "__import__")
        and bool(node.args)
        and isinstance(node.args[0], ast.Constant)
        and str(node.args[0].value).split(".")[0] in ("yaml", "ruamel")
    )


def test_no_module_reads_yaml_past_the_loader() -> None:
    found = sorted(
        hit
        for path in sorted(SRC.rglob("*.py"))
        if path != LOADER
        for hit in _direct_reads(path, SRC)
    )
    assert found == REVIEWED, found


@pytest.mark.parametrize(
    "code, hit",
    [
        ("import yaml\nyaml.safe_load('a')\n", "yaml.safe_load"),
        ("import yaml as y\ny.safe_load('a')\n", "yaml.safe_load"),
        ("from yaml import safe_load\nsafe_load('a')\n", "yaml.safe_load"),
        ("from yaml import safe_load as s\ns('a')\n", "yaml.safe_load"),
        ("from yaml import full_load\nfull_load('a')\n", "yaml.full_load"),
        ("import yaml\nyaml.unsafe_load('a')\n", "yaml.unsafe_load"),
        ("import yaml\nyaml.safe_load_all('a')\n", "yaml.safe_load_all"),
        ("import yaml\nyaml.load('a', Loader=yaml.SafeLoader)\n", "yaml.load"),
        ("import yaml\nyaml.compose('a')\n", "yaml.compose"),
        ("import yaml\nyaml.parse('a')\n", "yaml.parse"),
        ("import yaml\nyaml.scan('a')\n", "yaml.scan"),
        ("import yaml\nyaml.SafeLoader('a').get_single_data()\n", "yaml.SafeLoader"),
        ("from yaml import SafeLoader\nSafeLoader('a')\n", "yaml.SafeLoader"),
        ("import yaml\ngetattr(yaml, 'safe_load')('a')\n", "getattr(yaml)"),
        ("from yaml import *\n", "from yaml import *"),
        ("import importlib\nimportlib.import_module('yaml')\n", "imports yaml by name"),
        ("__import__('yaml')\n", "imports yaml by name"),
        ("from ruamel.yaml import YAML\n", "from ruamel.yaml"),
        ("import ruamel.yaml\n", "import ruamel.yaml"),
        ("def f():\n    import yaml as q\n    return q.load('a')\n", "yaml.load"),
    ],
)
def test_the_check_sees_each_form_of_a_direct_read(
    tmp_path: Path, code: str, hit: str
) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(code, encoding="utf-8")
    assert f"sample.py {hit}" in _direct_reads(sample, tmp_path)


def test_the_check_leaves_the_loader_and_other_names_alone(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "import yaml\nfrom ract.config_errors import load_yaml\n"
        "load_yaml('a')\nyaml.safe_dump({})\nisinstance(1, yaml.YAMLError)\n"
        "json = object()\njson.load = 1\n",
        encoding="utf-8",
    )
    assert _direct_reads(sample, tmp_path) == []


def test_the_reviewed_loaders_are_built_on_the_ract_loader() -> None:
    from ract import ship_manifest
    from ract.bounded_parse import unique_key_loader
    from ract.config_errors import safe_loader

    assert issubclass(unique_key_loader(), safe_loader())
    assert issubclass(ship_manifest._strict_loader(), safe_loader())
