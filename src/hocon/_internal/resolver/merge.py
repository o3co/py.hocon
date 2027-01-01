"""The two ways values combine (xx.hocon ``docs/resolution-model.md``).

- :func:`fallback` (§2.1) puts one stack on top of another. Repeated
  assignment, dotted paths, includes, the stack walk (§3.2 W5), object
  concatenation and ``with_fallback`` (§8.3) all use it. While resolving, an
  object merge is the lazy :class:`Overlay` of §10.2; at parse time (and in
  ``with_fallback``) it is a plain merged :class:`.values.Obj`.
- :func:`join` / :func:`consolidate` (§1.3) join the pieces of a value
  concatenation, at parse time (§1.4) and when a concatenation resolves.

They never mutate their inputs, and they keep slot identity wherever the spec
says a slot is kept. The exceptions are the private lists of :func:`fold_into`
and the parse-time writes, :func:`write` and :func:`merge_included`: the
parser owns every object and stack it builds, so it applies ``fallback`` in
place (§10.2 item 8). A stack it writes on top of is a ``deque`` until
:func:`.values.freeze` turns it back into a list, once, when the tree is done.
"""

from __future__ import annotations

import re
import unicodedata
from collections import deque
from collections.abc import Collection, Iterable, Iterator
from typing import cast

from ...errors import ResolveError
from .substituted import Substituted
from .values import (
    Concat,
    Lst,
    Obj,
    Patch,
    Path,
    Scalar,
    Slot,
    Stack,
    Subst,
    Unresolved,
    Val,
    carries_stack,
    field_resolved,
    is_inert,
    is_resolved,
    stack_ignores_fallbacks,
)

__all__ = [
    "Overlay",
    "consolidate",
    "fallback",
    "fold_entries",
    "fold_into",
    "is_whitespace_string",
    "join",
    "join_objects",
    "merge_included",
    "push_top",
    "write",
]


def fallback(
    top: Stack, existing: Stack | None, *, synth: bool, receiver_first: bool = False
) -> Stack:
    """§2.1 ``fallback(top, existing)``: the first rule that matches.

    ``synth`` is True while resolving: an object merge is then an
    :class:`Overlay` (§10.2) whose merged keys are synthesized slots (§3.5).
    ``receiver_first`` is the key order of ``with_fallback`` (§8.3): the top's
    keys first at every level merged by the call. Otherwise the order is the
    parse-time document order (the existing keys first).
    """
    if existing is None:  # F1
        return top
    if stack_ignores_fallbacks(top):  # F2: everything below is dropped, never evaluated
        return top
    if len(top) > 1:  # F3 (either may be a parse-time deque, see write)
        return [*top, *existing]
    t = top[0]
    if len(existing) > 1 or isinstance(existing[0], (Subst, Concat, Unresolved)):  # F4
        return [t, *existing]
    e = existing[0]
    if isinstance(t, Obj) and isinstance(e, Obj):  # F5
        if synth:
            return [Overlay([t, e])]
        return [_merge_obj(t, e, receiver_first)]
    if isinstance(t, Obj):  # F6 (t is not flagged here: F2 caught that)
        if is_resolved(t):
            return [_flagged(t)]
        return [t, *existing]
    return [t, *existing]  # F7


def _flagged(t: Obj) -> Obj:
    """``t`` with the flag set (F6)."""
    if isinstance(t, Overlay):
        copy = Overlay(t.layers, True)
        copy.chain = t.chain  # the same fields, the per-join merges (F6)
        return copy
    return Obj(t.fields, True, frozen=t.frozen)


def fold_into(st: Stack, nxt: Stack) -> Stack:
    """``fallback(st, nxt)`` for a private list ``st`` (§10.2): F3 / F4
    extend it in place."""
    if stack_ignores_fallbacks(st):
        return st
    if (
        len(st) > 1
        or len(nxt) > 1
        or isinstance(nxt[0], (Subst, Concat, Unresolved))
        or isinstance(st[0], (Subst, Concat, Unresolved))
    ):
        st.extend(nxt)
        return st
    return list(fallback(st, nxt, synth=True))


