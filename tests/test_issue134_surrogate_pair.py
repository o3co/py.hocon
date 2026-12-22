r"""A ``\uXXXX`` surrogate pair in a quoted string is one character
(xx.hocon#134); an unpaired surrogate is kept as a lone code unit (S1.2.6).

Every assertion compares Python strings directly: a JSON round trip recombines
two code units into the character, so it cannot tell the two apart.
"""

from pathlib import Path

import pytest

import hocon

_GRIN = "\U0001f600"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (r"\uD83D\uDE00", _GRIN),
        (r"\ud83d\ude00", _GRIN),
        (r"\uD83d\udE00", _GRIN),
        (r"\uD800\uDC00", "\U00010000"),
        (r"\uDBFF\uDFFF", "\U0010ffff"),
        (r"\uD83D\uDE00\uD83D\uDE01", _GRIN + "\U0001f601"),
        (r"a\uD83D\uDE00b", f"a{_GRIN}b"),
        (r"\uD83D\uD83D\uDE00", "\ud83d" + _GRIN),
    ],
)
def test_pair_is_one_character(body: str, expected: str) -> None:
    value = hocon.parse(f'a = "{body}"', env={}).get("a")
    assert value == expected


def test_pair_encodes_to_utf8() -> None:
    value = hocon.parse(r'a = "\uD83D\uDE00"', env={}).get_string("a")
    assert value.encode("utf-8") == b"\xf0\x9f\x98\x80"


def test_pair_in_a_key() -> None:
    cfg = hocon.parse(r'"\uD83D\uDE00" = 1', env={})
    assert list(cfg.to_object()) == [_GRIN]


def test_pair_in_a_quoted_substitution_path() -> None:
    cfg = hocon.parse(f'x {{ "{_GRIN}" = 1 }}\ny = ${{x."\\uD83D\\uDE00"}}', env={})
    assert cfg.get("y") == 1


def test_pair_in_an_include_file_name(tmp_path: Path) -> None:
    (tmp_path / f"{_GRIN}.conf").write_text("a = 1", encoding="utf-8")
    main = tmp_path / "main.conf"
    main.write_text(r'include "\uD83D\uDE00.conf"', encoding="utf-8")
    assert hocon.parse_file(str(main), env={}).get("a") == 1


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (r"\uD83D", "\ud83d"),
        (r"\uD83Dx", "\ud83dx"),
        (r"\uD83D\n", "\ud83d\n"),
        (r"\uD83D\u0041", "\ud83dA"),
        (r"\uD83D\\uDE00", "\ud83d\\uDE00"),
        (r"\uDE00", "\ude00"),
        (r"\uDE00\uD83D", "\ude00\ud83d"),
    ],
)
def test_unpaired_surrogate_is_kept(body: str, expected: str) -> None:
    value = hocon.parse(f'a = "{body}"', env={}).get("a")
    assert value == expected


@pytest.mark.parametrize("tail", [r"\uDE0", r"\uZZZZ", r"\u"])
def test_malformed_escape_after_a_high_surrogate_is_rejected(tail: str) -> None:
    with pytest.raises(hocon.ParseError, match="invalid unicode escape") as excinfo:
        hocon.parse(f'a = "\\uD83D{tail}"', env={})
    assert excinfo.value.col == 12
