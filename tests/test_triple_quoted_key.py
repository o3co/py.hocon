"""A triple-quoted string may stand where a quoted one may outside a value: as a
key and as an include path (o3co/xx.hocon#207). The rows are Lightbend 1.4.10's."""

from __future__ import annotations

from pathlib import Path

import pytest

import hocon
from hocon import ParseError


@pytest.mark.parametrize(
    ("doc", "want"),
    [
        ('"""a""" = 1', {"a": 1}),
        ('x."""a.b""".c = 1', {"x": {"a.b": {"c": 1}}}),
        ('"""a""" b = 1', {"a b": 1}),
        ('b """a""" = 1', {"b a": 1}),
        ('"""a""" . b = 1', {"a ": {" b": 1}}),
        ('x . """a""" = 1', {"x ": {" a": 1}}),
        ('"""a\nb""" = 1', {"a\nb": 1}),
        ('"""a\\nb""" = 1', {"a\\nb": 1}),
        ('"""""" = 1', {"": 1}),
        ('"""a"""" = 1', {'a"': 1}),
        ('"""a"""\n{x = 1}', {"a": {"x": 1}}),
        ('"""a""" += 1', {"a": [1]}),
        ('{"""a""":1}', {"a": 1}),
        ('"""include""" = 1', {"include": 1}),
        ('"""include""".a = 1', {"include": {"a": 1}}),
    ],
)
def test_as_a_key(doc: str, want: object) -> None:
    assert hocon.parse(doc).to_object() == want


@pytest.mark.parametrize(
    "doc",
    [
        '"""a"""',
        '"""a = 1',
        '."""a""" = 1',
        '"""a""". = 1',
        '"""include""" "x.conf"',
    ],
)
def test_still_a_parse_error(doc: str) -> None:
    with pytest.raises(ParseError):
        hocon.parse(doc)


@pytest.mark.parametrize(
    "doc",
    [
        'include """x.conf"""',
        'include"""x.conf"""',
        'include required("""x.conf""")',
        '{ include """x.conf""" }',
        'include """no-such.conf"""\na = 1',
        'include file("""no-such.conf""")\na = 1',
    ],
)
def test_as_an_include_path(doc: str, tmp_path: Path) -> None:
    (tmp_path / "x.conf").write_bytes(b"a = 1\n")
    main = tmp_path / "main.conf"
    main.write_bytes(doc.encode())
    assert hocon.parse_file(main).to_object() == {"a": 1}


def test_as_the_arguments_of_include_package() -> None:
    def outcome(doc: str) -> str:
        with pytest.raises(Exception) as e:
            hocon.parse(doc)
        return repr(e.value)

    assert outcome('include package("""p""", """x.conf""")') == outcome(
        'include package("p", "x.conf")'
    )
