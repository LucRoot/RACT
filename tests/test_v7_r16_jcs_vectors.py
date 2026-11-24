"""V7-R16: canonical JSON against RFC 8785 vectors.

The expected values for numbers and strings come from ECMAScript's own
``JSON.stringify`` (the number and string forms RFC 8785 is built on),
generated once and pinned here. Keys: the RFC orders by UTF-16 code unit;
RACT orders by code point and refuses non-BMP keys, so the two orders agree
on every key RACT accepts. The one divergence is an integer-valued float in
[2**53, 1e16), which keeps Python's ".0" tail. That form never changes,
because logs are hashed with it, so its current bytes are pinned here.
"""

from __future__ import annotations

import pytest

from ract.canonical import CanonicalJSONError, dumps_jcs

NUMBERS = [
    (0.0, "0"),
    (-0.0, "0"),
    (1.0, "1"),
    (1.5, "1.5"),
    (0.1, "0.1"),
    (0.3, "0.3"),
    (1e-07, "1e-7"),
    (1e-06, "0.000001"),
    (0.002, "0.002"),
    (1e20, "100000000000000000000"),
    (1e21, "1e+21"),
    (1e30, "1e+30"),
    (5e-324, "5e-324"),
    (1.7976931348623157e308, "1.7976931348623157e+308"),
    (3.141592653589793, "3.141592653589793"),
    (333333333.3333333, "333333333.3333333"),
    (1.2345678901234568e20, "123456789012345680000"),
    (4.5, "4.5"),
    (0.30000000000000004, "0.30000000000000004"),
    (100.0, "100"),
    (1.2e-05, "0.000012"),
    (1e-300, "1e-300"),
    (1.23e-18, "1.23e-18"),
    (-1.5e300, "-1.5e+300"),
    (1.152921504606847e18, "1152921504606847000"),
]

STRINGS = [
    ("", '""'),
    ('a"b', '"a\\"b"'),
    ("back\\slash", '"back\\\\slash"'),
    ("\x08\t\n\x0c\r", '"\\b\\t\\n\\f\\r"'),
    ("\x01\x1f", '"\\u0001\\u001f"'),
    ("\x7f", '"\x7f"'),
    ("é", '"é"'),
    ("\u2028\u2029", '"\u2028\u2029"'),
    ("�", '"�"'),
    ("\ue000", '"\ue000"'),
    ("😀", '"😀"'),
    ("tab\tend", '"tab\\tend"'),
]


@pytest.mark.parametrize(("value", "expected"), NUMBERS)
def test_number_matches_ecmascript_form(value: float, expected: str) -> None:
    assert dumps_jcs(value) == expected.encode("ascii")


@pytest.mark.parametrize(("value", "expected"), STRINGS)
def test_string_matches_ecmascript_form(value: str, expected: str) -> None:
    assert dumps_jcs(value) == expected.encode("utf-8")


def test_integer_valued_float_above_the_safe_range_keeps_its_tail() -> None:
    # RFC 8785 writes no tail here. RACT keeps the ".0" because logs are
    # hashed with this form; changing it would break old logs.
    assert dumps_jcs(9500000000000000.0) == b"9500000000000000.0"
    assert dumps_jcs(float(2**53)) == b"9007199254740992.0"


def test_keys_sort_by_code_unit_for_bmp_keys() -> None:
    value = {"�": 1, "": 2, "a": 3}
    assert dumps_jcs(value) == '{"a":3,"":2,"�":1}'.encode("utf-8")


def test_a_non_bmp_key_is_refused_not_misordered() -> None:
    with pytest.raises(CanonicalJSONError):
        dumps_jcs({"😀": 1})
