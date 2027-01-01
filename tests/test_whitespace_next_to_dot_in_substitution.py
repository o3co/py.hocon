"""Whitespace next to a dot inside ``${...}`` is part of the path element it
touches, as in a key; only what follows the ``${`` and precedes the ``}`` is not
(o3co/xx.hocon#199). Every row is Lightbend 1.4.10's."""

from __future__ import annotations

import pytest

import hocon
from hocon import ParseError
from hocon._internal.lexer.lexer import tokenize

DOC = (
    'a = {b = 1, " b" = 2, "b " = 3, " -b" = 4, " " = {b = 5}, " b c" = 6}\n'
    '"a " = {b = 7, " b" = 8}\n'
    '"a\\t" = {b = 9}\n'
    '"a\\u00a0" = {b = 10}\n'
)


@pytest.mark.parametrize(
    ("body", "want"),
    [
        ("a. b", 2),
        ("a .b", 7),
        ("a . b", 8),
        ('"a". b', 2),
        ('a. "b"', 2),
        ('"a" .b', 7),
        (" a.b ", 1),
        (" a . b ", 8),
        ("a\t.b", 9),
        ("a\xa0.b", 10),
        ("a. -b", 4),
        ("a. .b", 5),
        ("a. b c", 6),
        ("a. b []", 2),
        ("a . b[]", 8),
    ],
)
def test_whitespace_is_part_of_the_element(body: str, want: int) -> None:
    assert hocon.parse(DOC + "r = ${" + body + "}").get_int("r") == want


@pytest.mark.parametrize("body", ["a  .b", "a. b.c", "a. . b"])
def test_finds_nothing(body: str) -> None:
    assert not hocon.parse(DOC + "r = ${?" + body + "}").has("r")


@pytest.mark.parametrize("body", ["a. ", "a .", " .a", ". a", "a . ", "a. []", "a.. b"])
def test_a_dot_still_needs_an_element_on_both_sides(body: str) -> None:
    with pytest.raises(ParseError):
        hocon.parse(DOC + "r = ${?" + body + "}")


@pytest.mark.parametrize("path", ["a . b", "a .b", "a. b", '"a" . b', "a b . c d", "a\t.b"])
def test_a_key_and_a_reference_written_the_same_way_meet(path: str) -> None:
    assert hocon.parse(path + " = 1\nr = ${" + path + "}").get_int("r") == 1


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("${a. b}", [("a", 3), (" b", 5)]),
        ('${a . "b"}', [("a ", 3), (" b", 6)]),
        ("${ a.  .b}", [("a", 4), ("  ", 6), ("b", 9)]),
    ],
)
def test_the_whitespace_is_where_the_element_starts(text: str, want: list[tuple[str, int]]) -> None:
    subst = tokenize(text)[0].subst
    assert subst is not None
    assert [(s.text, s.col) for s in subst.segments] == want
