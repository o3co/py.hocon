"""Number text past the range is a ConfigError on every path (#108).

Integer text is read by ``int()``, not ``float()``, so it met two limits of its
own: ``float(int)`` raises ``OverflowError`` past the float range, and ``int()``
raises ``ValueError`` past Python's limit on digits, which zero padding counts
toward. ``as_number`` and Enum members still read ``"1e999"`` as infinity.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

import pytest

from hocon import Config, ConfigError, as_number, parse

PAST_FLOAT = "9" * 400  # an int Python reads; float() of it overflows
PAST_DIGITS = "9" * 5000  # past the default 4300-digit limit of int()
PADDED = "0" * 5000 + "1"


@dataclass
class IntField:
    a: int


@dataclass
class FloatField:
    a: float


class Level(Enum):
    ONE = 1
    INF = float("inf")


READS: dict[str, Callable[[Config], Any]] = {
    "get_number": lambda c: c.get_number("a"),
    "get_int": lambda c: c.get_int("a"),
    "get_float": lambda c: c.get_float("a"),
    "decode int": lambda c: c.decode(IntField).a,
    "decode float": lambda c: c.decode(FloatField).a,
}


@pytest.mark.parametrize("sign", ["", "-"])
@pytest.mark.parametrize("read", READS)
def test_past_the_digit_limit_is_config_error(read: str, sign: str) -> None:
    with pytest.raises(ConfigError) as e:
        READS[read](parse(f'a = "{sign}{PAST_DIGITS}"'))
    assert e.value.path == "a"


@pytest.mark.parametrize("sign", ["", "-"])
@pytest.mark.parametrize("read", ["get_float", "decode float"])
def test_float_of_an_integer_past_the_float_range_is_config_error(read: str, sign: str) -> None:
    with pytest.raises(ConfigError) as e:
        READS[read](parse(f'a = "{sign}{PAST_FLOAT}"'))
    assert e.value.path == "a"


@pytest.mark.parametrize("sign", ["", "-"])
@pytest.mark.parametrize("read", ["get_number", "get_int", "decode int"])
def test_a_large_integer_is_still_read_exactly(read: str, sign: str) -> None:
    text = sign + PAST_FLOAT
    assert READS[read](parse(f'a = "{text}"')) == int(text)


@pytest.mark.parametrize("text,want", [(PADDED, 1), ("-" + PADDED, -1), ("0" * 5000, 0)])
@pytest.mark.parametrize("quote", ['"', ""])
@pytest.mark.parametrize("read", READS)
def test_zero_padding_reads_as_the_value(read: str, quote: str, text: str, want: int) -> None:
    assert READS[read](parse(f"a = {quote}{text}{quote}")) == want


def test_get_reads_a_zero_padded_number() -> None:
    cfg = parse(f"a = {PADDED}")
    assert cfg.get("a") == 1
    assert cfg.to_object() == {"a": 1}


def test_the_message_tells_out_of_range_from_not_a_number() -> None:
    cfg = parse(f'a = "{PAST_FLOAT}", b = abc')
    with pytest.raises(ConfigError, match="number overflows the representable range at a"):
        cfg.get_float("a")
    with pytest.raises(ConfigError, match="expected number at b, got string"):
        cfg.get_float("b")


@pytest.mark.parametrize("text", ["1e999", "-1e999", PAST_DIGITS])
def test_as_number_is_none_past_the_range(text: str) -> None:
    value = parse(f'a = "{text}"').get_value("a")
    assert value is not None
    assert as_number(value) is None


@pytest.mark.parametrize("text", ["1e999", PAST_FLOAT, PAST_DIGITS])
def test_enum_has_no_infinite_reading(text: str) -> None:
    with pytest.raises(ConfigError, match="invalid Level at a"):
        parse(f'a = "{text}"').decode(Level, "a")


def test_enum_still_reads_a_quoted_number() -> None:
    assert parse('a = "1"').decode(Level, "a") is Level.ONE


@pytest.mark.parametrize("text,want", [("-0", "0.0"), ("-0.0", "-0.0"), ("007", "7.0")])
def test_zero_and_small_padding_are_unchanged(text: str, want: str) -> None:
    assert repr(parse(f'a = "{text}"').get_float("a")) == want
