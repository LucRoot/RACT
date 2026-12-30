"""The wording of a configuration problem: one table for the providers and the exit code (B-194).

LR:: The provider said "api_key in ract.yaml names ${VAR} ..." while the exit
table looked for "api key" with a space, so an unset key variable exited 1
(``internal``) instead of 2 (``config``). The providers, the router and the
config loader build their sentences here, and ``session_turn.exit_code_for``
reads ``PATTERNS``, so a sentence and the pattern that classifies it cannot
drift apart. A test builds every sentence and checks its exit code.
"""

from __future__ import annotations

import contextlib
import re
from typing import Any


def missing_key_variable(variable: str) -> str:
    """``api_key: ${VAR}`` names a variable that is not set."""
    return (
        f"api_key in ract.yaml names ${{{variable}}}, and {variable} is not set in "
        "this environment; nothing was sent"
    )


def config_not_found(path: object) -> str:
    return f"Configuration file not found: {path}"


def config_unparsed(exc: object) -> str:
    """*exc* is a YAML error, or the bounded parse's reason: RACT's own words."""
    reason = exc if isinstance(exc, str) else yaml_problem(exc)
    return f"Failed to parse config: {reason}"


# The problem of a value a tag could not convert (``!!int`` on text): PyYAML
# raises the converter's own ValueError, with the value in its words.
TAG_VALUE_PROBLEM = "could not convert the value for its tag"

# What the parser found, in fixed words. PyYAML's own problem text quotes what
# it read (an alias name, a tag, a character), and a key written as `*...` or
# `!...` is read as one, so that text is never printed: only the kind of problem
# is matched, by the start of the parser's words, and its sentence printed.
_YAML_PROBLEMS: tuple[tuple[str, str], ...] = (
    (
        "found unexpected end of stream",
        "the file ends inside a value (an open quote or bracket)",
    ),
    (
        "mapping values are not allowed here",
        "a colon where no key can start (a missing quote, or the indentation)",
    ),
    ("could not find expected ':'", "a key with no colon after it"),
    ("expected <block end>", "the indentation does not line up"),
    ("expected ',' or ']'", "a list in brackets that is not closed"),
    ("expected ',' or '}'", "a mapping in braces that is not closed"),
    (
        "found character",
        "a character that cannot start a value (a tab, or a reserved character)",
    ),
    ("found undefined alias", "an alias (a value starting with *) with no anchor"),
    ("found undefined tag handle", "a tag handle that is not defined"),
    (
        "could not determine a constructor for the tag",
        "a tag (a value starting with !) that is not read",
    ),
    ("second occurrence", "an anchor given twice"),
    (
        "expected alphabetic or numeric character",
        "an anchor, alias or tag with no name after its sign",
    ),
    ("found duplicate key", "a key given twice"),
    ("found unknown escape character", "an unknown escape in a double-quoted value"),
    ("but found another document", "more than one document"),
    ("expected escape sequence of", "a bad escape in a double-quoted value"),
    (
        "found incompatible YAML document",
        "a %YAML directive of a version that is not read",
    ),
    ("found unexpected document separator", "a document separator inside a value"),
    (
        "expected a mapping for merging",
        "a merge (<<) of something that is not a mapping",
    ),
    (
        "expected a mapping or list of mappings for merging",
        "a merge (<<) of something that is not a mapping",
    ),
    ("found unhashable key", "a key that is a list or a mapping"),
    (
        "expected a comment or a line break",
        "text after a value where only a comment can be",
    ),
    ("expected the node content", "a value that is missing"),
    ("unacceptable character", "a character YAML does not allow"),
    (TAG_VALUE_PROBLEM, "a value its tag cannot convert (such as !!int on text)"),
)
UNKNOWN_YAML_PROBLEM = "a YAML syntax problem"


def yaml_problem(exc: object) -> str:
    """A YAML error as its line, column and kind of problem, never text from the file (B-202).

    LR:: ``str()`` of a YAML error quotes the offending source line, and its
    ``problem`` quotes what the parser read there (an alias name, a tag), so a
    key on the broken line was printed with either. A marked error is shown as
    ``line L, column C: <fixed sentence>``; an error of any other kind (a value
    a tag could not convert raises ``ValueError`` with the value in it) is
    named by its class alone.
    """
    problem = getattr(exc, "problem", None)
    if not isinstance(problem, str):
        return f"not readable ({type(exc).__name__})"
    kind = getattr(exc, "ract_kind", None) or _problem_kind(problem)
    mark = getattr(exc, "problem_mark", None)
    if mark is None:
        return kind
    words = f"line {mark.line + 1}, column {mark.column + 1}: {kind}"
    # Where the value or block the parser was reading began (an open quote's
    # own line), by its place only: the context's words are not printed.
    began = getattr(exc, "context_mark", None)
    if began is not None and (began.line, began.column) != (mark.line, mark.column):
        words += f" (it began at line {began.line + 1}, column {began.column + 1})"
    return words


