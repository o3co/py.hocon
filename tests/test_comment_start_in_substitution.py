"""`//` outside quotes starts a comment inside ``${...}`` too, so nothing closes the
substitution (o3co/xx.hocon#200). Every row is Lightbend 1.4.10's."""

from __future__ import annotations

import pytest

import hocon
from hocon import ParseError


@pytest.mark.parametrize(
    "body",
    [
        "x//y",
        "?x//y",
        "?x // y",
        "//x",
        "?//x",
        "? //x",
        "x//",
        "?x.//y",
        "?x. //y",
        "?x.y//",
        '?"x"//y',
        '?x//"y"',
        "?x///y",
        "?1//2",
        "?x[]//",
        "?x//[]",
        "?x//y\n",
    ],
)
def test_comment_start_is_a_parse_error(body: str) -> None:
    with pytest.raises(ParseError):
        hocon.parse("a = ${" + body + "}")


@pytest.mark.parametrize(
    ("body", "want"),
    [
        ('?"x//y"', 2),
        ('?x/"/"y', 2),
        ('?x"/"/y', 2),
        ("?x/y", 3),
        ("?x/ /y", 4),
    ],
)
def test_slashes_that_start_no_comment(body: str, want: int) -> None:
    doc = '"x//y" = 2\n"x/y" = 3\n"x/ /y" = 4\n'
    assert hocon.parse(doc + "a = ${" + body + "}").get_int("a") == want
