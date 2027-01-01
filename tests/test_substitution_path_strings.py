"""What a path inside ${...} may be made of (o3co/xx.hocon#204): an unquoted element
may start with `-`, as in a key, and three double quotes open a
triple-quoted string, as anywhere else. Every row is Lightbend 1.4.10's."""

from __future__ import annotations

import pytest

import hocon
from hocon import ParseError


@pytest.mark.parametrize(
    ("doc", "body"),
    [
        # an unquoted element that starts with `-`
        ("-b = 1", "-b"),
        ("- = 1", "-"),
        ("--b = 1", "--b"),
        ("a.-b = 1", "a.-b"),
        ("a.-b = 1", "?a.-b"),
        ("-b.c = 1", "-b.c"),
        ("-.b = 1", "-.b"),
        ("a.- = 1", "a.-"),
        ('"- b" = 1', "- b"),
        ("-b = 1", '-"b"'),
        ("-b = 1", '"-b"'),
        ("-/b = 1", "-/b"),
        ("-1b = 1", "-1b"),
        # a triple-quoted string
        ("q = 1", '"""q"""'),
        ('"q\\"\\"" = 1', '?"""q"""""'),
        ('"\\"" = 1', '"""""""'),
        ('"" = 1', '""""""'),
        ('"a\\\\nb" = 1', '"""a\\nb"""'),
        ('"a\\nb" = 1', '"""a\nb"""'),
        ('"a\\r\\nb" = 1', '"""a\r\nb"""'),
        ('"a\\tb" = 1', '"""a\tb"""'),
        ('"a.b" = 1', '"""a.b"""'),
        ("a.b.c = 1", 'a."""b""".c'),
        ("ab = 1", '"""a"""b'),
        ("ab = 1", 'a"""b"""'),
        ('"a b" = 1', '"""a""" """b"""'),
        ("ab = 1", '"a""""b"""'),
        ("ab = 1", '"a""b"'),
        ('"}" = 1', '"""}"""'),
        ('"x//y" = 1', '"""x//y"""'),
        ('"${a}" = 1', '"""${a}"""'),
    ],
)
def test_a_path_finds_the_key_it_is_written_as(doc: str, body: str) -> None:
    assert hocon.parse(doc + "\nr = ${" + body + "}", env={}).get_int("r") == 1


@pytest.mark.parametrize(
    "body",
    [
        '?""""',
        '?"""a"',
        '?"""a""',
        '?"""a',
        '?"""a""""b"',
        '?"""a"""\n',
        '?\n"""a"""',
        '?"""a"""//b',
        "?-//b",
        "?-.",
        "?-..b",
        "?-b.",
    ],
)
def test_an_unended_string_or_a_missing_element_is_a_parse_error(body: str) -> None:
    with pytest.raises(ParseError):
        hocon.parse("r = ${" + body + "}")


@pytest.mark.parametrize(
    ("doc", "at"),
    [
        ('r = ${"""a\nb""".?}', (2, 6)),
        ('r = ${"""a\nb"""}\n}', (3, 1)),
    ],
)
def test_a_position_after_a_newline_in_the_path(doc: str, at: tuple[int, int]) -> None:
    with pytest.raises(ParseError) as e:
        hocon.parse(doc)
    assert (e.value.line, e.value.col) == at
