import pytest

from stackchan_sim.web.arduino_json import DeserializationError, dumps, loads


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
