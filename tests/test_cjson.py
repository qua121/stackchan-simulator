"""Tests for reading JSON like cJSON (web/cjson.py)."""

import pytest

from stackchan_sim.web import cjson


@pytest.mark.parametrize(
    "text, value",
    [
        ('{"a": 1} and more', {"a": 1}),
        ("\ufeff \t\r\n[1]", [1]),
        ('"a\nb\t"', "a\nb\t"),  # control characters are taken as they are
        ('"\\ud83d\\ude00"', "😀"),
        ("null", None),
    ],
)
def test_the_first_value_counts(text, value) -> None:
    assert cjson.parse(text) == value


@pytest.mark.parametrize("text", ["", "x", "{", "NaN", "[Infinity]", "-Infinity", '"\\ud800"'])
def test_what_is_no_json(text) -> None:
    with pytest.raises(ValueError):
        cjson.parse(text)


def test_names_count_in_upper_and_lower_case() -> None:
    values = {"Name": 1, "name": 2, "none": None}
    assert cjson.get(values, "NAME") == 1
    assert cjson.get(values, "x", 5) == 5
    assert cjson.get([1], "x", 5) == 5
    assert cjson.get(values, "none", 5) is None
    assert cjson.has(values, "NONE") and not cjson.has(values, "x") and not cjson.has("x", "x")


def test_numbers() -> None:
    assert [cjson.is_number(v) for v in (1, 1.5, True, "1", None)] == [True, True, False, False, False]
    numbers = (1.9, -1.9, 2**31, 2**31 - 1, -(2**31) - 5, float("inf"), float("-inf"), 1e300)
    assert [cjson.to_int(n) for n in numbers] == [
        1, -1, 2**31 - 1, 2**31 - 1, -(2**31), 2**31 - 1, -(2**31), 2**31 - 1,
    ]
