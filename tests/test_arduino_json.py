import pytest

from stackchan_sim.web.arduino_json import DeserializationError, dumps, loads, to_number


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ('{"a": [1, -2.5, true, false, null, "x"]}', {"a": [1, -2.5, True, False, None, "x"]}),
        ("{a_1:'it'}", {"a_1": "it"}),
        ('"\\u3042\\ud83d\\ude00\\n" rest', "あ😀\n"),
        ('"\\ud83d!"', "!"),
        ('"a\nb"', "a\nb"),
        ("[]", []),
        ("{}\0{", {}),
        ('{"a":1,"a":2}', {"a": 2}),
        ("[+1,1.,.5,1e2]", [1, 1.0, 0.5, 100.0]),
        ("true!", True),
        ("12 x", 12),
        ("[ ]", []), ("{ }", {}), ("[ 1 , 2 ]", [1, 2]),
        ('{ "a" : 1 , b : 2 }', {"a": 1, "b": 2}),
    ],
)
def test_reads(text, value) -> None:
    assert loads(text) == value


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("", "EmptyInput"),
        ("\n ", "EmptyInput"),
        ("[1", "IncompleteInput"),
        ('"a', "IncompleteInput"),
        ('"\\', "IncompleteInput"),
        ('"\\u12', "IncompleteInput"),
        ("nul", "IncompleteInput"),
        ("[1,]", "InvalidInput"),
        ('{"a" 1}', "InvalidInput"),
        ("<html>", "InvalidInput"),
        ("NaN", "InvalidInput"),
        ("1.5 x", "InvalidInput"),
        ('"\\u12x4"', "InvalidInput"),
        ("/**/1", "InvalidInput"),
    ],
)
def test_errors(text, error) -> None:
    with pytest.raises(DeserializationError, match=f"^{error}$"):
        loads(text)


def test_nesting_limit() -> None:
    assert loads("[[1]]", 2) == [[1]]
    with pytest.raises(DeserializationError, match="TooDeep"):
        loads("[[1]]", 1)


@pytest.mark.parametrize(
    ("text", "written"),
    [  # as the library itself does it
        ("5.0", "5"), ("1e7", "1e7"), ("9999999.5", "9999999.5"), ("-1.5", "-1.5"),
        ("35.123456789012", "35.12345679"), ("0.1234567", "0.123457"), ("89.08", "89.07999"),
        ("0.0001234", "0.000123"), ("1e-300", "1e-300"), ("99.9999999", "99.9999999"),
    ],
)
def test_writes_numbers_with_few_decimals(text, written) -> None:
    assert dumps(loads(text)) == written


def test_writes_in_lines() -> None:
    value = {"a": [1, {}], "b": [], "c": {"d": None}}
    lines = ["{", '  "a": [', "    1,", "    {}", "  ],", '  "b": [],', '  "c": {', '    "d": null', "  }", "}"]
    assert dumps(value, pretty=True) == "\r\n".join(lines)


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("1e999", "null"), ("-1e999", "null"),
        ("0.9999999999", "1"), ("9.9999999999", "10"), ("0.8388607", "0.838861"),
        ("0.8388609", "0.8388609"), ("99999999999.9", "1e11"), ("12345678901.5", "1.23456789e10"),
        ("1e39", "1e39"), ("0.00001", "1e-5"), ("0.0", "0"), ("-0.5", "-0.5"), ("1e6", "1000000"),
        ("1e400000", "null"), ("1.", "1"), ("-.5e0", "-0.5"),
        ("1.9999999999e10", "2e10"), ("9.9999999999e10", "1e11"),
    ],
)
def test_writes_numbers_at_the_limits(text, written) -> None:
    assert dumps(loads(text)) == written


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("18446744073709551615", 2**64 - 1), ("18446744073709551616", float(2**64)),
        ("-9223372036854775808", -(2**63)), ("-9223372036854775809", -float(2**63)),
        ("+5", 5), ("007", 7), ("1e", 1.0), ("1e+", 1.0), (".", 0.0), ("-", None), ("", None),
        ("1.2.3", None), ("1 ", None), ("0x10", None), ("e5", None), ("١", None),
    ],
)
def test_numbers(text, value) -> None:
    number = to_number(text)
    assert number == value and type(number) is type(value)
    assert to_number("9" * 5000) == float("inf")


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ('{"a":1 "b":2}', "InvalidInput"), ("[1 2]", "InvalidInput"), ("{-:1}", "InvalidInput"),
        ('"\\x"', "InvalidInput"), ("trap", "InvalidInput"), ("{", "IncompleteInput"),
        ('{"a"', "IncompleteInput"), ('{"a":', "IncompleteInput"), ("[", "IncompleteInput"),
        ('"\\u12', "IncompleteInput"), ("1" * 64, "InvalidInput"), ("\0 1", "EmptyInput"),
    ],
)
def test_more_errors(text, error) -> None:
    with pytest.raises(DeserializationError, match=f"^{error}$"):
        loads(text)


def test_writes_texts() -> None:
    text = 'a"\\/\b\f\n\r\t\0\x01\x7f猫'
    assert dumps(text) == '"a\\"\\\\/\\b\\f\\n\\r\\t\\u0000\x01\x7f猫"'
    assert dumps({"a": [True, None, 1, "b"]}) == '{"a":[true,null,1,"b"]}'
    assert loads(dumps(text)) == text
