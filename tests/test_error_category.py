"""tools/error_category.py, the one mapping of py.hocon's errors onto xx.hocon's
error categories (resolution-model §0), on the errors py.hocon raises: each
category, and errors that match none."""

from __future__ import annotations

from collections.abc import Callable

import error_category
import pytest

import hocon
from hocon import ConfigError, NotResolvedError, ParseError, ResolutionLimitError, ResolveError


def _raised(f: Callable[[], object]) -> BaseException:
    with pytest.raises(Exception) as e:
        f()
    return e.value


@pytest.mark.parametrize(
    "err,want",
    [
        (_raised(lambda: hocon.parse("a = {")), "ParseError"),
        (_raised(lambda: hocon.parse("a = ${missing}")), "ResolveError"),
        (_raised(lambda: hocon.parse("a = ${b}\nb = ${a}")), "CycleError"),
        (_raised(lambda: hocon.parse("a = [1]\nb = ${a} x")), "TypeError"),
        (_raised(lambda: hocon.parse("[1, 2]")), "TypeError"),
        (_raised(lambda: hocon.parse("a = {}").get_string("a")), "TypeError"),
        (NotResolvedError("a"), "NotResolved"),
        (ResolutionLimitError("resolution limit exceeded", "", 0, 0), "ResolutionLimit"),
        (_raised(lambda: hocon.parse('include required("nope-xx153.conf")')), "ParseError"),
        (
            _raised(lambda: hocon.parse("a = ${b}\nb = ${a}", origin_description="svc: app.conf")),
            "CycleError",
        ),
    ],
)
def test_category(err: BaseException, want: str) -> None:
    assert error_category.category(err) == want


@pytest.mark.parametrize(
    "err",
    [
        # a missing path (Lightbend Missing), a null (Lightbend Null, a Missing)
        _raised(lambda: hocon.parse("a = 1").get_string("b")),
        _raised(lambda: hocon.parse("a = null").get_string("a")),
        ResolveError("internal: circular substitution: ${a}", "", 0, 0),
        ParseError("internal: x", 1, 1),
        ResolveError("something else", "", 0, 0),
        ConfigError("something else", ""),
        ValueError("could not resolve substitution: ${a}"),
    ],
)
def test_no_category(err: BaseException) -> None:
    assert error_category.category(err) is None
