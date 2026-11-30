"""Phase 2: resolve the model tree, top down and lazily.

xx.hocon ``docs/resolution-model.md`` §3 (walking stacks, lookup, restricted
resolution), §6 (cycles, with E23 rule 1 in §6.3) and §7.2 (lookup order
and the environment). Views are in :mod:`.views`, the memo in :mod:`.memo`,
and the merge rules in :mod:`.merge`; this module only decides *where* each of
them is consulted and *what* is done with the answer.

A ``${}`` is resolved only when a value is taken out: the root object is
resolved field by field (§3.1), and a substitution resolves only the ancestors
on its path, each restricted to the next key (§3.3, §3.4).
"""

from __future__ import annotations

from collections.abc import Hashable, Sequence
from typing import Literal

from ...errors import NotResolvedError, ResolveError
from .limits import Limits
from .memo import Memo, RawSubstKey
from .merge import Overlay, consolidate, fallback, fold_entries, is_whitespace_string
from .substituted import Substituted
from .types import ResolveOptions
from .utils import path_to_key
from .values import (
    MISSING,
    Concat,
    Lst,
    Missing,
    Obj,
    Partial,
    Patch,
    Path,
    Rest,
    Result,
    Scalar,
    Slot,
    Stack,
    Subst,
    Unresolved,
    Val,
    has_path,
    is_inert,
    is_resolved,
    stack_carries,
    stack_ignores_fallbacks,
    stack_keeps,
)
from .views import ROOT_VIEW, Empty, Substitute, Substitutes, View, ViewKey

__all__ = ["SubstitutionResolver"]

class _ReEntry(Exception):
    """§6.2: a re-entry, on its way out through the cycle's active
    substitution frames (§6.3, E23 rule 1). ``kind`` is ``"marker"`` for an
    active ``(Subst, View)`` needed again (case a) and ``"empty"`` for a
    lookup that reached EMPTY (case b). ``marker`` is, in case (a), the pair
    needed again; ``empty`` is, in case (b), the EMPTY reached (its ``owned``
    substitutions are the frames that end the cycle). ``closing`` is the
    innermost frame, the first to see it, and ``hops`` the frames it has
    passed outward (§10.3: none, and its own marker, is a self re-entry)."""

    def __init__(
        self,
        kind: Literal["marker", "empty"],
        marker: tuple[Hashable, ViewKey] | None = None,
        empty: Empty | None = None,
    ) -> None:
        super().__init__(kind)
        self.kind = kind
        self.marker = marker
        self.empty = empty
        self.closing: Subst | None = None
        self.hops = 0


class _PeekGaveUp(Exception):  # noqa: N818 (internal signal, not an error)
    """Raised by ``_child`` when Lightbend's peek gives up on the key (§11
    J1): the key is not found, and the path stays not found in that view."""