def fold_entries(entries: Stack) -> Stack:
    """The left fold ``m := [e0]; m := fallback(m, [e])`` over ``entries``
    (§4.2 substitute), extending ``m`` in place (§10.2)."""
    m: Stack = [entries[0]]
    for v in entries[1:]:
        if stack_ignores_fallbacks(m):  # F2: nothing below is kept
            break
        if len(m) > 1 or isinstance(m[0], (Subst, Concat, Unresolved)):  # F3 / F4
            m.append(v)
        else:
            m = list(fallback(m, [v], synth=True))
    return m


def _merge_obj(t: Obj, e: Obj, receiver_first: bool) -> Obj:
    """``merge(t, e)`` at parse time or in ``with_fallback``: a key in both
    gets a new slot holding ``fallback(t.k, e.k)``; a key in one keeps that
    same slot, and so does a key whose top stack ignores fallbacks (F2 returns
    it unchanged). The flag is ``e``'s. The result is not frozen yet: the
    builder (or ``with_fallback``) freezes the finished tree."""
    out: dict[str, Slot] = {}
    first, second = (t, e) if receiver_first else (e, t)
    for k, s in first.fields.items():
        other = second.fields.get(k)
        if other is None:
            out[k] = s
            continue
        ts, es = (s, other) if receiver_first else (other, s)
        stack = fallback(ts.stack, es.stack, synth=False, receiver_first=receiver_first)
        out[k] = ts if stack is ts.stack else Slot(k, stack, es.path)
    for k, s in second.fields.items():
        if k not in out:
            out[k] = s
    return Obj(out, e.flag, frozen=False)


