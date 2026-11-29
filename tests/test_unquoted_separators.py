"""S8.1: ``:`` and ``=`` are forbidden in an unquoted string, so after a value
they are a parse error, as in Lightbend 1.4.10 (py.hocon#84). The cases are
xx.hocon#170's unquoted-forbidden uf05-uf12 (Lightbend-generated), inlined
until that corpus reaches xx main."""

from __future__ import annotations

import pytest

import hocon
from hocon import ParseError


@pytest.mark.parametrize(
    "text",
    [
        "a = x:y\n",  # uf05
        "a = x=y\n",  # uf06
        "a = 1:2\n",  # uf07
        "a = x = y\n",  # uf08
        "a = [x:y]\n",  # uf09
        "a { b = x=y }\n",  # uf10
        "a = 1\nb = ${a}:x\n",  # uf11
        "a += x:y\n",
        "a = x: y\n",
        "[x:y]\n",
    ],
    ids=["uf05", "uf06", "uf07", "uf08", "uf09", "uf10", "uf11", "pluseq", "spaced", "root-list"],
)
def test_a_separator_after_a_value_is_a_parse_error(text: str) -> None:
    with pytest.raises(ParseError, match="is not allowed in an unquoted value"):
        hocon.parse(text, env={})
    with pytest.raises(ParseError):  # at parse time, before any resolve
        hocon.parse(text, env={}, resolve_substitutions=False)


def test_a_quoted_separator_is_content() -> None:
    # uf12: the success guard
    text = 'a = "x:y"\nb = "x=y"\nc = x":"y\nd = x"="y\n'
    want = {"a": "x:y", "b": "x=y", "c": "x:y", "d": "x=y"}
    assert hocon.parse(text, env={}).to_object() == want
