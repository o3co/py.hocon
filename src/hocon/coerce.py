"""Typed coercions for Config accessors: numbers, booleans, durations, periods,
byte sizes.

**Internal module.** Nothing here is part of the public API, and names and
signatures may change in any release. The public surface for unit values is
the ``Config`` getters (``get_duration`` / ``get_bytes`` / ``get_period``) and
the ``hocon.Duration`` / ``hocon.Bytes`` / ``hocon.PeriodUnit`` markers.

The ``read_*`` functions are the single owner of each unit system's rules:
the unit grammar plus its invariants (a byte size is non-negative, a period is
integer-only). The typed getters and ``decode`` both read through them, so
neither copies the other's checks. ``parse_*`` are the lower-level grammar
helpers they wrap.

Mirrors ts.hocon ``src/coerce.ts``. Duration unit names are case-sensitive
(S19.8, HOCON.md L1304). Single-letter byte abbreviations are powers of two
(S21.4, HOCON.md L1385).

Standalone module: it must not import :mod:`hocon.value` (value imports this).
"""

from __future__ import annotations

import decimal
import math
import re
from datetime import timedelta
from decimal import Decimal
from typing import Literal

__all__ = [
    "DECIMAL_NUMBER_RE",
    "ByteUnit",
    "DurationUnit",
    "UNIT_BYTE_SIZE",
    "UNIT_DURATION",
    "UNIT_PERIOD",
    "UnitProblem",
    "UnitReadError",
    "coerce_boolean",
    "coerce_number",
    "is_byte_unit",
    "is_duration_unit",
    "is_number_text",
    "names_magnitude_unit",
    "names_period_unit",
    "parse_bytes",
    "parse_duration",
    "parse_period",
    "read_bytes",
    "read_duration",
    "read_period",
    "read_timedelta",
]