class Overlay(Obj):
    """§10.2 lazy merge of objects built while resolving: ``layers``, top
    first, merged with the §2.1 rules only on demand.

    :meth:`get_field` folds one key's stacks top-down and stops at the first
    stack that ignores fallbacks (F2). A key that one layer alone supplies
    keeps that layer's slot; any other key is a synthesized slot (§3.5). The
    key set and :attr:`fields` are built only when the object is iterated.
    The flag is the bottom layer's (F5), unless set (F6).
    """

    __slots__ = ("_cache", "_keys", "_kref", "_set_flag", "chain", "layers")

    def __init__(self, layers: Iterable[Obj], flag: bool | None = None) -> None:
        super().__init__(None)
        self._fields = None  # built on first iteration
        # A deque: ``consolidate`` adds layers on top one by one (push_top).
        self.layers: deque[Obj] = deque(layers)
        self._set_flag = flag
        # True for the overlay one concatenation's object joins build (§1.3
        # rule 1, ``consolidate``): its fields are folded join by join.
        self.chain = False
        self._cache: dict[str, Slot | None] = {}
        # §10.2 item 6: the key list, once listed; or, for an overlay that an
        # outer one walked first, its keys as a prefix of the outer list.
        self._keys: list[str] | None = None
        self._kref: tuple[list[str], int] | None = None

    def _changed(self) -> None:
        self._cache = {}
        self._fields = None
        self._res = self._car = None
        self._keys = self._carl = self._kref = None
        self._inert = None

    @property
    def flag(self) -> bool:
        return self.layers[-1].flag if self._set_flag is None else self._set_flag

    def append(self, layer: Obj) -> None:
        """Add a bottom layer. Only while the walk that made this overlay
        still owns it (§3.2 W5: one overlay per walk)."""
        self.layers.append(layer)
        self._changed()

    def push_top(self, layer: Obj) -> None:
        """Add a top layer. Only while the concatenation that made this
        overlay still owns it (``consolidate``)."""
        self.layers.appendleft(layer)
        self._changed()

    def get_field(self, k: str) -> Slot | None:
        if self._fields is not None:
            return self._fields.get(k)
        if k in self._cache:
            return self._cache[k]
        if self.chain:
            # §1.3 rule 1, §10.2 item 1: the layers are the objects one
            # concatenation joined, top first, and each join folds the new
            # object over the result so far, as an overlay per join would: the
            # slots down to the first layer whose own stack ignores fallbacks
            # (F2: no layer below it is asked), then folded bottom up, item 9's
            # skip judged against the joining object's own entries only. The
            # fold is written out here, not called, to keep the frames.
            found: list[Slot] = []
            for layer in self.layers:
                f = layer.get_field(k)
                if f is None:
                    continue
                found.append(f)
                if stack_ignores_fallbacks(f.stack):
                    break
            got: Slot | None = None
            for f in reversed(found):
                if got is None:
                    got = f
                    continue
                fs = f.stack
                if not any(isinstance(x, Unresolved) for x in fs):
                    mine = {id(x): x for x in fs}
                    if all(mine.get(id(x)) is x and is_inert(x) for x in got.stack):
                        got = f  # §10.2 item 9: an inert value folded under itself
                        continue
                got = Slot(k, fold_into(list(fs), got.stack), f.path, True)
            self._cache[k] = got
            return got
        # Each layer in turn, top first, until the fold stops (F2). The fold
        # step is written out here, not called (it is _Fold.add's, which
        # _fold_all uses): a nested overlay costs one frame per level, and a
        # call at the leaf would cost a level of nesting.
        first: Slot | None = None
        st: Stack = []
        # §10.2 item 9: every entry folded so far, by identity, and whether a
        # value kept unresolved was met.
        seen: dict[int, Val] = {}
        kept = False
        owned = False
        for layer in self.layers:
            f = layer.get_field(k)
            if f is None:
                continue
            fs = f.stack
            if first is None:
                first, st = f, fs
            elif not kept and _folded_already(fs, seen):
                # §10.2 item 9: a layer whose stack holds only inert entries
                # already in the fold (the field entries two §5.5 wrappers of
                # one object share, say) adds nothing.
                continue
            else:
                if not owned:
                    st, owned = list(st), True
                st = fold_into(st, fs)
            for x in fs:
                seen[id(x)] = x
            kept = kept or any(isinstance(x, Unresolved) for x in fs)
            if stack_ignores_fallbacks(st):
                break
        r = None if first is None else first if not owned else Slot(k, st, first.path, True)
        self._cache[k] = r
        return r

    def _fold_all(self) -> dict[str, Slot | None]:
        """Every key's folded slot not cached yet, for ``fields`` (py.hocon#88). One
        pass down the layers, top first, with the same fold as
        :meth:`get_field`, so a key stops being asked for exactly where its
        fold stops. A layer whose keys are known for less than asking it
        costs (:func:`_known_keys`) is asked only for the open keys it has,
        by walking whichever is smaller, its keys or the open ones; any other
        layer is asked for the open keys, as a lookup of each would ask it.
        So no layer costs more here than the lookups would (a layer met
        again reuses what was found for it)."""
        # A key whose first slot already ignores fallbacks is that slot (the
        # fold stops there, keeping it); any other key has a _Fold.
        done: dict[str, Slot | None] = {}
        folds: dict[str, _Fold] = {}
        chain = self.chain
        chains: dict[str, list[Slot]] = {}  # a chain's slots per key, top first
        open_keys = {k for k in self.field_keys() if k not in self._cache}
        # Per object, what _known_keys found (the layers hold every object
        # for the pass, so an id is not reused).
        known: dict[int, Collection[str] | None] = {}
        for layer in self.layers:
            if not open_keys:
                break
            base = layer
            while isinstance(base, Substituted):  # a wrapper has its base's keys
                base = base.base
            own: Collection[str] | None = base._fields
            if own is None and len(open_keys) > 1 and isinstance(base, Overlay):
                # One open key: asking for it is a lookup, no dearer.
                if id(base) in known:
                    own = known[id(base)]
                else:
                    own = known[id(base)] = _known_keys(base, len(open_keys))
            keys: Iterable[str]
            if own is None:
                keys = list(open_keys)
            elif len(own) <= len(open_keys):
                keys = list(own)
            else:
                keys = [k for k in open_keys if k in own]
            for k in keys:
                if k not in open_keys:
                    continue
                f = layer.get_field(k)
                if f is None:
                    continue
                if chain:
                    # get_field's chain fold: collected down to the first
                    # layer whose own stack ignores fallbacks, folded below.
                    if stack_ignores_fallbacks(f.stack):
                        open_keys.discard(k)
                    found = chains.get(k)
                    if found is None:
                        chains[k] = [f]
                    else:
                        found.append(f)
                    continue
                fold = folds.get(k)
                if fold is None:
                    if stack_ignores_fallbacks(f.stack):
                        done[k] = f
                        open_keys.discard(k)
                        continue
                    fold = folds[k] = _Fold()
                if fold.add(f):
                    open_keys.discard(k)
        for k, fold in folds.items():
            done[k] = fold.result(k)
        for k, found in chains.items():
            done[k] = _chain_fold(k, found)
        return done

    def field_keys(self) -> list[str]:
        """Bottom layer first, so existing keys keep their position (F5).

        §10.2 item 6: one walk through the layers, kept. A §5.5 wrapper is
        walked through to its base (it has exactly its base's keys), so no
        wrapper builds a field map; a layer met twice is walked once; a nested
        overlay whose keys are known is not walked again. A nested overlay
        walked first (nothing listed before it) leaves its keys as a prefix
        of this list, so it records that prefix instead of a copy: no walk
        repeats, and no list is copied per level."""
        if self._keys is not None:
            return self._keys
        if self._kref is not None:
            outer, n = self._kref
            self._keys = outer[:n]
            return self._keys
        out: list[str] = []
        seen: set[str] = set()
        done: set[int] = set()

        def add(keys: Iterable[str]) -> None:
            for k in keys:
                if k not in seen:
                    seen.add(k)
                    out.append(k)

        def walk(o: Obj) -> None:
            while isinstance(o, Substituted):
                o = o.base
            if id(o) in done:
                return
            done.add(id(o))
            if not isinstance(o, Overlay):
                add(o.field_keys() if isinstance(o, Patch) else o.fields)
                return
            if o is not self and (o._keys is not None or o._kref is not None):
                add(o.field_keys())
                return
            first = not out
            for layer in reversed(o.layers):
                walk(layer)
            if first and o is not self:
                o._kref = (out, len(out))

        walk(self)
        self._keys = out
        return out

    def nkeys(self) -> int:
        return len(self.field_keys())

    @property
    def fields(self) -> dict[str, Slot]:
        if self._fields is None:
            # Listed from this frame: the key walk recurses through nested
            # overlays, and started a frame deeper it would cost a level of
            # nesting.
            keys = self.field_keys()
            folds = self._fold_all()
            fields: dict[str, Slot] = {}
            for k in keys:
                if k in self._cache:
                    s = self._cache[k]
                else:
                    s = self._cache[k] = folds[k]
                assert s is not None
                fields[k] = s
            self._fields = fields
        return self._fields

    def unresolved_keys(self) -> Iterator[str]:
        """§10.2 item 5: a key resolved in every layer that has it is
        resolved in the merge (F2 / F5 / F6 keep it so), so only the keys
        some layer has unresolved are merged and looked at. A resolved layer
        has nothing to give, and a layer met twice (an object merged with
        itself) is looked at once, so a nested overlay is never walked twice."""
        seen: set[str] = set()
        met: set[int] = set()
        for layer in self.layers:
            if id(layer) in met or layer.is_resolved():
                continue
            met.add(id(layer))
            for k in layer.unresolved_keys():
                if k in seen:
                    continue
                seen.add(k)
                s = self.get_field(k)
                if s is not None and not field_resolved(s):
                    yield k

    def is_resolved(self) -> bool:
        if self._res is None:
            self._res = all(layer.is_resolved() for layer in self.layers) or (
                next(self.unresolved_keys(), None) is None
            )
        return self._res

    def carries(self) -> bool:
        if self._car is None:
            self._car = self.flag or next(self.carrying(), None) is not None
        return self._car

    def carrying(self) -> Iterator[str]:
        """§10.2 item 7, without a field map. Exact: the fold itself can flag
        a child (F6), so each candidate's merged field is looked at. A key
        that only the widest layer holds keeps that layer's slot, so it
        carries exactly when it carries there; the candidates are that
        layer's carrying keys and every key of the other layers. The widest
        layer is chosen by key count (a patch or a §5.5 wrapper counts its
        base's keys without listing them). Once per overlay."""
        if self._carl is None:
            widest = max(self.layers, key=lambda layer: layer.nkeys())
            cand: list[str] = []
            seen: set[str] = set()
            for layer in self.layers:
                for k in layer.carrying() if layer is widest else layer.field_keys():
                    if k not in seen:
                        seen.add(k)
                        cand.append(k)
            out: list[str] = []
            for k in cand:
                s = self.get_field(k)
                if s is not None and carries_stack(s.stack):
                    out.append(k)
            self._carl = out
        return iter(self._carl)


