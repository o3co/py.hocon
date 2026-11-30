"""The xx.hocon directories ``make testdata`` fetches: a suite that reads one
fails when it is missing or empty. It never skips, and never runs zero cases.

A fresh clone without ``make testdata``, or a CI fetch that broke or left a
directory out, must turn the run red. A skip would let it pass, and so would a
``parametrize`` over an empty glob, which pytest reports as one "empty
parameter set" skip.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

_REPO = Path(__file__).parent.parent

NO_CASES = "collected no cases from the fetched testdata: run `make testdata`"


def _shown(d: Path) -> str:
    try:
        return d.relative_to(_REPO).as_posix()
    except ValueError:
        return str(d)


def absence(*dirs: Path, pattern: str = "*") -> str | None:
    """Why the fetched ``dirs`` cannot be read: the first one that is missing,
    or that holds no file matching ``pattern`` (by default, no file at all) at
    any depth. None when every one can be read."""
    for d in dirs:
        if not d.is_dir():
            return f"{_shown(d)} is missing: run `make testdata`"
        if not any(p.is_file() for p in d.rglob(pattern)):
            what = "is empty" if pattern == "*" else f"holds no {pattern} file"
            return f"{_shown(d)} {what}: run `make testdata`"
    return None


def require(why: str | None) -> None:
    """Fail the calling test with ``why``, an :func:`absence` result, unless it is None."""
    if why is not None:
        pytest.fail(why, pytrace=False)


def parametrize(
    argnames: str | Sequence[str],
    argvalues: Sequence[Any],
    why: str | None,
    **kwargs: Any,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """``pytest.mark.parametrize`` over cases read from fetched directories.

    When ``why`` (an :func:`absence` result) is not None, or the cases came out
    empty, the test is collected once, without parameters, and fails with that
    message, instead of becoming pytest's "empty parameter set" skip. Marks
    already on the test are kept."""
    failure = why if why is not None else (None if argvalues else NO_CASES)
    if failure is None:
        return pytest.mark.parametrize(argnames, argvalues, **kwargs)

    def collapse(fn: Callable[..., Any]) -> Callable[..., Any]:
        def failing(*_: object) -> None:
            pytest.fail(failure, pytrace=False)

        for attr in ("__name__", "__qualname__", "__module__", "__doc__", "pytestmark"):
            if hasattr(fn, attr):
                setattr(failing, attr, getattr(fn, attr))
        return failing

    return collapse
