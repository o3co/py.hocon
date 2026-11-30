"""py.hocon's errors in the vocabulary of xx.hocon's fixtures.

The error categories of xx.hocon ``docs/resolution-model.md`` §0: the ``Category``
line of an ``.error`` sidecar, the ``category`` of a legacy
``-expected-error.json``, a deferred-resolution scenario's ``errorCategory`` and a
model-corpora record's ``category``. This module is the one place py.hocon's
errors are mapped onto them. Every fixture runner under ``tests/`` and the
differential adapter ``tools/hocon_json.py`` use it, and compare the category
exactly.

py raises an undefined substitution, a cycle, a concatenation of mismatched kinds
(Lightbend's WrongType) and some load-time failures all as a ``ResolveError``.
They are told apart by the start of the message, after the origin description
when one is set (``<origin>: ``, deferred-resolution dr12). An error that matches
no category gives ``None``, which equals no expected category.
"""

from __future__ import annotations

from hocon import (
    ConfigError,
    NotResolvedError,
    ParseError,
    ResolutionLimitError,
    ResolveError,
)
from hocon.errors import PackageLookupError

CYCLE = "CycleError"
RESOLVE = "ResolveError"
TYPE = "TypeError"
NOT_RESOLVED = "NotResolved"
RESOLUTION_LIMIT = "ResolutionLimit"
PARSE = "ParseError"

#: The §0 categories, as the sidecars and scenarios spell them.
CATEGORIES = (CYCLE, RESOLVE, TYPE, NOT_RESOLVED, RESOLUTION_LIMIT, PARSE)

# ResolveErrors raised while loading (includes): §0's parse-error category
# covers load-time failures, a missing required include among them.
_LOAD_TIME = (
    "circular include: ",
    "include depth limit exceeded",
    "required include file not found: ",
)


def _resolve_category(msg: str) -> str | None:
    """The category of a ResolveError's message, from its start."""
    if msg.startswith("circular substitution: ${"):
        return CYCLE
    if msg.startswith("could not resolve substitution: ${"):
        return RESOLVE
    if msg.startswith(("cannot concatenate ", "included file has array at file root")):
        return TYPE
    if msg.startswith(_LOAD_TIME):
        return PARSE
    return None


def category(err: BaseException) -> str | None:
    """The §0 category of an error a parse, a resolve or a getter raises."""
    if isinstance(err, ResolutionLimitError):
        return RESOLUTION_LIMIT
    if isinstance(err, ParseError):
        return PARSE
    if isinstance(err, NotResolvedError):
        return NOT_RESOLVED
    msg = str(err)
    if isinstance(err, PackageLookupError):
        return PARSE
    if isinstance(err, ResolveError):
        c = _resolve_category(msg)
        if c is None and ": " in msg:
            # `<origin>: <message>` when the parse set an origin description
            c = _resolve_category(msg.split(": ", 1)[1])
        return c
    if isinstance(err, ConfigError):
        # An array-root document (S3.5) or a getter's value of another type:
        # Lightbend's WrongType. A missing path (Lightbend's Missing) is none.
        if "rather than object at file root" in msg or msg.startswith("expected "):
            return TYPE
    return None