def _unwrap(o: Obj) -> Obj:
    """A §5.5 wrapper's base: it has exactly its base's keys."""
    while isinstance(o, Substituted):
        o = o.base
    return o


def _known_keys(base: Overlay, n_open: int) -> Collection[str] | None:
    """A nested overlay's keys, when knowing them costs less than asking it
    for the ``n_open`` open keys, else None (py.hocon#88, for ``_fold_all``).

    Its keys are its layers' keys: known when every layer's field map is
    built, at the cost of those maps (each object counted once); asking it
    for a key it lacks asks each of its layers. Its keys are not listed
    otherwise: listing a nested overlay costs its own keys, per layer, which
    a lookup need not."""
    maps: dict[int, dict[str, Slot]] = {}
    for sub in base.layers:
        b = _unwrap(sub)
        if b._fields is None:
            return None
        maps[id(b)] = b._fields
    if sum(len(m) for m in maps.values()) >= n_open * len(base.layers):
        return None
    if len(maps) == 1:
        return next(iter(maps.values()))
    union: set[str] = set()
    for m in maps.values():
        union.update(m)
    return union


def _chain_fold(k: str, found: list[Slot]) -> Slot | None:
    """A concatenation's overlay's fold of ``k`` from its slots, top first,
    down to the first whose stack ignores fallbacks: the joins bottom up,
    item 9's skip judged against the joining object's entries only. The same
    as :meth:`Overlay.get_field`'s chain branch, for ``_fold_all``."""
    got: Slot | None = None
    for f in reversed(found):
        if got is None:
            got = f
            continue
        fs = f.stack
        if not any(isinstance(x, Unresolved) for x in fs):
            mine = {id(x): x for x in fs}
            if all(mine.get(id(x)) is x and is_inert(x) for x in got.stack):
                got = f  # §10.2 item 9: an inert value folded under itself
                continue
        got = Slot(k, fold_into(list(fs), got.stack), f.path, True)
    return got


