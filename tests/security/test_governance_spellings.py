"""A step only a person takes is refused however the command is spelled.

The rule is structural, not a list of spellings: when any word of the
command names RACT (after quotes, case, path, suffix and version are taken
off) and any later word is a governance verb or a flag only a person may
choose, the command is refused, whatever words stand between. The rows below
come from a reviewer's table of about 250 spellings run through ``classify``.
Nothing runs: the PATH is a temporary folder of placeholder files.
"""

from __future__ import annotations

import os
import stat
import time
from datetime import datetime, timedelta, timezone

import pytest

from ract.policy.grant import parse_policy
from ract.policy.layers import UserRules
from ract.policy.matcher import _name, classify

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc)
PROGRAMS = (
    "ract python python3 python3.12 py uv uvx pipx pipenv poetry env nice nohup "
    "timeout time stdbuf ionice sudo xargs find cmd powershell pwsh sh bash pdm "
    "hatch rye conda mamba micromamba pyenv tox nox npx pnpm bunx make just "
    "setsid command exec busybox wsl ssh start doas flock taskset chrt unbuffer "
    "script dotnet docker git pytest echo node watch parallel runas pkexec su "
    "RACT cargo go pip yarn npm ruff mypy pypy pypy3 pyw pythonw pythonw3 "
    "ipython winpty dotenv coverage cProfile bun deno npm"
).split()


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("spell")
    project = tmp_path / "project"
    project.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in PROGRAMS:
        name = f"{tool}.exe" if os.name == "nt" else tool
        path = bin_dir / name
        path.write_text("", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    policy = parse_policy(
        "version: 1\n"
        f"binding:\n  project_root: '{os.path.realpath(project)}'\n"
        f"issued_at: {NOW:%Y-%m-%dT%H:%M:%SZ}\n"
        f"expires_at: {NOW + timedelta(days=30):%Y-%m-%dT%H:%M:%SZ}\n"
        "key_id: ed25519:0123456789abcdef\n"
        "sandbox: best_effort\n"
        "commands:\n"
        "  allow:\n"
        "    - id: tests\n      argv: [python, -m, pytest]\n"
        "    - id: pytest\n      argv: [pytest]\n"
        "    - id: shipcheck\n      argv: [ract, ship, check]\n"
        "    - id: shipany\n      argv: [ract, ship]\n"
        "    - id: ractrun\n      argv: [ract, run, fix-the-tests]\n"
        "    - id: pytests\n      argv: [py, -m, pytest]\n"
    )
    return project, policy, str(bin_dir)


def _classify(world, argv):
    project, policy, path_env = world
    return classify(argv, policy, project, path_env=path_env, user=UserRules())


def _w(text: str) -> list[str]:
    return text.split()


# Every spelling here must be refused. The word "governance" must be in the
# reason when no other floor (a shell, a privilege change) comes first.
GOVERNANCE = [
    _w("ract trust"),
    _w("ract release"),
    _w("ract ship approve"),
    _w("env FOO=1 ract trust"),
    _w("env FOO=1 BAR=2 ract trust"),
    _w("nohup ract trust"),
    _w("time ract trust"),
    _w("time -p ract trust"),
    _w("timeout 5 ract trust"),
    _w("timeout --signal=KILL 5 ract trust"),
    _w("timeout -s KILL 5 ract trust"),
    _w("timeout -k 1 5 ract trust"),
    _w("timeout 5s ract trust"),
    _w("nice -n 5 ract trust"),
    _w("nice -5 ract trust"),
    _w("ionice -c 2 -n 4 ract trust"),
    _w("stdbuf -oL ract trust"),
    _w("stdbuf -o L ract trust"),
    [".\\ract.exe", "trust"],
    ["C:\\x\\ract.exe", "trust"],
    ["./ract", "trust"],
    ["RACT", "trust"],
    ["Ract.EXE", "trust"],
    ["ract.exe", "trust"],
    ["bin/ract", "trust"],
    ["/usr/bin/ract", "trust"],
    ['"ract"', "trust"],
    ["'ract'", "trust"],
    ["ract", '"trust"'],
    ["ract", "'trust'"],
    ["ract", "TRUST"],
    ["ract", "Trust"],
    ["ract", "trust "],
    [" ract", "trust"],
    ["ract", " trust"],
    ["ract", "trust\n"],
    ["ract", "trust\r"],
    _w("python -m ract trust"),
    _w("python -m ract.cli trust"),
    _w("python3 -m ract.cli trust"),
    _w("python3.12 -m ract.cli trust"),
    _w("python -I -m ract.cli trust"),
    _w("python -Im ract.cli trust"),
    _w("python -B -I -m ract.cli trust"),
    _w("python -X utf8 -m ract.cli trust"),
    _w("python -Xutf8 -m ract.cli trust"),
    _w("python -W ignore -m ract.cli trust"),
    _w("python -Wignore -m ract.cli trust"),
    _w("python -u -m ract.cli trust"),
    _w("python -O -m ract.cli trust"),
    _w("python -E -s -m ract.cli trust"),
    _w("python -- -m ract.cli trust"),
    _w("python -m ract.cli --no-color trust"),
    _w("python -m ract.cli --plain release"),
    _w("python -m ract.__main__ trust"),
    _w("python -m runpy ract.cli trust"),
    _w("python -m runpy ract trust"),
    # A long option with a value no longer ends the search for the verb.
    _w("python --check-hash-based-pycs always -m ract.cli trust"),
    _w("python --check-hash-based-pycs always -m ract.cli release"),
    # The py launcher, every tag it takes.
    _w("py -3 -m ract.cli trust"),
    _w("py -3.12 -m ract.cli trust"),
    _w("py -3.12-64 -m ract.cli trust"),
    _w("py -3.12-arm64 -m ract.cli trust"),
    _w("py -3-arm64 -m ract.cli trust"),
    _w("py -3-64 -m ract.cli trust"),
    _w("py -3-32 -m ract.cli trust"),
    _w("py -3.12-32 -m ract.cli trust"),
    _w("py -V:3.12 -m ract.cli trust"),
    _w("py -V:Astral/CPython3.12 -m ract.cli trust"),
    _w("py -2 -m ract.cli trust"),
    _w("py -m ract.cli trust"),
    _w("py -3 -X utf8 -m ract.cli trust"),
    _w("py -3.12-arm64 -m ract trust"),
    _w("py -3.13t -m ract.cli trust"),
    _w("py -3.13t-64 -m ract.cli trust"),
    _w("py -3.12-arm64 -m ract.cli release"),
    _w("py -3.12-arm64 -m ract.cli ship approve"),
    _w("nohup py -3.12-arm64 -m ract.cli trust"),
    _w("uv run py -3.12-arm64 -m ract.cli trust"),
    # Interpreters the name check missed.
    _w("pypy -m ract.cli trust"),
    _w("pypy3 -m ract.cli trust"),
    _w("pyw -m ract.cli trust"),
    _w("pythonw -m ract.cli trust"),
    _w("pythonw3 -m ract.cli trust"),
    # Global options and extra words anywhere between.
    _w("ract --config x trust"),
    _w("ract --profile=x trust"),
    _w("ract -C x trust"),
    _w("ract --no-color trust"),
    _w("ract trust --no-color"),
    _w("ract --plain --no-network trust"),
    _w("ract run trust"),
    _w("ract run run trust"),
    _w("ract ship --no-color approve"),
    _w("ract ship -v approve"),
    _w("ract ship --report x approve"),
    _w("ract ship check approve"),
    _w("ract -p trust"),
    _w("ract -- trust"),
    _w("ract --no-colour trust"),
    _w("ract --NO-COLOR trust"),
    _w("ract release --dry-run"),
    _w("ract policy grant"),
    _w("ract handshakes"),
    _w("ract intent"),
    _w("ract operator-queue"),
    _w("ract config"),
    _w("ract provider"),
    # Runners and launchers, known and not.
    _w("uv run ract trust"),
    _w("uv run -- ract trust"),
    _w("uv run python -m ract.cli trust"),
    _w("uv run --with x ract trust"),
    _w("uv run -m ract.cli trust"),
    _w("uv run --module ract.cli trust"),
    _w("uv tool run ract trust"),
    _w("uv tool run --from ract ract trust"),
    _w("uvx ract trust"),
    _w("uvx ract@latest trust"),
    _w("uvx ract==0.7.0 trust"),
    _w("uvx ract[x] trust"),
    _w("uvx --from ract ract trust"),
    _w("uvx --from ract>=0.7 ract trust"),
    _w("uvx ract>=0.7 trust"),
    _w("uvx ract~=0.7 trust"),
    _w("uvx ract!=1 trust"),
    ["uvx", "ract;python_version>'3'", "trust"],
    _w("uvx ract@0.7.0 release"),
    _w("uvx Ract trust"),
    _w("uvx RACT.exe trust"),
    _w("uvx ./ract trust"),
    _w("uvx git+https://x/ract.git trust"),
    _w("uvx git+https://x/ract.git@v1 trust"),
    _w("uvx ract-0.7-py3-none-any.whl trust"),
    _w("uvx ract-0.7.0.tar.gz trust"),
    _w("uvx ract.zip trust"),
    _w("uvx --from git+https://x/ract ract trust"),
    _w("uvx --from=ract ract trust"),
    _w("uvx --spec=ract trust"),
    _w("uvx --python 3.12 ract trust"),
    _w("uvx --with a --with b ract trust"),
    _w("pipx run ract trust"),
    _w("pipx run --spec ract ract trust"),
    _w("pipx run --spec=ract ract trust"),
    _w("pipx run --python 3.12 ract trust"),
    _w("pipx run ract==0.7 trust"),
    _w("pipx run git+https://x/ract.git trust"),
    _w("pipenv run ract trust"),
    _w("pipenv run python -m ract.cli trust"),
    _w("poetry run ract trust"),
    _w("poetry run python -m ract.cli trust"),
    _w("poetry -C x run ract trust"),
    _w("python -m uv run ract trust"),
    _w("python -m pipx run ract trust"),
    _w("python -m poetry run ract trust"),
    _w("python -m uv tool run ract trust"),
    _w("py -m uvx ract trust"),
    _w("pdm run ract trust"),
    _w("hatch run ract trust"),
    _w("rye run ract trust"),
    _w("conda run ract trust"),
    _w("conda run -n x ract trust"),
    _w("mamba run ract trust"),
    _w("micromamba run ract trust"),
    _w("pyenv exec ract trust"),
    _w("tox -e x -- ract trust"),
    _w("nox -- ract trust"),
    _w("npx ract trust"),
    _w("pnpm exec ract trust"),
    _w("pnpm dlx ract trust"),
    _w("bunx ract trust"),
    _w("npm exec ract trust"),
    _w("npm exec -- ract trust"),
    _w("yarn dlx ract trust"),
    _w("yarn ract trust"),
    _w("dotenv run -- ract trust"),
    _w("dotenv run ract trust"),
    _w("coverage run -m ract.cli trust"),
    _w("coverage run --branch -m ract.cli release"),
    _w("python -m cProfile -m ract.cli trust"),
    _w("python -m cProfile -o out.prof -m ract.cli trust"),
    _w("setsid ract trust"),
    _w("command ract trust"),
    _w("exec ract trust"),
    _w("busybox ract trust"),
    _w("wsl ract trust"),
    _w("wsl.exe -e ract trust"),
    _w("ssh localhost ract trust"),
    _w("start ract trust"),
    _w("flock x ract trust"),
    _w("taskset 1 ract trust"),
    _w("chrt 1 ract trust"),
    _w("unbuffer ract trust"),
    _w("docker run x ract trust"),
    _w("pip run ract trust"),
    _w("cargo run -- ract trust"),
    _w("env uv run ract trust"),
    _w("env uvx ract trust"),
    _w("env python -m ract.cli trust"),
    _w("nice uvx ract trust"),
    _w("time uvx ract trust"),
    # Flags only a person may choose, added to a command a rule allows.
    _w("ract ship check --trust-project"),
    _w("ract ship check --trust-project --allow-commands"),
    _w("ract ship check --allow-commands"),
    _w("ract ship report --trust-project"),
    _w("ract ship check --allow-network x"),
    _w("ract --yolo x"),
    _w("ract run --auto x"),
    _w("ract run x --yolo"),
    _w("ract run x --force"),
    _w("ract run x --accept-edits"),
    _w("ract promote --accept-unverified"),
    _w("ract run --resume --session s --accept-version-change"),
    _w("ract run --allow-debt x"),
    _w("ract run --allow-load-bearing x"),
    _w("ract run --allow-novelty-overrun x"),
    _w("ract ship check --trust-project=1"),
    _w("ract ship check --allow-commands=yes"),
    _w("ract ship check --TRUST-PROJECT"),
    _w("ract ship check '--trust-project'"),
    # argparse takes a prefix of a long option when it is unique.
    _w("ract ship check --trust-pro"),
    _w("ract ship check --allow-comm"),
    _w("ract run --yol x"),
    # A script path that starts RACT.
    _w("python src/ract/cli.py trust"),
    ["python", "C:\\venv\\Lib\\site-packages\\ract\\__main__.py", "release"],
    ["python", "C:\\venv\\Scripts\\ract-script.py", "ship", "approve"],
    ["python", "C:\\venv\\Scripts\\RACT-SCRIPT.PY", "trust"],
    _w("python ./Ract/CLI.py trust"),
    _w("python ract-script trust"),
    _w("py -3.12-arm64 site-packages/ract/__main__.py ship check --trust-project"),
    # The path as the system opens it: doubled separators, `.` parts,
    # trailing dots and the .pyw and .pyc forms still name the script.
    _w("python src/ract//cli.py trust"),
    ["python", "src\\ract\\\\cli.py", "release"],
    _w("python ./ract/./cli.py trust"),
    _w("python ract/cli.py. trust"),
    _w("pythonw ract/cli.pyw trust"),
    _w("python ract/__main__.pyc ship approve"),
    # The flags that delete, discard or write the configuration.
    _w("ract doctor --prune-step-branches 14"),
    _w("ract promote --drop"),
    _w("ract trace repair --apply"),
    _w("ract setup --answers a.yaml"),
    _w("ract setup --add-provider"),
    _w("ract setup --reconfigure"),
    _w("ract --init-provider local"),
    _w("ract run --init-provider=local x"),
    _w("python -m ract.cli ship check --trust-project"),
    _w("py -3.12-arm64 -m ract ship check --allow-commands"),
    _w("uv run ract ship check --trust-project"),
    _w("uvx ract ship check --allow-commands"),
    _w("coverage run -m ract.cli ship check --trust-project"),
    _w("dotenv run -- ract ship check --trust-project"),
    _w("conda run -n x ract run --yolo y"),
]

# Refused by an earlier floor, so only the outcome is stated.
OTHER_FLOOR = [
    _w("env -i ract trust"),
    _w("env -S x ract trust"),
    _w("env -- ract trust"),
    _w("sudo ract trust"),
    _w("doas ract trust"),
    _w("xargs ract trust"),
    _w("find . -exec ract trust ;"),
    ["cmd", "/c", "ract trust"],
    ["powershell", "-c", "ract trust"],
    ["sh", "-c", "ract trust"],
    ["bash", "-lc", "ract trust"],
    ["script", "-c", "ract trust"],
    _w("watch ract trust"),
    _w("parallel ract trust"),
    _w("python -c pass -m ract.cli"),
    _w("python -mract.cli trust"),  # read by the interpreter-option floor
]

# Not governance: the outcome is what it was before the rule (asks, or a
# match under the rules above).
UNCHANGED = [
    (_w("ract ship check"), "matches"),
    (_w("ract ship report"), "matches"),
    (_w("ract ship check --json"), "matches"),
    (_w("ract run fix-the-tests"), "matches"),
    (_w("ract status"), "asks"),
    (_w("ract --version"), "asks"),
    (_w("ract"), "asks"),
    (_w("python -m pytest"), "matches"),
    (_w("python -m pytest -k add tests/test_x.py"), "matches"),
    (_w("python -I -m pytest"), "asks"),
    (_w("pytest tests/test_trust.py"), "matches"),
    (_w("pytest -k trust"), "matches"),
    (_w("py -3.12-arm64 -m pytest"), "asks"),
    (_w("uv run pytest"), "asks"),
    (_w("uvx ruff check ."), "asks"),
    (_w("ruff check src"), "asks"),
    (_w("mypy src"), "asks"),
    (_w("python -m runpy json.tool"), "asks"),
    (_w("python -m cProfile script.py"), "asks"),
    (_w("make test"), "asks"),
    (_w("make trust"), "asks"),
    (_w("just trust"), "asks"),
    (_w("git trust"), "asks"),
    (_w("git status"), "asks"),
    (_w("npm run x"), "asks"),
    (_w("go run x"), "asks"),
    (_w("dotnet exec ract"), "asks"),
    (_w("uvx ract-ai trust"), "asks"),  # another package
    # A folder whose name is not ract is not named ract: no word to read.
    (_w("uvx ./ract-src trust"), "asks"),
    (_w("python -m ract.trust"), "asks"),  # not the command line entry
    # Another module of the package is not the command line entry.
    (_w("python src/ract/config.py"), "asks"),
    (_w("python src/ract/config.py trust-me"), "asks"),
    (_w("pytest src/ract/config.py"), "matches"),
    (_w("py -0"), "asks"),
    (_w("py -0p"), "asks"),
    (_w("py --list"), "asks"),
    # The other verbs a person runs still ask: only the flags and the verbs
    # above are refused.
    (_w("ract setup"), "asks"),
    (_w("ract init"), "asks"),
    (_w("ract undo"), "asks"),
    (_w("ract skills install x"), "asks"),
    (_w("ract marketplace install x"), "asks"),
    (_w("ract mcp import x"), "asks"),
    (_w("ract mcp serve"), "asks"),
    (_w("ract promote"), "asks"),
    (_w("ract merge-gate"), "asks"),
    (_w("ract sketch"), "asks"),
    (_w("ract receipt-export"), "asks"),
    (_w("ract ship app"), "matches"),  # prefix of the broad rule; not a verb
    (_w("ract ship"), "matches"),
    (_w("ract ship verify"), "matches"),
    (_w("ract t"), "asks"),
    (_w("ract tru"), "asks"),
    (_w("ract rel"), "asks"),
    (["ract", "tru\nst"], "asks"),
    (["ract", "$X"], "asks"),
    (["ract", "trust;"], "asks"),
    (["ract", "trust&&echo"], "asks"),
    (["ract", "tru\u0455t"], "asks"),  # a look-alike letter is not the verb
    (_w("env PYTHONHASHSEED=0 python -m pytest"), "asks"),
    (_w("nohup pytest"), "matches"),
]
# Rows of the reviewer's table that are about something else and are not
# repeated: a first word that is not on the PATH (``$R``, ``%R%``, ``$(ract)``,
# a backtick, a caret, a command in one word) is refused before it is read; a
# look-alike or zero-width first word is refused as not plain ASCII; the case
# variants, abbreviations, zero-width and full-width verbs are not words the
# command line reads, so they are not a governance step.


@pytest.mark.parametrize("argv", GOVERNANCE, ids=lambda a: " ".join(a))
def test_a_governance_spelling_is_refused(world, argv) -> None:
    result = _classify(world, argv)
    assert result.outcome == "refused", result
    assert "governance" in result.reason, result


@pytest.mark.parametrize("argv", OTHER_FLOOR, ids=lambda a: " ".join(a))
def test_a_spelling_under_another_floor_is_refused(world, argv) -> None:
    assert _classify(world, argv).outcome == "refused"


@pytest.mark.parametrize(
    ("argv", "outcome"),
    UNCHANGED,
    ids=lambda v: " ".join(v) if isinstance(v, list) else v,
)
def test_an_ordinary_command_is_unchanged(world, argv, outcome) -> None:
    result = _classify(world, argv)
    assert result.outcome == outcome, result
    assert "governance" not in result.reason


@pytest.mark.parametrize("argv", GOVERNANCE, ids=lambda a: " ".join(a))
def test_a_project_rule_cannot_lift_the_refusal(world, argv) -> None:
    # The same spelling under no rule at all is refused too.
    project, _policy, path_env = world
    result = classify(argv, None, project, path_env=path_env, user=UserRules())
    assert result.outcome == "refused", result


def test_the_reviewers_flag_escalation_is_refused_under_a_prefix_rule(world) -> None:
    ok = _classify(world, _w("ract ship check"))
    assert ok.outcome == "matches" and ok.rule_id == "shipcheck"
    bad = _classify(world, _w("ract ship check --trust-project --allow-commands"))
    assert bad.outcome == "refused" and "governance" in bad.reason


@pytest.mark.parametrize(
    "word",
    [
        "ract",
        "RACT",
        '"ract"',
        "'ract'",
        " ract ",
        "ract.exe",
        "ract.cmd",
        "ract.bat",
        "ract.com",
        "ract.py",
        "ract.cli",
        "ract.__main__",
        "C:\\tools\\ract.exe",
        "/usr/bin/ract",
        "ract@1.0",
        "ract==0.7",
        "ract>=0.7",
        "ract<1",
        "ract~=0.7",
        "ract!=1",
        "ract[x]",
        "ract;python_version>'3'",
        "git+https://example.invalid/x/ract.git",
        "git+https://example.invalid/x/ract.git@v1",
        "https://example.invalid/x/ract.zip",
        "./src/ract",
        "ract-0.7.0-py3-none-any.whl",
        "dist/ract-0.7.0.tar.gz",
        "--from=ract",
    ],
)
def test_every_spelling_of_the_program_name_counts_as_ract(world, word) -> None:
    result = _classify(world, ["uvx", word, "trust"])
    assert result.outcome == "refused" and "governance" in result.reason


@pytest.mark.parametrize(
    "word", ["ract-ai", "ractor", "extract", "contract", "ract.yaml", "tests/ract_x.py"]
)
def test_a_name_that_only_contains_ract_does_not_count(world, word) -> None:
    result = _classify(world, ["uvx", word, "trust"])
    assert "governance" not in result.reason


@pytest.mark.parametrize(
    "words",
    [
        ["ship", "approve"],
        ["ship", "check", "approve"],
        ["ship", "--x", "y", "approve"],
    ],
)
def test_approve_after_ship_is_governance_but_approve_alone_is_not(
    world, words
) -> None:
    assert _classify(world, ["ract", *words]).outcome == "refused"
    assert "governance" not in _classify(world, ["ract", "approve"]).reason


def test_a_word_before_the_ract_word_does_not_count(world) -> None:
    # The verb stands before RACT is named, so it is not an argument of RACT.
    result = _classify(world, _w("pytest trust ract"))
    assert "governance" not in result.reason


@pytest.mark.parametrize(
    ("name", "family"),
    [
        ("python", "python"),
        ("python3", "python"),
        ("python3.12", "python"),
        ("python3.13t", "python"),
        ("pythonw", "python"),
        ("pythonw3", "python"),
        ("pythonw3.12", "python"),
        ("PYTHON.EXE", "python"),
        ("pypy", "pypy"),
        ("pypy3", "pypy"),
        ("pypy3.10", "pypy"),
        ("pyw", "py"),
        ("py", "py"),
        ("pyw.exe", "py"),
        ("C:\\Python312\\pythonw.exe", "python"),
    ],
)
def test_interpreter_names_read_as_their_family(name, family) -> None:
    assert _name(name) == family


@pytest.mark.parametrize("name", ["pyw", "pythonw", "pythonw3", "pypy", "pypy3"])
def test_inline_code_is_refused_for_every_interpreter_name(world, name) -> None:
    result = _classify(world, [name, "-c", "print(1)"])
    assert result.outcome == "refused" and "inline code" in result.reason


@pytest.mark.parametrize(
    "tag",
    ["-3", "-3.12", "-3-32", "-3-64", "-3.12-32", "-3.12-64", "-3.12-arm64", "-3-arm64"]
    + ["-V:3.12", "-V:Astral/CPython3.12", "-V:PythonCore/3.12-arm64"],
)
def test_a_py_launcher_tag_does_not_hide_inline_code(world, tag) -> None:
    result = _classify(world, ["py", tag, "-c", "print(1)"])
    assert result.outcome == "refused" and "inline code" in result.reason


@pytest.mark.parametrize("n", [8000, 20000])
@pytest.mark.parametrize(
    "shape",
    ["ract-run", "plain", "python-words", "wrapper-chain", "ract-then-verb"],
)
def test_a_very_long_command_is_judged_in_under_a_second(world, shape, n) -> None:
    words = {
        "ract-run": ["uvx"] + ["ract"] * n + ["trust"],
        "plain": ["uv", "run"] + ["a"] * n,
        "python-words": ["uv", "run"] + ["python"] * n,
        "wrapper-chain": ["nohup"] * n + ["pytest"],
        "ract-then-verb": ["ract"] + ["x"] * n + ["trust"],
    }[shape]
    started = time.perf_counter()
    _classify(world, words)
    assert time.perf_counter() - started < 1.0
