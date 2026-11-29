"""``decode`` to ``int`` from number text follows Lightbend's
Double.parseDouble (py.hocon#86, xx.hocon#171): only code points up to U+0020
are trimmed, and underscores or non-ASCII digits are not a number."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from hocon import ConfigError, from_map


@dataclass
class _I:
    a: int


@pytest.mark.parametrize(
    "text",
    ["1.0\u0085", "1.0\u00a0", "\u20281.0", "1_0.0", "1.0_0", "\u0661.0", "1.\u0660"],
    ids=[
        "nel",
        "nbsp",
        "line-separator",
        "underscore",
        "underscore-fraction",
        "arabic-digit",
        "arabic-zero",
    ],
)
def test_text_lightbend_does_not_parse_is_not_an_int(text: str) -> None:
    with pytest.raises(ConfigError, match="expected int"):
        from_map({"a": text}).decode(_I)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("1.0", 1),
        ("1.0 ", 1),
        (" 1.0", 1),
        ("1.0\t", 1),
        (" 1.0\t", 1),
        ("\x001.0\x1f", 1),
        ("1e1", 10),
        ("-2.0", -2),
        ("+1.0", 1),
        ("5.", 5),
        ("1.0e+2", 100),
    ],
    ids=[
        "plain",
        "trailing-space",
        "leading-space",
        "trailing-tab",
        "ascii-space-tab",
        "c0-controls",
        "exponent",
        "negative",
        "plus",
        "dot",
        "exp+",
    ],
)
def test_whole_number_text_is_an_int(text: str, want: int) -> None:
    # Java's trim(): every code point up to U+0020 at either end
    assert from_map({"a": text}).decode(_I).a == want