class _Fold:
    """One key's fold down an overlay's layers, top first (§2.1), for
    :meth:`Overlay._fold_all`: the same step as :meth:`Overlay.get_field`'s
    loop, which writes it out to keep its frames. A key that one layer alone
    supplies keeps that layer's slot; any other key is a synthesized slot
    (§3.5)."""

    __slots__ = ("first", "kept", "owned", "seen", "st")

    def __init__(self) -> None:
        self.first: Slot | None = None
        self.st: Stack = []
        # §10.2 item 9: every entry folded so far, by identity, and whether a
        # value kept unresolved was met.
        self.seen: dict[int, Val] = {}
        self.kept = False
        self.owned = False

    def add(self, f: Slot) -> bool:
        """Fold ``f`` (the next layer's slot) below what is folded so far.
        True once the folded stack ignores fallbacks (F2): nothing below it
        is kept, so no further layer is asked."""
        fs = f.stack
        if self.first is None:
            self.first, self.st = f, fs
        elif not self.kept and _folded_already(fs, self.seen):
            # §10.2 item 9: a layer whose stack holds only inert entries
            # already in the fold (the field entries two §5.5 wrappers of
            # one object share, say) adds nothing.
            return False
        else:
            if not self.owned:
                self.st, self.owned = list(self.st), True
            self.st = fold_into(self.st, fs)
        for x in fs:
            self.seen[id(x)] = x
        self.kept = self.kept or any(isinstance(x, Unresolved) for x in fs)
        return stack_ignores_fallbacks(self.st)

    def result(self, k: str) -> Slot | None:
        first = self.first
        if first is None:
            return None
        return first if not self.owned else Slot(k, self.st, first.path, True)