class _KeptValueHides(Exception):  # noqa: N818 (internal signal, not an error)
    """Raised by ``_child`` when a value kept unresolved may hold or hide the
    key (§8.2, J7); ``path`` is the key's slot path."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.path = path


class SubstitutionResolver:
    def __init__(
        self, root: Obj, opts: ResolveOptions, documents: Sequence[Obj] | None = None
    ) -> None:
        self.root = root
        self.opts = opts
        self.memo = Memo()
        self.substitutes = Substitutes(fold_entries)
        # §3.5: a merged leaf rebuilt by another lookup is the same stack,
        # interned by its entry instances (this also keeps them alive).
        self.interned: dict[tuple[int, ...], Stack] = {}
        # §5.5: one Substituted per (value, substitution), holding both.
        self.substituted: dict[tuple[int, int], tuple[Substituted, Obj]] = {}
        # §6.1: the active (Subst, View) pairs.
        self.active: set[tuple[Hashable, ViewKey]] = set()
        # §10.3: the limits after a cycle break. V counts ``documents``, the
        # documents resolved together (default: the root alone).
        self.limits = Limits(
            documents if documents is not None else (root,), opts.origin_description
        )
        self.use_env = opts.use_system_environment is not False
        self.allow_unresolved = bool(opts.allow_unresolved)
        # §5.3 / §11 J7: > 0 while find walks a kept stack again; no full
        # result answers a restricted request then.
        self.raw = 0

    def resolve(self) -> Val:
        """§3.1: the root object, resolved in the root view."""
        return self._resolve_obj(self.root, ROOT_VIEW, None)

    # ---------------------------------------------------------- §3.2 stacks

    def _stack_of(self, slot: Slot, view: View) -> Substitute:
        """§4.1: a slot's stack is its substitute when the view maps it."""
        sub = view.get(slot)
        return slot.stack if sub is None else sub

    # The functions below call each other once per nesting level and per
    # substitution link, so the hot path is kept to few Python frames: the walk
    # is part of _value_of, entries are dispatched directly, and the lookup is
    # part of _resolve_subst. That keeps the depth a document can reach close
    # to what the parser itself allows.

    def _value_of(self, slot: Slot, view: View, restrict: Rest | None) -> Result:
        """§3.2 ``valueOf(slot, view, restrict)``, with the stack memo of §5.3.
        The caller has checked that the slot is not EMPTY in the view."""
        st = self._stack_of(slot, view)
        assert not isinstance(st, Empty)
        below = view.below(slot.path)
        full = self.memo.stack((slot, id(st), below, None))
        if full is not None:
            if restrict is None:
                return full
            # A full result answers a restricted request, except for presence:
            # a path the full result lacks (at any depth) is decided by the
            # restricted walk, on the raw value (J2); and never while a kept
            # stack is walked again (J7).
            if not self.raw and has_path(full, restrict):
                return full
        key = (slot, id(st), below, restrict)
        # A restricted request during the second descent (J7) reads that
        # descent's own memo only, and writes to it.
        raw = self.raw > 0 and restrict is not None
        if restrict is not None:
            hit = self.memo.raw_stack(key) if raw else self.memo.stack(key)
            if hit is not None:
                return hit
        # The walk (W1–W5): the entries top first, each folded under the
        # result so far, until the result ignores fallbacks.
        if slot.synth and len(st) > 1:
            st = self.interned.setdefault(tuple(id(x) for x in st), st)
        merged: Stack | None = None
        # §10.2 item 9: every entry folded so far, by identity (a map, so each
        # step stays O(1)), and whether a value kept unresolved was met.
        seen: dict[int, Val] = {}
        kept = False
        owned = False  # merged is a list of this walk's own
        own: Overlay | None = None  # the walk's own merge overlay (§10.2)
        r: Result
        for i, e in enumerate(st):
            if merged is not None and stack_ignores_fallbacks(merged):  # W1 cut
                break
            if isinstance(e, (Subst, Concat)):
                # W3 look-back: below this entry, the slot shows the rest of its
                # stack (a merged leaf by its path and entries, §3.5). A single
                # entry makes no view.
                inner = view
                if len(st) > 1:
                    inner = view.with_(slot, self.substitutes.get(st, i + 1))
                if isinstance(e, Subst):
                    r = self._resolve_subst(e, inner, restrict)
                else:
                    r = self._resolve_concat(e, inner)
            elif merged is not None and _shadowed(merged, e, kept):  # W2 shadow skip
                continue
            elif isinstance(e, Obj):  # W4 forward
                r = self._resolve_obj(e, view, restrict)
            else:
                r = self._resolve(e, view, restrict)
            if isinstance(r, Missing):  # W5: a missing entry contributes nothing
                continue
            rs = _entries(r)
            if merged is not None and not kept:
                # §10.2 item 9 (normative): an inert entry already folded in
                # this walk, the same written occurrence under the same memo
                # key (the memo hands out the same instance, so identity
                # implements it), adds nothing. Without this, aliases written
                # twice kept both copies at every level (2^n). A value that is
                # not inert is folded again: a look-back below it sees that
                # copy (rv159, rv160). Once a value kept unresolved (§8.2) is
                # met, nothing after it is skipped: the kept form keeps every
                # entry. (The value kept unresolved is not inert, so it is
                # never skipped itself.)
                rs = [x for x in rs if not (seen.get(id(x)) is x and is_inert(x))]
                if not rs:
                    continue
            for x in rs:
                seen[id(x)] = x
            kept = kept or any(isinstance(x, Unresolved) for x in rs)
            if merged is None:
                merged, owned = rs, False
            elif (
                len(merged) == 1
                and len(rs) == 1
                and isinstance(merged[0], Obj)
                and isinstance(rs[0], Obj)
                and not merged[0].flag
            ):
                # F5 object over object: one overlay per walk, extended in place.
                if merged[0] is not own:
                    own = Overlay([merged[0]])
                    merged, owned = [own], True
                own.append(rs[0])
            elif (
                len(merged) > 1
                or len(rs) > 1
                or isinstance(rs[0], Unresolved)
                or isinstance(merged[0], Unresolved)
            ):
                # F3 / F4 / F7 append (F2 cannot apply: W1 cut above), into a
                # list of the walk's own, so a long stack is not copied per
                # entry (§10.2).
                if not owned:
                    merged, owned = list(merged), True
                merged.extend(rs)
            else:
                merged, owned = fallback(merged, rs, synth=True), False
        if merged is None:
            return MISSING
        result: Val
        if len(merged) == 1:
            result = merged[0]
        elif restrict is not None:
            result = Partial(merged)
        else:
            # Unrestricted, entries stay apart only when one is unresolved
            # (allow_unresolved): the stack stays unresolved, with every entry
            # it kept.
            top = next((x for x in merged if isinstance(x, Unresolved)), None)
            result = Unresolved(top.value if top is not None else None, stack=merged)
        if raw:
            self.memo.put_raw_stack(key, st, result)
        else:
            self.memo.put_stack(key, st, result)
        return result

    # ---------------------------------------------------------- §3.4 / §3.6 values

    def _resolve(self, v: Val, view: View, restrict: Rest | None) -> Result:
        if isinstance(v, Scalar):
            return v
        if isinstance(v, Lst):
            if restrict is not None:  # §3.4: a list is returned unchanged
                return v
            items: list[Val] = []
            for item in v.items:
                r = self._resolve(item, view, None)
                if not isinstance(r, Missing):  # §7.3: a missing item is dropped
                    items.append(r)
            return Lst(items, built=True)
        if isinstance(v, Obj):
            return self._resolve_obj(v, view, restrict)
        if isinstance(v, Subst):
            return self._resolve_subst(v, view, restrict)
        if isinstance(v, Concat):
            return self._resolve_concat(v, view)
        if isinstance(v, Unresolved):
            # allow_unresolved: a memoized object can hold one as a leaf;
            # reading it again leaves it unresolved.
            return v
        raise ResolveError(f"internal: cannot resolve {type(v).__name__}", "", 0, 0)

    def _resolve_obj(self, o: Obj, view: View, restrict: Rest | None) -> Obj:
        if restrict is None:
            # §3.6: every key in order; an EMPTY slot is absent (§4.3), a
            # missing value is omitted.
            out: dict[str, Slot] = {}
            for k, s in o.fields.items():
                if isinstance(self._stack_of(s, view), Empty):
                    continue
                r = self._value_of(s, view, None)
                if not isinstance(r, Missing):
                    out[k] = Slot(k, _entries(r), s.path)
            return Obj(out, o.flag)
        k = restrict.head
        return self._drop_empty(self._resolve_obj_restricted(o, view, k, restrict.tail()), view, k)

    def _drop_empty(self, res: Obj, view: View, k: str) -> Obj:
        """§4.3: in a restricted result, a key other than the restriction's
        own that the view maps to EMPTY is absent, as in an unrestricted one
        (Lightbend's replaceWithinCurrentParent(old, null) removes it). Only
        the view's EMPTY mappings are looked at, never the object's keys
        (§10.2): a key goes when the result's field for the mapping's last
        segment is the very slot the view maps."""
        for p, sub in view.empties():
            key = p[-1]
            if key == k:
                continue
            f = res.get_field(key)
            if f is not None and view.substitute_of(f) is sub:
                res = Patch(res, key, None)
        return res

    def _resolve_obj_restricted(self, o: Obj, view: View, k: str, rest: Rest) -> Obj:
        # §3.4: only key k changes, as a patch of the original (§10.2). An
        # EMPTY slot stays, so that find reaches it.
        child = o.get_field(k)
        if child is None:
            return o
        st = self._stack_of(child, view)
        if isinstance(st, Empty):
            return o
        if not rest:
            # The leaf stays raw. If the view maps it, it carries the mapped
            # stack but is still the same slot (its origin; a merged leaf stays
            # a merged leaf, §10.1), so a merge sees the look-back and a
            # further look-back advances it. Slots below it that the view maps
            # carry their mapped stacks too, as in Lightbend's replaced tree,
            # so the raw leaf resolves later as the look-back saw it (#158).
            below = view.paths_below(child.path)
            if below:
                bound = self._bind(st, view, below, len(child.path))
                if bound is not st:
                    return Patch(o, k, Slot(k, bound, child.path, child.synth, child.origin))
            if st is child.stack:
                return o
            return Patch(o, k, Slot(k, st, child.path, child.synth, child.origin))
        r = self._value_of(child, view, rest)
        if isinstance(r, Missing):
            return Patch(o, k, None)
        slot = Slot(k, _entries(r), child.path, True)
        # §10.2 item 10: this slot already holds the value restricted to
        # `rest`, and find (§3.3) descends into it and asks exactly that next.
        # Record it where _value_of looks (the second descent's own memo
        # during J7's), or each step of a deep path re-walks every level
        # below it (O(n^2) or worse for one reader of an n-level path).
        # Keyed on the slot's own stack, as _value_of reads it when the view
        # does not map the slot (a mapped one is a different walk).
        # Only a single-entry result is recorded: a multi-entry one is walked
        # again, because handing a second descent the entries a merged leaf
        # was built from changes which look-back view applies (rv161, §3.5).
        st = slot.stack
        if not isinstance(r, Partial) and self._stack_of(slot, view) is st:
            key = (slot, id(st), view.below(slot.path), rest)
            if self.raw:
                self.memo.put_raw_stack(key, st, r)
            else:
                self.memo.put_stack(key, st, r)
        return Patch(o, k, slot)

    def _bind(self, st: Stack, view: View, paths: list[Path], depth: int) -> Stack:
        """§3.4: the stack of a raw restricted leaf with each slot below it
        that the view maps (``paths``) replaced, inside a patch, by an alias
        of that slot carrying the mapped stack. An EMPTY mapping is left as it
        is, for find (§4.3). The same stack when nothing is mapped. Only the
        mapped paths' next segments are looked at (§10.2)."""
        out = [self._bind_obj(e, view, paths, depth) if isinstance(e, Obj) else e for e in st]
        return st if all(a is b for a, b in zip(out, st, strict=True)) else out

    def _bind_obj(self, o: Obj, view: View, paths: list[Path], depth: int) -> Obj:
        r = o
        for key in dict.fromkeys(p[depth] for p in paths if len(p) > depth):
            g = o.get_field(key)
            if g is None:
                continue
            n = len(g.path)
            if not any(p[:n] == g.path for p in paths):
                continue
            mapped = view.get(g)
            if mapped is None:
                nst = g.stack
            elif isinstance(mapped, Empty):
                continue
            else:
                nst = mapped
            if any(len(p) > n and p[:n] == g.path for p in paths):
                nst = self._bind(nst, view, paths, n)
            if nst is not g.stack:
                r = Patch(r, key, Slot(key, nst, g.path, g.synth, g.origin))
        return r

    def _resolve_concat(self, c: Concat, view: View) -> Result:
        """§1.3 with the concatenation memo of §5.2. Pieces resolve
        unrestricted, even under a restriction (§3.4)."""
        key = (id(c), view.below(c.fpath, strict=True))
        hit = self.memo.concat(key)
        if hit is not None:
            return hit
        pieces: list[Val] = []
        kept = False
        for p in c.pieces:
            if isinstance(p, Subst):
                r = self._resolve_subst(p, view, None)
            else:
                r = self._resolve(p, view, None)
            if isinstance(r, Missing):  # §1.3: an omitted optional piece
                continue
            if isinstance(r, Unresolved):
                # allow_unresolved (§8.2): a piece kept unresolved (a
                # substitution, a kept stack or a kept concatenation) keeps
                # the concatenation. A kept concatenation is flattened into
                # this one, as Lightbend flattens nested concatenations: its
                # known pieces meet their new neighbours. The other pieces
                # are still resolved, so a cycle in them aborts.
                kept = True
                if r.pieces is not None:
                    pieces.extend(r.pieces)
                    continue
            pieces.append(r)
        result: Result = MISSING  # every piece omitted
        if pieces:
            if kept:
                # Kept, not joined: it weighs 1 + each piece it keeps, each
                # resolved piece on its own, when a lookup returns it, and
                # nothing is charged at a join (§10.3). The joins Lightbend
                # still makes are checked, left to right.
                self._check_kept_joins(pieces, c)
                # Memoized like any other result (§5.2), so a second reader
                # does not look its pieces up again (§10.3 counts lookups).
                result = Unresolved(c, pieces)
            else:
                self.limits.joined(pieces, c)  # §10.3: charged before the join
                # No piece is kept unresolved, and at resolve time every pair
                # of resolved pieces joins or raises (§1.3), so one remains.
                (result,) = consolidate(pieces, at_parse=False, line=c.line, col=c.col)
        hit = self.memo.concat(key)  # first completed result wins
        if hit is not None:
            return hit
        if not isinstance(result, Missing):  # MISSING is not stored
            self.memo.put_concat(key, c, result)
        return result

    def _check_kept_joins(self, pieces: list[Val], c: Concat) -> None:
        """§8.2: the joins of a kept concatenation's pieces that Lightbend
        still makes, left to right as §1.3 joins them; the joined values are
        dropped (not kept, not charged, §10.3).

        - Adjacent joinable pieces are joined: a type error among them is
          raised (E12).
        - A kept stack with an object on top that does not carry ignored
          fallbacks (Lightbend's ConfigDelayedMergeObject, which its
          reference substitutes) joins like an object that stays pending: an
          object after it merges into it, the whitespace after it is
          dropped, and next to a list it is NotResolved (Lightbend converts
          an object next to a list, and an unresolved merge has no keys)."""
        # A run of known pieces is joined with consolidate (left to right,
        # objects merged into one flat overlay, §10.2) when the next kept
        # piece needs its value, and at the end: the same joins in the same
        # order as joining one piece at a time.
        run: list[Val] = []
        last: Val | None = None  # the last kept piece, while run is empty
        pending = False  # it is such a pending merge
        for x in pieces:
            if isinstance(x, Unresolved):
                prev = self._join_run(run, c)[-1] if run else last
                xp = _pending_object(x)
                if xp and isinstance(prev, Lst):
                    raise self._pending_next_to_list(c)
                run, last, pending = [], x, xp
                continue
            if pending:
                if isinstance(x, Lst):
                    raise self._pending_next_to_list(c)
                if isinstance(x, Obj) or is_whitespace_string(x):
                    continue
            run.append(x)
            pending = False
        if run:
            self._join_run(run, c)

    @staticmethod
    def _join_run(run: list[Val], c: Concat) -> list[Val]:
        return consolidate(run, at_parse=False, line=c.line, col=c.col)

    def _pending_next_to_list(self, c: Concat) -> NotResolvedError:
        at = path_to_key(c.fpath)
        origin = f"{self.opts.origin_description}: " if self.opts.origin_description else ""
        return NotResolvedError(
            at,
            f"{origin}concatenation in {at} at line {c.line}: an unresolved merge with an "
            "object on top is next to a list (allow_unresolved)",
        )

    @staticmethod
    def _child(v: Val, key: str, parent: Path) -> Slot | None:
        """§3.4 ``child(v, key)``: descend one key of an object, or of the
        object layers on top of a partial stack (§11 J1).

        Through a partial stack the key's stacks are folded top first, and the
        walk stops once the fold ignores fallbacks (W1). Reaching a value kept
        unresolved (§8.2) below an object first raises NotResolved: it may
        still hold or hide the key (§11 J7, Lightbend's
        ConfigDelayedMergeObject peek). The fold is judged on the stacks as
        the restriction left them, never on a memoized result (§5.3); _find
        turns ``_KeptValueHides`` into the user-facing error."""
        if isinstance(v, Obj):
            return v.get_field(key)
        if isinstance(v, Partial):
            st: Stack | None = None
            for i, layer in enumerate(v.stack):
                if not isinstance(layer, Obj):
                    if isinstance(layer, Unresolved) and i > 0:
                        raise _KeptValueHides((*parent, key))
                    # J1: a resolved non-object ends the objects (so does a
                    # literal list holding an unresolved item, which a
                    # restricted walk leaves a list); a non-object on top is
                    # not an object (§3.3). When the key's stack collected so
                    # far holds a non-object entry and does not ignore
                    # fallbacks, Lightbend's peek gives up: not found (§11 J1).
                    if (
                        st is not None
                        and not stack_ignores_fallbacks(st)
                        and not all(isinstance(x, Obj) for x in st)
                    ):
                        raise _PeekGaveUp
                    break
                s = layer.get_field(key)
                if s is None:
                    continue
                st = s.stack if st is None else fallback(st, s.stack, synth=True)
                if stack_ignores_fallbacks(st):
                    break
            if st is None:
                return None
            return Slot(key, st, (*parent, key), True)
        return None

    # ---------------------------------------------------------- §3.3 lookup

    def _find(self, path: Path, view: View, s: Subst) -> tuple[Slot | None, Empty | None]:
        """``find(path, view)``: the leaf slot, or None, and the EMPTY the
        walk reached when it counts as a re-entry (§4.4), or None.

        §11 J1: a path that Lightbend's peek gave up on stays not found in
        that view (Lightbend's MemoKey(root, path)): keyed by (path, view,
        inside J7's second descent or not), never a value, journalled with
        the other memos (§5.3, §5.4)."""
        key = (path, view.key, self.raw > 0)
        if self.memo.not_found(key):
            return None, None
        slot, empty, gave_up = self._descend(path, view, s)
        if slot is None and gave_up:
            self.memo.put_not_found(key)
        return slot, empty

    def _descend(
        self, path: Path, view: View, s: Subst
    ) -> tuple[Slot | None, Empty | None, bool]:
        """The walk of ``_find``; the last flag is True when the peek gave up
        (§11 J1)."""
        first = self.root.get_field(path[0])
        if first is None:
            return None, None, False
        slot = first
        rests = Rest.of(path, 0)  # each level's restriction, sharing the path
        for j in range(len(path)):
            st = self._stack_of(slot, view)
            if isinstance(st, Empty):
                # §4.4 own-path exception: the slot's own reference, written in
                # the bottom entry, is simply not found.
                if s.path == slot.path and id(s) in st.owned:
                    return None, None, False
                # §4.4 / §8.2 (§11 J5): under allow_unresolved a lookup that
                # finds nothing here is the undefined case §8.2 keeps (a
                # required substitution stays itself), not a re-entry.
                if self.allow_unresolved:
                    return None, None, False
                return None, st, False
            if j == len(path) - 1:
                break
            # Only the ancestors are resolved, each restricted to the rest.
            rests = rests.tail()
            v = self._value_of(slot, view, rests)
            if not self.raw and _kept_unresolved(v):
                # §5.3 / J7: a kept stack is judged on the stacks as the
                # restriction leaves them, so descend again from the root with
                # no full result answering at any level (what was resolved
                # first must not matter).
                # It calls the descent itself, not _find: no not-found from
                # outside the second descent answers there (§5.3).
                self.raw += 1
                try:
                    return self._descend(path, view, s)
                finally:
                    self.raw -= 1
            if isinstance(v, Missing):
                return None, None, False
            try:
                nxt = self._child(v, path[j + 1], slot.path)
            except _KeptValueHides as e:
                raise self._not_resolved(s, path, path[: j + 2], e.path) from None
            except _PeekGaveUp:
                return None, None, True
            if nxt is None:
                return None, None, False
            slot = nxt
        return slot, None, False

    # ---------------------------------------------------------- §6 substitutions

    def _resolve_subst(self, s: Subst, view: View, restrict: Rest | None) -> Result:
        """§6.1 (with the substitution memo of §5.1) around the lookup of §7.2."""
        hit = self.memo.subst(s)
        if hit is not None:
            result, computed_in = hit
            if not restrict or not (
                (self.raw and _keyed(result))
                or (isinstance(result, Obj) and not has_path(result, restrict))
            ):
                return result
            # §5.3 presence: decided by a restricted resolution in the view
            # that produced the memoized result. While find descends again
            # through a kept stack, an object, a list or a kept stack never
            # answers (§11 J7); a scalar or a value kept unresolved still does.
            view = computed_in
        raw_key: RawSubstKey | None = None
        if self.raw and restrict:
            # J7: computed earlier in a second descent, in this view
            raw_key = (id(s), view.key, restrict)
            raw_hit = self.memo.raw_subst(raw_key)
            if raw_hit is not None:
                return raw_hit
        # §6.1: only document-slot mappings make a marker fresh (§3.5); a
        # substitution §5.5 created is marked by its root and path (J8).
        marker = (s.marker, view.slot_key)
        if marker in self.active:
            raise _ReEntry("marker", marker)  # §6.2 (a)
        self.limits.frame_started(s)  # §10.3: a lookup, counted while armed
        self.active.add(marker)
        mark = self.memo.mark()
        cycle_break = False
        r: Result
        try:
            # §7.2 steps 1–2: the full path, then (only if not found) the
            # path as written in an included file. When both reach an EMPTY,
            # the full path's is the one §6.3 uses.
            slot, empty = self._find(s.path, view, s)
            if slot is None and s.prefix_len > 0:
                slot, empty2 = self._find(s.path[s.prefix_len :], view, s)
                if empty is None:
                    empty = empty2
            # §5.4: what find memoized is kept if the leaf's resolution re-enters.
            mark = self.memo.mark()
            if slot is None:
                env = self._from_env(s)  # step 3
                if env is not None:
                    r = env
                elif empty is not None:
                    raise _ReEntry("empty", empty=empty)  # §6.2 (b)
                else:
                    r = self._undefined(s)  # step 4
            else:
                # The leaf resolves under the caller's restriction (§3.3). Found
                # means present: a found leaf that is MISSING never falls back
                # to the original path or the environment (#123).
                r = self._value_of(slot, view, restrict)
                if self.allow_unresolved and _kept_carrying(r):
                    # §8.2 (Lightbend ConfigReference.java:113-118): a kept
                    # stack that carries ignored fallbacks (§5.5) is not
                    # substituted: the substitution stays itself.
                    r = Unresolved(s)
                if isinstance(r, Obj):
                    r = self._substituted(r, s)
                if isinstance(r, Missing) and not s.optional:
                    if not self.allow_unresolved:
                        raise self._error(s, "could not resolve substitution")
                    r = Unresolved(s)
            if restrict is None and not isinstance(r, Missing):
                self.limits.looked_up(r, s)  # §10.3: what an unrestricted lookup built
        except _ReEntry as e:
            # Work done since the frame's mark is abandoned (§5.4), whether
            # this frame catches the re-entry or passes it on.
            self.memo.rollback(mark)
            if e.closing is None:
                e.closing = s
            # §6.3, E23 rule 1: the re-entry goes out through the cycle's
            # frames, from the closing one, and the first optional one that is
            # not a self-reference answered by rule 0 gives MISSING. A self
            # re-entry (its own marker, no frame between) is caught by its own
            # optional frame, whether or not rule 0 answered it.
            own = e.kind == "marker" and e.marker == marker
            self_reentry = own and e.hops == 0
            if not s.optional or (not self_reentry and self._rule0_answered(s, view)):
                # The cycle ends at the frame that left the re-entered field:
                # case (a) the re-entered substitution's own frame, case (b) one
                # written in the entry the EMPTY stands under, else the
                # outermost frame (markers are unique, so the active set holds
                # one per frame). No member caught it: an error.
                if (
                    own
                    or (e.empty is not None and id(s) in e.empty.owned)
                    or len(self.active) == 1
                ):
                    raise self._error(
                        e.closing, "circular substitution", "is part of a cycle"
                    ) from None
                e.hops += 1
                raise
            r = MISSING
            cycle_break = e.kind == "marker"
            # §10.3: a break arms the limits, unless it is a self re-entry
            # (`x = ${?x}`); one made further out arms.
            self.limits.cycle_break(self_reentry=self_reentry)
        finally:
            self.active.discard(marker)
            self.limits.frame_finished()  # the outermost frame closes the region
        if raw_key is not None and (not isinstance(r, Missing) or cycle_break):
            self.memo.put_raw_subst(raw_key, s, r)
        if restrict is None or isinstance(r, Missing) or is_resolved(r):
            if self.memo.has_subst(s):  # first completed result wins
                if restrict is None:
                    stored = self.memo.subst(s)
                    assert stored is not None
                    return stored[0]
                return r
            # MISSING is remembered only when it broke a cycle (§5.1).
            if not isinstance(r, Missing) or cycle_break:
                self.memo.put_subst(s, r, view)
        return r

    @staticmethod
    def _rule0_answered(s: Subst, view: View) -> bool:
        """§6.3: ``s`` is a self-reference answered by rule 0, which E23 rule 1
        never drops: the view maps a field whose path is ``s``'s own, an
        ancestor's or one inside it, to the non-EMPTY substitute below the
        very entry ``s`` is written in. Dropping it would drop the field's
        history."""
        n = len(s.path)
        for p, sub in view.mappings():
            m = min(n, len(p))
            if s.path[:m] == p[:m] and not sub.is_empty() and id(s) in sub.owned:
                return True
        return False

    def _substituted(self, r: Obj, s: Subst) -> Substituted:
        """§5.5, once per (value, substitution): a rebuilt merged leaf then
        has the same entries (§3.5)."""
        if isinstance(r, Substituted):
            return r  # already rewritten (see Substituted)
        key = (id(r), id(s))
        held = self.substituted.get(key)
        if held is None:
            held = (Substituted(r, s, s.path), r)
            self.substituted[key] = held
        return held[0]

    def _from_env(self, s: Subst) -> Val | None:
        """§7.2 step 3 (E17): the full dotted path first, then the original."""
        if not self.use_env:
            return None
        names = [".".join(s.path)]
        if s.prefix_len > 0:
            names.append(".".join(s.path[s.prefix_len :]))
        env = self.opts.env
        if s.list_suffix:
            # S13c: NAME_0, NAME_1, … as a list; the first name whose _0 is
            # set wins entirely.
            for base in names:
                if f"{base}_0" not in env:
                    continue
                items: list[Val] = []
                i = 0
                while f"{base}_{i}" in env:
                    items.append(Scalar(env[f"{base}_{i}"], "string", True))
                    i += 1
                return Lst(items, built=True)
            return None
        for name in names:
            value = env.get(name)
            if value is not None:
                return Scalar(value, "string", True)
        return None

    def _undefined(self, s: Subst) -> Result:
        """§7.2 step 4: nothing found anywhere."""
        if s.optional:
            return MISSING
        if s.list_suffix and self.use_env:
            base = ".".join(s.path)
            raise self._error(
                s,
                "could not resolve substitution",
                f"(no environment variables {base}_0, {base}_1, … set)",
            )
        if self.allow_unresolved:
            return Unresolved(s)
        raise self._error(s, "could not resolve substitution")

    def _not_resolved(
        self, s: Subst, requested: Path, blocked: Path, slot_path: Path
    ) -> NotResolvedError:
        """§8.2 / J7: the lookup of ``s`` for ``requested`` met a value kept
        unresolved below an object before the prefix ``blocked`` (whose slot
        is ``slot_path``) was decided. ``.path`` is the requested path, as in
        Lightbend's NotResolved."""
        key = path_to_key(s.path) + ("[]" if s.list_suffix else "")
        origin = f"{self.opts.origin_description}: " if self.opts.origin_description else ""
        at = path_to_key(requested)
        prefix = path_to_key(blocked)
        where = ""
        if slot_path != tuple(blocked):
            where = f' (the value at "{path_to_key(slot_path)}")'
        if tuple(blocked) == tuple(requested):
            why = f"it{where} may be held or hidden"
        else:
            why = f'its prefix "{prefix}"{where} may be held or hidden'
        return NotResolvedError(
            at,
            f"{origin}cannot resolve ${{{'?' if s.optional else ''}{key}}} at line {s.line}: "
            f'"{at}" is not resolved, because {why} by a value kept unresolved '
            "(allow_unresolved)",
        )

    def _error(self, s: Subst, what: str, detail: str = "") -> ResolveError:
        key = path_to_key(s.path) + ("[]" if s.list_suffix else "")
        origin = f"{self.opts.origin_description}: " if self.opts.origin_description else ""
        message = f"{origin}{what}: ${{{key}}}" + (f" {detail}" if detail else "")
        return ResolveError(message, key, s.line, s.col)