# ASCII digits only ([0-9], not \d, which also matches Unicode digits:
# Lightbend reads `1٥` as text). The quantifiers do not overlap, so a long
# malformed run is rejected in linear time.
DECIMAL_NUMBER_RE = re.compile(r"-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

# HOCON_WS = Java Character.isWhitespace set
#          ∪ { 0x00A0 NBSP, 0x2007 FIGURE SPACE, 0x202F NARROW NO-BREAK SPACE }
#          ∪ { 0xFEFF BOM }
# Do NOT use str.strip() — it strips NEL (U+0085) and other Unicode space
# separators that HOCON does not classify as whitespace. Mirrors
# ``isHoconWhitespace`` in lexer.py byte-for-byte.


def _is_hocon_ws(cp: int) -> bool:
    if cp in (0x09, 0x0A, 0x0B, 0x0C, 0x0D):
        return True
    if 0x1C <= cp <= 0x1F:
        return True
    if cp in (0x20, 0xA0, 0xFEFF):
        return True
    if cp == 0x1680:
        return True
    if 0x2000 <= cp <= 0x200A:
        return True
    if cp in (0x2028, 0x2029, 0x202F, 0x205F):
        return True
    if cp == 0x3000:
        return True
    return False


def _trim_hocon_ws(s: str) -> str:
    start = 0
    end = len(s)
    while start < end and _is_hocon_ws(ord(s[start])):
        start += 1
    while end > start and _is_hocon_ws(ord(s[end - 1])):
        end -= 1
    return s[start:end]


_TRUTHY = frozenset(("true", "yes", "on"))
_FALSY = frozenset(("false", "no", "off"))


def coerce_boolean(value: str) -> bool | None:
    lower = value.lower()
    if lower in _TRUTHY:
        return True
    if lower in _FALSY:
        return False
    return None


def is_number_text(value: str) -> bool:
    """Whether the text is spelled as a number, readable or not."""
    return DECIMAL_NUMBER_RE.fullmatch(value) is not None


def coerce_number(value: str) -> float | int | None:
    """The number the text spells, or None when it spells none that can be read.

    Never infinity (HOCON has none: S1.4, E19) and never a bare Python error:
    a fraction or exponent past the float range, and an integer past Python's
    limit on ``int()`` digits, are None. :func:`is_number_text` tells those from
    text that is no number. An integer within that limit is exact, however large.
    """
    if not is_number_text(value):
        return None
    if any(c in value for c in ".eE"):
        f = float(value)
        return f if math.isfinite(f) else None
    # Zero padding counts toward int()'s digit limit but not toward the value.
    digits = value.lstrip("-0") or "0"
    try:
        n = int(digits)
    except ValueError:
        return None
    return -n if value.startswith("-") else n


DurationUnit = str  # 'ns' | 'us' | 'ms' | 's' | 'm' | 'h' | 'd'

_DURATION_UNITS: dict[str, float] = {
    # S19.1–S19.3: the bare "nano"/"micro"/"milli" (+plural) aliases are part
    # of the spec's unit lists (HOCON.md L1307–L1309) and accepted by
    # Lightbend (typesafe-config 1.4.6 probe, 2026-08-18).
    "ns": 1e-6, "nano": 1e-6, "nanos": 1e-6, "nanosecond": 1e-6, "nanoseconds": 1e-6,
    "us": 1e-3, "micro": 1e-3, "micros": 1e-3, "microsecond": 1e-3, "microseconds": 1e-3,
    "ms": 1, "milli": 1, "millis": 1, "millisecond": 1, "milliseconds": 1,
    "s": 1_000, "second": 1_000, "seconds": 1_000,
    "m": 60_000, "minute": 60_000, "minutes": 60_000,
    "h": 3_600_000, "hour": 3_600_000, "hours": 3_600_000,
    "d": 86_400_000, "day": 86_400_000, "days": 86_400_000,
}

_OUTPUT_DURATION_UNITS: dict[str, float] = {
    "ns": 1e-6, "us": 1e-3, "ms": 1, "s": 1_000, "m": 60_000, "h": 3_600_000, "d": 86_400_000,
}


# The number part of a unit value (E20 "Exponent forms", Lightbend's Java double
# grammar without the d / f suffix): `1e+5`, `1.e3`, `.5`, `-.5`, `+2E2`.
_UNIT_NUMBER_RE = re.compile(
    r"(?P<mantissa>[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))(?:[eE](?P<exponent>[+-]?[0-9]+))?"
)

# |decimal position| past which a unit value is certainly out of every range
# here, or certainly rounds to zero: float tops out near 1e308 and bottoms out
# near 5e-324, the unit factors span at most ~1e14 in either direction, and a
# byte size is capped at 2^53. Such values are decided without big-number work.
_UNIT_EXPONENT_BOUND = 400


def _split_unit_value(value: str) -> tuple[Decimal, str] | None:
    """``(number, unit)`` from a unit value, or None when the number part is
    malformed. The unit is the trailing run of letters (Lightbend
    ``getUnits``); the rest, trimmed, must be a number, exponent allowed.

    A number far past any range comes back as ±Infinity and one that certainly
    rounds to zero as ±0, so callers never build 10^N for a huge exponent.
    """
    trimmed = _trim_hocon_ws(value)
    end = len(trimmed)
    while end > 0 and trimmed[end - 1].isalpha():
        end -= 1
    unit = trimmed[end:]
    m = _UNIT_NUMBER_RE.fullmatch(_trim_hocon_ws(trimmed[:end]))
    if m is None:
        return None
    mantissa = Decimal(m["mantissa"])
    exponent_text = m["exponent"]
    if exponent_text is None or mantissa.is_zero():
        return mantissa, unit  # zero stays zero (sign kept), whatever the exponent
    negative_exponent = exponent_text.startswith("-")
    # Normalized digits, so zero padding (`1e0000…01`) never reaches int() at
    # a length past Python's int-conversion limit.
    digits = exponent_text.lstrip("+-").lstrip("0") or "0"
    if len(digits) <= 9:
        exponent = -int(digits) if negative_exponent else int(digits)
        position = mantissa.adjusted() + exponent
    else:  # a 10+ digit exponent outweighs any practical mantissa (< ~10^9 digits)
        exponent = 0
        position = -(10**10) if negative_exponent else 10**10
    sign = "-" if mantissa.is_signed() else ""
    if position > _UNIT_EXPONENT_BOUND:
        return Decimal(sign + "Infinity"), unit
    if position < -_UNIT_EXPONENT_BOUND:
        return Decimal(sign + "0"), unit
    return mantissa.scaleb(exponent, _context(mantissa, 0)), unit


def names_magnitude_unit(raw: str) -> bool:
    """Whether a duration or byte size names its unit (``30s``, ``"64 KiB"``,
    ``1E``), as the readers split it: a bare number (``30``, ``"30"``,
    ``"1e3"``) does not. Only meaningful for a text the reader accepts."""
    split = _split_unit_value(raw)
    return split is not None and split[1] != ""


# Unit conversions run in Decimal (E20). A duration is the exact product,
# rounded to float once (`1.001s` is 1001.0 ms, not 1000.9999999999999); a byte
# size is the exact product truncated toward zero to whole bytes, then
# converted to the output unit with one rounding.


def _dec(x: float) -> Decimal:
    return Decimal(repr(x))  # the table's decimal spelling, not its binary value


def _context(num: Decimal, extra: int) -> decimal.Context:
    """A context ``extra`` digits wider than ``num``, with unbounded exponents
    (a huge value is an infinite float, never a ``decimal.Overflow``)."""
    return decimal.Context(
        prec=len(num.as_tuple().digits) + extra, Emax=decimal.MAX_EMAX, Emin=decimal.MIN_EMIN
    )


# Digits beyond the operand for a result that becomes a float. A quotient of
# the operand by the unit factors lies at least ~10^-(digits + 340) (relative)
# away from any binary64 halfway point it does not equal, so rounding at this
# width cannot move it onto or across one: float() then rounds once (E20).
_FLOAT_GUARD_DIGITS = 400


def _to_float(value: Decimal) -> float:
    return float(value)  # correctly rounded; ±inf / 0.0 outside the range


def parse_duration(value: str, output_unit: DurationUnit | None = None) -> float:
    unit_out = output_unit if output_unit is not None else "ms"
    split = _split_unit_value(value)
    if split is None:
        return math.nan
    # S19.8 — unit match is case-sensitive per HOCON.md L1304 (lowercase only).
    num, unit = split
    divisor = _OUTPUT_DURATION_UNITS.get(unit_out)
    if divisor is None:
        return math.nan
    # S18.1 + S18.4: bare number (no unit) → treat as default unit (ms).
    mult = 1.0 if unit == "" else _DURATION_UNITS.get(unit)
    if mult is None:
        return math.nan
    ctx = _context(num, _FLOAT_GUARD_DIGITS)  # the product below is exact
    return _to_float(ctx.divide(ctx.multiply(num, _dec(mult)), _dec(divisor)))


# S20 — Period format. Values are bounded to i32 like Lightbend
# (`Integer.parseInt`) and rs.hocon's `Period { i32, i32, i32 }`, so a period
# that would overflow there is invalid here too, not silently widened.
_I32_MIN = -(2**31)
_I32_MAX = 2**31 - 1


def _split_period_value(value: str) -> tuple[str, str]:
    """A period's leading sign-and-digit run and its unit text, both trimmed."""
    trimmed = _trim_hocon_ws(value)
    i = 0
    while i < len(trimmed) and (("0" <= trimmed[i] <= "9") or trimmed[i] in "+-"):
        i += 1
    return trimmed[:i], _trim_hocon_ws(trimmed[i:])


def names_period_unit(raw: str) -> bool:
    """Whether a period names its unit (``7d``, ``"2 w"``), as
    :func:`parse_period` splits it: a bare integer, which is days, does not.
    Only meaningful for a text the reader accepts."""
    return _split_period_value(raw)[1] != ""


def parse_period(value: str) -> tuple[int, int, int] | None:
    """Parse a HOCON period string into a ``(years, months, days)`` tuple.

    Accepts ``[ws] integer [ws] [unit] [ws]``; a bare number is taken as days
    (S20.1, HOCON.md L1321). Unit names are case-sensitive lowercase (the
    S19.8 duration rule applies to periods too, HOCON.md L1304). Period is
    integer-only per Lightbend ``Integer.parseInt`` — fractional strings like
    ``"7.5"`` return None (up03), unlike duration/bytes which accept them.
    """
    num_str, unit = _split_period_value(value)
    if not num_str:
        return None
    try:
        n = int(num_str)
    except ValueError:
        return None
    if not _I32_MIN <= n <= _I32_MAX:
        return None
    if unit == "" or unit in ("d", "day", "days"):
        return (0, 0, n)
    if unit in ("w", "week", "weeks"):
        days = n * 7
        if not _I32_MIN <= days <= _I32_MAX:
            return None
        return (0, 0, days)
    if unit in ("m", "mo", "month", "months"):
        return (0, n, 0)
    if unit in ("y", "year", "years"):
        return (n, 0, 0)
    return None


# ByteUnit names the OUTPUT-unit tokens accepted by get_bytes(path, unit=...).
# These are API enum tokens ('KB' = "report the result in kilobytes"), a
# deliberately separate namespace from the config-text unit SPELLINGS below,
# which are Lightbend case-sensitive ("kB" parses, "KB" is an error).
ByteUnit = str  # 'B' | 'KB' | 'KiB' | 'MB' | 'MiB' | 'GB' | 'GiB' | 'TB' | 'TiB'

_BYTE_UNITS: dict[str, float] = {
    # S21.1–S21.4 — the EXACT Lightbend unit set (1.4.6 probe, 2026-08-18).
    # Multi-letter units are case-sensitive: the kilo-decimal spelling is
    # `kB` (KB/kb are errors), binary prefixes are capital-first (`Ki`, never
    # `ki`), long forms are lowercase only. Only the bare byte unit (B/b) and
    # the single-letter -Xmx forms accept both cases.
    "B": 1, "b": 1, "byte": 1, "bytes": 1,
    "kB": 1_000, "kilobyte": 1_000, "kilobytes": 1_000,
    "KiB": 1_024, "kibibyte": 1_024, "kibibytes": 1_024,
    "MB": 1_000_000, "megabyte": 1_000_000, "megabytes": 1_000_000,
    "MiB": 1_048_576, "mebibyte": 1_048_576, "mebibytes": 1_048_576,
    "GB": 1_000_000_000, "gigabyte": 1_000_000_000, "gigabytes": 1_000_000_000,
    "GiB": 1_073_741_824, "gibibyte": 1_073_741_824, "gibibytes": 1_073_741_824,
    "TB": 1_000_000_000_000, "terabyte": 1_000_000_000_000, "terabytes": 1_000_000_000_000,
    "TiB": 1_099_511_627_776, "tebibyte": 1_099_511_627_776, "tebibytes": 1_099_511_627_776,
    # S21.2: the spec's powers-of-10 list runs through yottabyte (HOCON.md
    # L1365); Lightbend recognises every unit (magnitudes past the Java long
    # range raise its own out-of-range error, matching our 2^53 guard below).
    "PB": 10**15, "petabyte": 10**15, "petabytes": 10**15,
    "PiB": 1_024**5, "pebibyte": 1_024**5, "pebibytes": 1_024**5,
    "EB": 10**18, "exabyte": 10**18, "exabytes": 10**18,
    "EiB": 1_024**6, "exbibyte": 1_024**6, "exbibytes": 1_024**6,
    "ZB": 10**21, "zettabyte": 10**21, "zettabytes": 10**21,
    "ZiB": 1_024**7, "zebibyte": 1_024**7, "zebibytes": 1_024**7,
    "YB": 10**24, "yottabyte": 10**24, "yottabytes": 10**24,
    "YiB": 1_024**8, "yobibyte": 1_024**8, "yobibytes": 1_024**8,
    # S21.3 — two-letter binary prefixes (Ki = KiB = 1024; HOCON.md L1376).
    # Lightbend probe (1.4.6, 2026-08-18): `1Pi`/`1Ei` parse; Zi/Yi follow the
    # same table (magnitudes past the long range only raise its range error).
    "Ki": 1_024, "Mi": 1_024 ** 2, "Gi": 1_024 ** 3, "Ti": 1_024 ** 4,
    "Pi": 1_024 ** 5, "Ei": 1_024 ** 6, "Zi": 1_024 ** 7, "Yi": 1_024 ** 8,
    # S21.4 — single-letter abbreviations → powers of two (java -Xmx convention).
    "K": 1_024, "k": 1_024,
    "M": 1_024 ** 2, "m": 1_024 ** 2,
    "G": 1_024 ** 3, "g": 1_024 ** 3,
    "T": 1_024 ** 4, "t": 1_024 ** 4,
    "P": 1_024 ** 5, "p": 1_024 ** 5,
    "E": 1_024 ** 6, "e": 1_024 ** 6,
    "Z": 1_024 ** 7, "z": 1_024 ** 7,
    "Y": 1_024 ** 8, "y": 1_024 ** 8,
}

_OUTPUT_BYTE_UNITS: dict[str, float] = {
    # OUTPUT-unit API tokens (see the ByteUnit note above) — not config-text
    # spellings, so 'KB' here is intentional and unaffected by the S21 case
    # alignment. Deliberately narrower than the INPUT table: `output_unit` is
    # a py-side convenience (ts parity), and results at or above 2^53 bytes
    # are unrepresentable anyway, so PB+ output denominations are not offered.
    "B": 1, "KB": 1_000, "KiB": 1_024, "MB": 1_000_000, "MiB": 1_048_576,
    "GB": 1_000_000_000, "GiB": 1_073_741_824, "TB": 1_000_000_000_000, "TiB": 1_099_511_627_776,
}

# JS Number.MAX_SAFE_INTEGER = 2^53 - 1. Kept for parity with the ts.hocon
# overflow guard even though Python ints are unbounded.
_MAX_SAFE_INTEGER = 2 ** 53 - 1


def parse_bytes(value: str, output_unit: ByteUnit | None = None) -> float:
    unit_out = output_unit if output_unit is not None else "B"
    split = _split_unit_value(value)
    if split is None:
        return math.nan
    num, unit = split
    divisor = _OUTPUT_BYTE_UNITS.get(unit_out)
    if divisor is None:
        return math.nan
    # E20: exact product, then truncate toward zero (Lightbend
    # BigDecimal.toBigInteger), then convert to the output unit, rounding once.
    # S18.1 + S18.4: a bare number (no unit) is bytes.
    if unit == "":
        mult: float = 1
    else:
        # Exact, case-sensitive match — Lightbend's unit table is case-sensitive
        # (`kB` parses, `KB`/`kb`/`Megabytes` are errors), so no case folding.
        found = _BYTE_UNITS.get(unit)
        if found is None:
            return math.nan
        mult = found
    # Every unit is at least one byte, so a count of 1e16 or more is past 2^53
    # whatever the unit: reject it before any arithmetic on a huge number.
    if num.is_infinite() or (
        not num.is_zero() and num.adjusted() >= len(str(_MAX_SAFE_INTEGER))
    ):
        raise OverflowError("byte size overflows representable range (max 2^53-1 bytes)")
    # Enough precision for the whole product, so nothing rounds before the
    # truncation (0.999…9kB with any number of nines is 999 bytes, not 1000).
    num_bytes_d = _context(num, 30).multiply(num, _dec(mult))  # factor ≤ 25 digits
    if num_bytes_d.copy_abs() >= _MAX_SAFE_INTEGER + 1:  # copy_abs: no rounding
        raise OverflowError("byte size overflows representable range (max 2^53-1 bytes)")
    num_bytes = int(num_bytes_d)  # toward zero: 1.0009kB is 1000, not 1001
    if unit_out == "B":
        return num_bytes
    out = Decimal(num_bytes)
    return _to_float(_context(out, _FLOAT_GUARD_DIGITS).divide(out, _dec(divisor)))


# "missing-unit" is not a reader's problem: the value reads, but the caller
# asked for its unit to be written (a marker's ``require_unit``).
UnitProblem = Literal["invalid", "negative", "overflow", "missing-unit"]

# The unit systems' names, as they appear in error messages.
UNIT_DURATION = "duration"
UNIT_BYTE_SIZE = "byte size"
UNIT_PERIOD = "period"


class UnitReadError(ValueError):
    """A unit value its reader rejects.

    ``what`` names the unit system (``"duration"`` / ``"byte size"`` /
    ``"period"``), ``problem`` says why, and ``raw`` is the text that was read.
    The reader does not know the key path; callers attach it with
    :meth:`describe`. A ``ValueError`` so that validators which wrap value
    errors (Pydantic) report it with their own location.

    A ``"missing-unit"`` message leaves the value out: the value reads, so the
    message is all a reader of the log needs, and a value set under the wrong
    key can be a secret.
    """

    def __init__(self, what: str, problem: UnitProblem, raw: str) -> None:
        self.what = what
        self.problem: UnitProblem = problem
        self.raw = raw
        super().__init__(self.describe())

    def describe(self, path: str | None = None) -> str:
        at = f" at {path}" if path is not None else ""
        if self.problem == "missing-unit":
            return f"{self.what} must name its unit{at}"
        if self.problem == "negative":
            return f"{self.what} must be non-negative{at}: {self.raw!r}"
        if self.problem == "overflow":
            return f"{self.what} overflows the representable range{at}: {self.raw!r}"
        return f"invalid {self.what}{at}: {self.raw!r}"


def is_duration_unit(unit: str) -> bool:
    """Whether ``unit`` is an output unit ``read_duration`` accepts."""
    return unit in _OUTPUT_DURATION_UNITS


def is_byte_unit(unit: str) -> bool:
    """Whether ``unit`` is an output unit ``read_bytes`` accepts."""
    return unit in _OUTPUT_BYTE_UNITS


def read_duration(raw: str, unit: DurationUnit | None = None) -> float:
    """A HOCON duration in ``unit`` (default ms). Raises :class:`UnitReadError`,
    including when the duration is past the float range (E21: never ±inf)."""
    result = parse_duration(raw, unit)
    if math.isnan(result):
        raise UnitReadError(UNIT_DURATION, "invalid", raw)
    if math.isinf(result):
        raise UnitReadError(UNIT_DURATION, "overflow", raw)
    return result


def read_timedelta(raw: str) -> timedelta:
    """A HOCON duration as a ``timedelta``. Raises :class:`UnitReadError`,
    including when the duration is past ``timedelta``'s range."""
    ms = read_duration(raw)
    try:
        return timedelta(milliseconds=ms)
    except OverflowError:
        raise UnitReadError(UNIT_DURATION, "overflow", raw) from None


def read_bytes(raw: str, unit: ByteUnit | None = None) -> float:
    """A non-negative HOCON byte size in ``unit`` (default bytes). Raises
    :class:`UnitReadError`."""
    try:
        result = parse_bytes(raw, unit)
    except OverflowError:
        raise UnitReadError(UNIT_BYTE_SIZE, "overflow", raw) from None
    if math.isnan(result):
        raise UnitReadError(UNIT_BYTE_SIZE, "invalid", raw)
    if result < 0:
        raise UnitReadError(UNIT_BYTE_SIZE, "negative", raw)
    return result


def read_period(raw: str) -> tuple[int, int, int]:
    """A HOCON period as ``(years, months, days)``. Raises :class:`UnitReadError`."""
    parsed = parse_period(raw)
    if parsed is None:
        raise UnitReadError(UNIT_PERIOD, "invalid", raw)
    return parsed