def _folded_already(st: Stack, seen: dict[int, Val]) -> bool:
    """Every entry of ``st`` is inert and already in the fold, the same
    instance (§10.2 item 9)."""
    if len(st) == 1:  # the common case, without generators
        x = st[0]
        return seen.get(id(x)) is x and is_inert(x)
    return all(seen.get(id(x)) is x and is_inert(x) for x in st)


def merge_included(obj: Obj, included: Obj, path: Path) -> None:
    """§2.2 include: each key of the included root, in its order, goes on top
    of the including object's stack for that key; new keys are appended."""
    for k, s in included.fields.items():
        write(obj, k, s.stack, path)


def write(obj: Obj, k: str, top: Stack, path: Path) -> None:
    """§2.2 at parse time: ``stack(k) := fallback(top, stack(k))`` in
    ``obj``, the object being built at ``path``, without copying (§10.2 item
    8). The rules are :func:`fallback`'s, and so is the result; they read
    only the existing stack's top entry and its length.

    - F3 / F4 (and F6 with an unresolved object, F7) put ``top`` on top of
      the existing stack in place: it becomes a ``deque`` the first time.
    - F5 merges the new object into the existing one, key by key, through
      this same function.

    Only what the parser built is written in place: an object that is not
    the parser's (``frozen``: an included file's tree, a ``.properties``
    value) is copied once, shallowly, before a write merges into it, and a
    list stack is never mutated (it may be an included file's). Every other
    stack and object is the parser's alone: a value goes into one stack, and
    an object concatenation joined while parsing (§1.4) merges copies with
    :func:`fallback`, whose pieces are then dropped.
    """
    ex = obj.fields.get(k)
    if ex is None:
        obj.fields[k] = Slot(k, top, (*path, k))
        return
    st = ex.stack
    if stack_ignores_fallbacks(top):  # F2: everything below is dropped
        ex.stack = top
        return
    if len(top) > 1 or len(st) > 1 or isinstance(st[0], (Subst, Concat, Unresolved)):  # F3 / F4
        push_top(ex, top)
        return
    t, e = top[0], st[0]
    if isinstance(t, Obj) and isinstance(e, Obj):  # F5, into e
        if e.frozen:  # not the parser's: copied once
            e = Obj(
                {kk: Slot(kk, s.stack, s.path, s.synth) for kk, s in e.fields.items()},
                e.flag,
                frozen=False,
            )
            ex.stack = [e]
        for kk, tf in t.fields.items():
            write(e, kk, tf.stack, ex.path)
        return
    if isinstance(t, Obj) and is_resolved(t):  # F6
        ex.stack = [_flagged(t)]
        return
    push_top(ex, top)  # F6 with an unresolved object, F7


def push_top(slot: Slot, top: Stack) -> None:
    """Put ``top`` (top first) on top of ``slot``'s stack, in place."""
    st = slot.stack
    if not isinstance(st, deque):
        # A list may be shared (an included file's stack): copied once into
        # a deque of the parser's own, which freeze() turns back into a list.
        slot.stack = cast("Stack", deque(st))
        st = slot.stack
    cast("deque[Val]", st).extendleft(reversed(top))


# ---------------------------------------------------------------- §1.3 join

_CANONICAL_INT = re.compile(r"(?:0|[1-9][0-9]*)")
_I32_MAX = 2_147_483_647
_I32_DIGITS = len(str(_I32_MAX))
# Java Character.isWhitespace beyond the Unicode separators Zs / Zl / Zp.
_JAVA_WS = frozenset("\t\n\x0b\f\r\x1c\x1d\x1e\x1f")


