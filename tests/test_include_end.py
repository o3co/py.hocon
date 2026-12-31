"""Where an include ends: each `(` is closed, and a newline, `,`, `}` or the end
of the document follows (xx.hocon#129). Lightbend 1.4.10 agrees on every row
except the `package(...)` ones, which it does not have."""

from __future__ import annotations

from pathlib import Path

import pytest

import hocon


def load(tmp_path: Path, src: str) -> object:
    (tmp_path / "x.conf").write_bytes(b"a = 1\n")
    main = tmp_path / "main.conf"
    main.write_bytes(src.encode())  # write_text would write CRLF on Windows
    return hocon.parse_file(main).to_object()


@pytest.mark.parametrize(
    "src",
    [
        'include required("x.conf"',
        'include required("x.conf"\nb = 2',
        'include required(file("x.conf")',
        'include file("x.conf"\nb = 2',
        'o { include required("x.conf" }',
        'include required("x.conf"))',
        'include file("x.conf"))\nb = 2',
        'include required("x.conf") )',
        'include required("x.conf")x',
        'include "x.conf" b = 2',
        'include "x.conf"b = 2',
        '{ include "x.conf" b = 2 }',
        'include "x.conf" include "x.conf"',
        'include required("x.conf") b = 2',
        'include file("x.conf") b = 2',
        'include required(file("x.conf")) b = 2',
        'include file "x.conf"',
        'include file(("x.conf"))',
        'include file())("x.conf"',
        'include package("p", "x.conf"',
        'include package("p", "x.conf"))',
        'include package("p", "x.conf") b = 2',
        'include required(package("p", "x.conf")',
        'include required(package("p", "x.conf")) b = 2',
    ],
)
def test_an_unfinished_include_is_a_parse_error(tmp_path: Path, src: str) -> None:
    with pytest.raises(hocon.ParseError):
        load(tmp_path, src)


@pytest.mark.parametrize(
    ("src", "line", "col"),
    [
        ('include required("x.conf"\nb = 2', 1, 26),
        ('include required("x.conf"))', 1, 27),
        ('include "x.conf" b = 2', 1, 18),
        ('include\nfile("x.conf")x', 2, 14),
    ],
)
def test_the_error_is_where_the_include_should_have_ended(
    tmp_path: Path, src: str, line: int, col: int
) -> None:
    with pytest.raises(hocon.ParseError) as caught:
        load(tmp_path, src)
    assert (caught.value.line, caught.value.col) == (line, col)


@pytest.mark.parametrize(
    ("src", "want"),
    [
        ('include "x.conf", b = 2', {"a":1,"b":2}),
        ('include "x.conf"\nb = 2', {"a":1,"b":2}),
        ('include "x.conf" # c\nb = 2', {"a":1,"b":2}),
        ('{ include "x.conf" }', {"a":1}),
        ('o { include "x.conf" }', {"o":{"a":1}}),
        ('include required( "x.conf" )', {"a":1}),
        ('include file("missing.conf"), b = 2', {"b":2}),
        ('include file("missing.conf")\nb = 2', {"b":2}),
    ],
)
def test_a_finished_include_loads(tmp_path: Path, src: str, want: object) -> None:
    assert load(tmp_path, src) == want
