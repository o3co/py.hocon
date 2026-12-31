"""Non-finite number text is a ConfigError, never float('inf') or OverflowError.

Text that overflows the float range (the quoted string ``"1e999"``, or the
unquoted string ``-.5e999`` that is not lexed as a number) used to make
``get_int`` raise a bare ``OverflowError`` from ``int(float('inf'))``, while
``get_number`` / ``get_float`` returned ``inf``. HOCON has no Infinity
(S1.4, E19), so the numeric getters now raise ``ConfigError`` instead, like
the duration and byte-size getters already do.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from hocon import ConfigError, parse, parse_string


@pytest.mark.parametrize("src", ['a = "1e999"', 'a = "-1e999"', "a = -.5e999"])
@pytest.mark.parametrize("getter", ["get_int", "get_number", "get_float"])
def test_nonfinite_number_raises_config_error(src: str, getter: str) -> None:
    cfg = parse(src)
    with pytest.raises(ConfigError, match=r"number overflows the representable range at a") as e:
        getattr(cfg, getter)("a")
    assert isinstance(e.value, ConfigError)
    assert e.value.path == "a"


def test_nonfinite_error_is_not_overflow_error() -> None:
    cfg = parse('a = "1e999"')
    with pytest.raises(ConfigError) as e:
        cfg.get_int("a")
    assert not isinstance(e.value, OverflowError)


@pytest.mark.parametrize("src", ['a = "1e999"', "a = -.5e999"])
def test_decode_float_rejects_nonfinite(src: str) -> None:
    @dataclass
    class C:
        a: float

    with pytest.raises(ConfigError, match=r"expected float at a"):
        parse_string(src).decode(C)


@pytest.mark.parametrize("src", ['a = "1e999"', "a = -.5e999"])
def test_decode_int_rejects_nonfinite(src: str) -> None:
    @dataclass
    class C:
        a: int

    with pytest.raises(ConfigError, match=r"expected int at a"):
        parse_string(src).decode(C)


@pytest.mark.parametrize(
    "src,getter,want",
    [
        ('a = "1e308"', "get_float", 1e308),
        ('a = "-1e308"', "get_float", -1e308),
        ('a = "1e3"', "get_int", 1000),
        ('a = "42"', "get_int", 42),
        ('a = "-42"', "get_number", -42),
        ("a = 1e308", "get_number", 1e308),
    ],
)
def test_finite_numbers_still_read(src: str, getter: str, want: float | int) -> None:
    assert getattr(parse(src), getter)("a") == want


def test_nonfinite_text_is_still_a_string() -> None:
    assert parse('a = "1e999"').get_string("a") == "1e999"
    assert parse("a = -.5e999").get_string("a") == "-.5e999"


def test_units_already_raise_config_error() -> None:
    cfg = parse('a = "1e999"')
    with pytest.raises(ConfigError, match="duration overflows"):
        cfg.get_duration("a")
    with pytest.raises(ConfigError, match="byte size overflows"):
        cfg.get_bytes("a")