def _is_whitespace(c: str) -> bool:
    """Lightbend's ``ConfigImplUtil.isWhitespace``: a Java whitespace
    character, or U+00A0, U+2007, U+202F, U+FEFF (§1.3 rule 3)."""
    return c in _JAVA_WS or c == "﻿" or unicodedata.category(c) in ("Zs", "Zl", "Zp")


def is_whitespace_string(v: Val) -> bool:
    """An unquoted string of whitespace only: what §1.3 rule 3 drops after a
    list or an object."""
    return (
        isinstance(v, Scalar)
        and v.is_unquoted_string()
        and all(_is_whitespace(c) for c in v.raw)
    )


def _is_index_key(k: str) -> bool:
    # The length check comes first: int() refuses very long digit strings.
    return len(k) <= _I32_DIGITS and _CANONICAL_INT.fullmatch(k) is not None and int(k) <= _I32_MAX


def _index_key_undecided(o: Obj) -> bool:
    """True for an object that cannot become a list while parsing: an index
    key was assigned more than once and what is below still counts
    (``{0 = 1, 0 = ${?x}}``). A list item holds one value, so the join waits
    until the key is resolved."""
    return any(len(s.stack) > 1 and _is_index_key(k) for k, s in o.fields.items())


def _numeric_obj_to_list(o: Obj, built: bool) -> Lst | None:
    """S15.3–S15.5 numeric-key conversion of an object: the values of the
    canonical non-negative integer keys, in key order. None when no key is
    eligible (an empty object included). When resolving under
    ``allow_unresolved`` a value may be kept unresolved (§8.2); it stays so as
    the item, and a field that kept several entries becomes one unresolved
    item holding them."""
    eligible: list[tuple[int, Val]] = []
    for k, s in o.fields.items():
        if _is_index_key(k):
            st = s.stack
            if len(st) == 1:
                item = st[0]
            else:
                top = next((x for x in st if isinstance(x, Unresolved)), None)
                item = Unresolved(top.value if top is not None else None, stack=list(st))
            eligible.append((int(k), item))
    if not eligible:
        return None
    eligible.sort(key=lambda kv: kv[0])
    return Lst([v for _, v in eligible], built)


def _kind(v: Val) -> str:
    if isinstance(v, Obj):
        return "object"
    if isinstance(v, Lst):
        return "array"
    return "scalar"


def join(
    builder: list[Val],
    right: Val,
    *,
    at_parse: bool,
    line: int = 0,
    col: int = 0,
) -> None:
    """§1.3: join the last built piece with ``right``, in place.

    ``at_parse`` is True for the parse-time consolidation of §1.4. A side that
    is still a substitution (or an object that cannot be converted to a list
    yet) is then left as a separate piece, and the concatenation joins it once
    resolved. When resolving, only a value kept unresolved
    (§8.2: an unresolved substitution, a kept stack or a kept concatenation)
    is left apart: an object or a list that merely holds one is joined as
    any other (rule 0 first), so an object next to a list is a type error
    under ``allow_unresolved`` too (dr49, Lightbend's WrongType).
    """
    left = builder[-1]
    if isinstance(left, (Subst, Concat, Unresolved)) or isinstance(
        right, (Subst, Concat, Unresolved)
    ):
        builder.append(right)  # not joinable yet: kept as its own piece
        return
    # Rule 0: an object next to a list is first converted to a list, a
    # substitution in it becoming an item: each join converts on its own, so
    # the next object does not merge into this one. The object after one that
    # has to wait (_index_key_undecided) is kept apart as well.
    if isinstance(left, Obj) and isinstance(right, Lst):
        if at_parse and _index_key_undecided(left):
            builder.append(right)
            return
        converted = _numeric_obj_to_list(left, not at_parse)
        if converted is None:
            raise _same_kind_error(left, right, line, col)
        left = converted
    elif isinstance(left, Lst) and isinstance(right, Obj):
        if at_parse and _index_key_undecided(right):
            builder.append(right)
            return
        converted = _numeric_obj_to_list(right, not at_parse)
        if converted is None:
            raise _same_kind_error(left, right, line, col)
        right = converted
    if isinstance(left, Obj) and isinstance(right, Obj):  # rule 1: the right piece on top
        if at_parse and len(builder) > 1 and isinstance(builder[-2], (Lst, Obj)):
            # `left` waits to be converted (rule 0): `right` will meet a list too.
            piece: Val | None = right
            if not _index_key_undecided(right):
                piece = _numeric_obj_to_list(right, False)
            if piece is None:
                raise _same_kind_error(builder[-2], right, line, col)
            builder.append(piece)
            return
        st = fallback([right], [left], synth=not at_parse)
        builder[-1] = st[0]
        return
    if isinstance(left, Lst) and isinstance(right, Lst):  # rule 2
        builder[-1] = Lst(left.items + right.items, built=not at_parse)
        return
    # Rule 3: only unquoted whitespace after a list or an object is dropped,
    # at parse time and when resolving alike (E5; Lightbend 1.4.10). Any other
    # text there falls through to rule 4, a type error.
    if isinstance(left, (Lst, Obj)) and is_whitespace_string(right):
        return
    # Rule 4: both are rendered to strings and joined.
    if not isinstance(left, Scalar) or not isinstance(right, Scalar):
        raise _string_concat_error(left, right, line, col)
    builder[-1] = Scalar(left.raw + right.raw, "string", True)