def _entries(r: Val) -> Stack:
    """A walk's result as stack entries: a multi-entry result (a partial
    stack, or an unresolved one) gives its entries."""
    if isinstance(r, Partial):
        return r.stack
    if isinstance(r, Unresolved) and r.stack is not None:
        return r.stack
    return [r]


def _keyed(r: Result) -> bool:
    """A memoized result that must not answer the second descent (§5.3, J7):
    an object, a multi-entry stack (partial, or kept unresolved under
    allow_unresolved), or a list (resolved, a list ignores fallbacks; the raw
    list a restriction leaves may not, so it would stop the walk differently).
    A scalar or a value kept unresolved still answers."""
    return isinstance(r, (Obj, Partial, Lst)) or (
        isinstance(r, Unresolved) and r.stack is not None
    )


def _kept_unresolved(v: Result) -> bool:
    """§8.2: a partial stack with an object on top that keeps an unresolved
    value below it (a kept stack)."""
    return (
        isinstance(v, Partial)
        and isinstance(v.stack[0], Obj)
        and any(isinstance(x, Unresolved) for x in v.stack[1:])
    )


def _kept_carrying(r: Result) -> bool:
    """§8.2: a kept stack (a multi-entry result with an entry kept
    unresolved) that carries ignored fallbacks (§5.5). An unrestricted
    multi-entry result is kept apart only when an entry is or holds a value
    kept unresolved (``Unresolved.stack``). Both answers are kept on the
    result, which every reference to it meets again."""
    if isinstance(r, (Unresolved, Partial)):
        return stack_keeps(r) and stack_carries(r)
    return False