_SAFE_LOADER: Any = None


def safe_loader() -> Any:
    """``yaml.SafeLoader`` whose failed tag conversions are YAML errors with no value.

    LR:: ``api_key: !!int <text>`` makes PyYAML call ``int(<text>)``, and the
    ``ValueError`` it raises quotes the text, past every ``except
    yaml.YAMLError``. This loader raises a ``ConstructorError`` instead (also a
    ``ValueError``, for the places that catch that), marked at the value, with
    a fixed problem. A mapping's own errors (a key given twice) pass unchanged.
    """
    global _SAFE_LOADER
    if _SAFE_LOADER is None:
        import yaml

        class TagValueError(yaml.constructor.ConstructorError, ValueError):
            """A tagged value its converter refused."""

        class SafeLoader(yaml.SafeLoader):
            # A marked error's str() (and so any traceback of it) quotes the
            # file's line from the mark's buffer: each error leaves this loader
            # with that text taken out of its marks, place kept.
            def get_single_data(self) -> Any:
                with _marks_blanked():
                    return super().get_single_data()

            def check_data(self) -> bool:
                with _marks_blanked():
                    return bool(super().check_data())

            def get_data(self) -> Any:
                with _marks_blanked():
                    return super().get_data()

            def construct_object(self, node: Any, deep: bool = False) -> Any:
                try:
                    return super().construct_object(node, deep=deep)
                except yaml.YAMLError:
                    raise
                except (
                    ValueError,
                    TypeError,
                    OverflowError,
                    KeyError,  # !!bool <text>: PyYAML looks the text up
                    IndexError,
                    AttributeError,  # !!timestamp <text>
                ):
                    if not isinstance(node, yaml.ScalarNode):
                        raise
                    raise TagValueError(
                        None, None, TAG_VALUE_PROBLEM, node.start_mark
                    ) from None

        _SAFE_LOADER = SafeLoader
    return _SAFE_LOADER


def yaml_error_in(exc: BaseException) -> Any:
    """The YAML error *exc* is or was raised from (its cause or context), or None."""
    try:
        import yaml
    except ImportError:
        return None
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, yaml.YAMLError):
            return current
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None


def _problem_kind(problem: str) -> str:
    return next(
        (words for start, words in _YAML_PROBLEMS if problem.startswith(start)),
        UNKNOWN_YAML_PROBLEM,
    )


@contextlib.contextmanager
def _marks_blanked() -> Any:
    """Re-raise a marked YAML error that holds no text from the file.

    Its ``str()`` (and so a traceback of it) prints the marks' line from their
    buffer, the problem words (an alias or tag name) and the context words (an
    anchor name). The places stay; the problem becomes its fixed sentence.
    """
    import yaml

    try:
        yield
    except yaml.MarkedYAMLError as exc:
        if isinstance(exc.problem, str) and not getattr(exc, "ract_kind", None):
            exc.ract_kind = _problem_kind(exc.problem)  # type: ignore[attr-defined]
            exc.problem = exc.ract_kind  # type: ignore[attr-defined]
        exc.context = None
        exc.note = None
        for mark in (exc.problem_mark, exc.context_mark):
            if mark is not None:
                mark.buffer = None
                mark.pointer = 0
        raise


def load_yaml(stream: Any) -> Any:
    """``yaml.safe_load`` through :func:`safe_loader`; the one YAML reader in RACT."""
    import yaml

    return yaml.load(stream, Loader=safe_loader())  # noqa: S506 -- a SafeLoader


def load_yaml_all(stream: Any) -> Any:
    """``yaml.safe_load_all`` through :func:`safe_loader`."""
    import yaml

    return yaml.load_all(stream, Loader=safe_loader())  # noqa: S506 -- a SafeLoader


class ConfigValueError(ValueError):
    """A ract.yaml value RACT cannot use, named by its field, never its value."""


def config_number(value: Any, field: str, *, whole: bool = False) -> Any:
    """*value* as a number (an int when *whole*), or :class:`ConfigValueError`.

    Python's own conversion errors quote the value, and a key pasted into a
    number field would be shown; this names only the field and the kind.
    """
    if not isinstance(value, bool):
        try:
            return int(value) if whole else float(value)
        except (TypeError, ValueError, OverflowError):
            pass
    kind = "a whole number" if whole else "a number"
    raise ConfigValueError(f"the ract.yaml field '{field}' must be {kind}") from None