def _string_concat_error(left: Val, right: Val, line: int, col: int) -> ResolveError:
    return ResolveError(
        f"cannot concatenate {_kind(left)} with {_kind(right)}: arrays and objects "
        f"may not appear in string value concatenation (S10.13)",
        "",
        line,
        col,
    )


def _same_kind_error(left: Val, right: Val, line: int, col: int) -> ResolveError:
    return ResolveError(
        f"cannot concatenate {_kind(left)} with {_kind(right)}: value concatenation "
        "requires same-kind operands (S10.4)",
        "",
        line,
        col,
    )


def consolidate(
    pieces: list[Val], *, at_parse: bool, line: int = 0, col: int = 0
) -> list[Val]:
    """§1.3 / §1.4: join ``pieces`` left to right (nested concatenations are
    flattened first). One value remains unless a piece is still unresolved.
    A kept concatenation (§8.2) never reaches here as a piece: the resolver
    flattens it into the enclosing one first."""
    out: list[Val] = []
    own: Overlay | None = None  # an overlay this call made (resolve time)
    for p in pieces:
        flat = p.pieces if isinstance(p, Concat) else [p]
        for q in flat:
            if not out:
                out.append(q)
            elif own is not None and out[-1] is own and isinstance(q, Obj) and not q.flag:
                # Rule 1 again on an overlay this call built: put the right
                # piece on top of the same overlay instead of nesting one
                # overlay per piece (§10.2), so a long `${a} ${b} ${c} …`
                # does not nest the interpreter's stack.
                own.push_top(q)
            else:
                left = out[-1]
                join(out, q, at_parse=at_parse, line=line, col=col)
                made = out[-1]
                if made is not left:  # unchanged (whitespace dropped): still ours
                    # Only an overlay join just built (not an operand) is ours.
                    fresh = made is not q
                    own = made if not at_parse and isinstance(made, Overlay) and fresh else None
                    if own is not None:
                        own.chain = True
    return out


def join_objects(pieces: list[Val], path: Path) -> Obj | None:
    """:func:`consolidate` at parse time for the concatenation at ``path`` when
    it is objects that merge (and the whitespace rule 3 drops), or None when it
    is not. Each piece is written into one object, so N pieces join in O(N)."""
    if not pieces or not isinstance(pieces[0], Obj):
        return None
    if not all(not p.flag if isinstance(p, Obj) else is_whitespace_string(p) for p in pieces):
        return None
    out = Obj({}, frozen=False)
    for p in pieces:
        if isinstance(p, Obj):
            for k, s in p.fields.items():
                write(out, k, s.stack, path)
    return out