def _pending_object(x: Unresolved) -> bool:
    """§8.2: a kept stack with an object on top that does not carry ignored
    fallbacks (Lightbend's ConfigDelayedMergeObject that its reference
    substitutes)."""
    st = x.stack
    # Any multi-entry value kept unresolved, also one whose entries only hold
    # an unresolved value (the model's Partial; not only a kept stack).
    return st is not None and len(st) > 1 and isinstance(st[0], Obj) and not stack_carries(x)


def _peek_ignores(st: Stack, k: str) -> bool:
    """§3.2 W2: key ``k`` of the merged value ``st`` (top first) ignores
    fallbacks: walking the entries from the top, an object entry has ``k``
    with a stack that ignores fallbacks before an entry that is not an
    object is reached (on a kept stack, Lightbend's peek)."""
    for layer in st:
        if not isinstance(layer, Obj):
            return False
        f = layer.get_field(k)
        if f is not None and stack_ignores_fallbacks(f.stack):
            return True
    return False


def _shadowed(merged: Stack, e: Val, kept: bool) -> bool:
    """§3.2 W2: ``e`` is a non-empty object every key of which ``merged``
    already has with a stack that ignores fallbacks. ``merged`` is a single
    object, or a kept stack (§8.2) with an object on top, whose keys are
    judged by the peek (Lightbend's ConfigDelayedMerge shadow check, which a
    ConfigDelayedMergeObject passes, allKeysShadowed peeking each key).
    ``kept`` is the walk's own flag: an entry kept unresolved was folded,
    which is what makes ``merged`` a kept stack (no scan, §10.2)."""
    if not isinstance(merged[0], Obj) or not isinstance(e, Obj):
        return False
    if len(merged) > 1 and not kept:
        return False
    fields = e.fields  # e is a document entry: a plain object, never copied
    if not fields:
        return False
    return all(_peek_ignores(merged, k) for k in fields)