def slot_not_configured(name: str) -> str:
    return f"Provider slot '{name}' is not configured."


def unknown_adapter(name: object, known: Any = ()) -> str:
    """The adapter field names no adapter. Its value is not printed: a key
    pasted into the wrong field would be shown. The nearest known name is."""
    import difflib

    names = sorted(str(k) for k in known)
    words = "Unknown provider adapter: the adapter field names no known adapter"
    if names:
        words += f" (known: {', '.join(names)})"
    near = difflib.get_close_matches(name, names, n=1) if isinstance(name, str) else []
    if near:
        words += f"; did you mean {near[0]}?"
    return words


def slot_misconfigured(name: str, exc: object, config: Any = None) -> str:
    """A slot whose settings could not be used, never with a value from them.

    RACT's own refusals (:class:`ConfigValueError`) are fixed words naming the
    field, and are printed. Any other error's text may quote a value (Python's
    conversion errors do, cut at 200 characters, with a mapping's keys, bytes
    and short text), so it is never printed: the field whose value the text
    holds is named when one is found, else only the error's class.
    """
    head = f"Provider slot '{name}' is misconfigured: "
    if isinstance(exc, ConfigValueError):
        return head + str(exc)
    text = str(exc)
    kind = type(exc).__name__
    if isinstance(config, dict):
        for field, value in config.items():
            if _quotes_value(text, value):
                return (
                    f"{head}the field '{field}' holds a value of the wrong type or "
                    f"form ({kind})"
                )
    return f"{head}a setting has a value of the wrong type or form ({kind})"


def _quotes_value(text: str, value: Any) -> bool:
    """True when *text* holds *value*: any key, item or scalar inside it."""
    if isinstance(value, dict):
        return any(
            _quotes_value(text, k) or _quotes_value(text, v) for k, v in value.items()
        )
    if isinstance(value, (list, tuple, set)):
        return any(_quotes_value(text, v) for v in value)
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if value is None or isinstance(value, bool):
        return False
    words = str(value)
    if not words.strip():
        return False
    # repr's own escaping, and Python cutting a long value at 200 characters.
    forms = {words, repr(words)[1:-1], words[:150], repr(words)[1:151]}
    return any(form and form in text for form in forms)


NO_PROVIDERS = "No providers are configured."

# A run asked for git mode (`--mode git`, the session's /set task git) in a
# project that cannot commit what it writes. Said before the run starts.
GIT_MODE_NOT_ENABLED = (
    "Git mode is not enabled: add `git_mode: true` to ract.yaml, then "
    "RACT stages and commits what a run produced."
)
GIT_MODE_NOT_TRUE = (
    "Git mode is not enabled: `git_mode` must be true (unquoted) in "
    "ract.yaml; nothing was run."
)
GIT_MODE_NOT_TOP = (
    "Git mode needs this project folder to be the top of a git repository; "
    "nothing was run."
)


def git_mode_unchecked(reason: str) -> str:
    """Git itself could not say where the repository is (*reason* is RACT's words)."""
    return f"Git mode could not check the repository: {reason}; nothing was run."


# Every sentence above, and the server's own answer to a wrong key, is a
# configuration problem: exit 2, error kind ``config``.
PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"Configuration file not found", re.I),
    re.compile(r"Failed to parse config", re.I),
    re.compile(r"\bapi[_ ]key\b", re.I),
    re.compile(r"is not set in this environment", re.I),
    re.compile(r"Provider slot '[^']*' is (?:not configured|misconfigured)", re.I),
    re.compile(r"Unknown provider adapter", re.I),
    re.compile(r"No providers are configured", re.I),
    re.compile(r"HTTP 401|HTTP 403", re.I),
    re.compile(
        r"Git mode is not enabled|Git mode needs this project folder"
        r"|Git mode could not check the repository",
        re.I,
    ),
)


def is_config_problem(text: str) -> bool:
    """True when *text* holds a configuration problem from the table above."""
    return any(pattern.search(text) for pattern in PATTERNS)


__all__ = [
    "GIT_MODE_NOT_ENABLED",
    "GIT_MODE_NOT_TOP",
    "GIT_MODE_NOT_TRUE",
    "NO_PROVIDERS",
    "PATTERNS",
    "config_not_found",
    "config_unparsed",
    "git_mode_unchecked",
    "is_config_problem",
    "missing_key_variable",
    "slot_misconfigured",
    "slot_not_configured",
    "unknown_adapter",
]
