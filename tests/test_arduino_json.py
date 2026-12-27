import pytest

from stackchan_sim.web.arduino_json import DeserializationError, loads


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
