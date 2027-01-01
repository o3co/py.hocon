"""``resolve_with`` (xx.hocon ``docs/resolution-model.md`` §8.4): the
substitutions of a document replaced by the values of a source.

:func:`replace` copies a document with the source's value (or the
environment's) in the place of each substitution. What comes out is a document
of its own, which the resolver resolves as any other; the source is no part of
it, so none of its keys can reach the result.

One kind of substitution is not replaced: a look-back (``a = [1]``, then
``a = ${a} [2]`` or ``a += 2``) reads the document's own earlier assignments of
the field. A substitution is one when it is assigned to a field, alone or in a
concatenation; its path is that field or inside it; and something assigned
earlier may define the field (``x = ${o}``, then ``x.a += 2``, too). Inside an
object or a list (``a = [1]``, then ``a = [${a}]``) it is not: Lightbend reads
the source there.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import NamedTuple

from ...errors import ResolveError
from .env import from_env
from .merge import consolidate, push_top, write
from .values import Concat, Lst, Obj, Path, Scalar, Subst, Val, freeze

__all__ = ["replace"]


def replace(
    document: Obj, source: Obj, env: Mapping[str, str] | None, *, for_later: bool
) -> Obj:
    """``document`` with its substitutions replaced from ``source``, then from
    ``env`` (None: no environment lookup). ``source`` is a resolved tree whose
    objects ignore no fallbacks (§5.5). An optional substitution that neither
    defines is left out, as §1.3 and §3 leave out what is missing.

    To be resolved now, a required substitution that nothing defines is marked
    so, for the resolver not to look it up in the document. ``for_later``, the
    document is kept as what this resolve left (``allow_unresolved``): such a
    substitution stays as written, and the values are written and joined as a
    parse writes and joins them."""
    out = _Replace(source, env, for_later).object(document, (), False)
    freeze(out)
    return out


class _Earlier(NamedTuple):
    """What is assigned to a field before the assignment the walk is in."""

    any: bool
    object: bool  # something that is an object, or may become one


_NOTHING = _Earlier(False, False)


class _Replace:
    def __init__(self, source: Obj, env: Mapping[str, str] | None, for_later: bool) -> None:
        self.source = source
        self.env = env
        self.for_later = for_later

    def object(self, o: Obj, path: Path, is_open: bool) -> Obj:
        """``is_open``: something assigned earlier may define keys of ``o``."""
        out = Obj({}, o.flag, frozen=False)
        for k, s in o.fields.items():
            p = (*path, k)
            for v in reversed(s.stack):
                # An assignment left out is none to look back to.
                slot = out.fields.get(k)
                earlier = (
                    _Earlier(is_open, is_open)
                    if slot is None
                    else _Earlier(True, any(not isinstance(x, (Scalar, Lst)) for x in slot.stack))
                )
                new = self.value(v, p, earlier)
                if new is None:
                    continue
                if (
                    slot is None
                    or self.for_later
                    or (isinstance(new, Obj) and len(slot.stack) == 1 and _is_obj(slot.stack[0]))
                ):
                    write(out, k, [new], path)  # §2.2
                else:
                    push_top(slot, [new])
        return out

    def value(self, v: Val, path: Path, earlier: _Earlier) -> Val | None:
        """``v``, assigned to the field at ``path`` alone or as a piece,
        replaced; or None when it is left out."""
        if isinstance(v, Lst):
            return Lst(self._each(v.items, path, _NOTHING))
        if isinstance(v, Obj):
            return self.object(v, path, earlier.object)
        if isinstance(v, Concat):
            pieces = self._each(v.pieces, path, earlier)
            if not pieces:
                return None
            joined = self._joined(pieces, v) if self.for_later else None
            return Concat(pieces, v.fpath, v.line, v.col) if joined is None else joined
        if isinstance(v, Subst):
            if earlier.any and v.path[: len(path)] == path:
                return v
            return self._subst(v)
        return v

    def _each(self, vs: list[Val], path: Path, earlier: _Earlier) -> list[Val]:
        return [x for x in (self.value(v, path, earlier) for v in vs) if x is not None]

    def _subst(self, s: Subst) -> Val | None:
        """§7.2: the full path, the path as written in an included file, the
        environment."""
        found = self._find(s.path)
        if found is None and s.prefix_len > 0:
            found = self._find(s.path[s.prefix_len :])
        if found is None and self.env is not None:
            found = from_env(self.env, s)
        if found is not None or s.optional:
            return found
        if self.for_later:
            return s
        return Subst(s.path, False, s.prefix_len, s.list_suffix, s.line, s.col, undefined=True)

    def _find(self, path: Path) -> Val | None:
        v: Val = self.source
        for k in path:
            slot = v.get_field(k) if isinstance(v, Obj) else None
            if slot is None:
                return None
            v = slot.stack[0]
        return v

    def _joined(self, pieces: list[Val], c: Concat) -> Val | None:
        """The value ``pieces`` join to (§1.4), or None: a piece is still a
        substitution, or the pieces do not join, an error for the resolver to
        raise if it gets there."""
        if any(isinstance(p, Subst) for p in pieces):
            return None
        try:
            joined = consolidate(pieces, at_parse=True, line=c.line, col=c.col)
        except ResolveError:
            return None
        if len(joined) != 1:
            return None
        # A join shares slots with its pieces, here the source's: frozen, a
        # write on top copies them first.
        freeze(joined[0])
        return joined[0]


def _is_obj(v: Val) -> bool:
    return isinstance(v, Obj)
