"""Values of the resolution model (xx.hocon ``docs/resolution-model.md`` §1).

The structure builder turns the AST into these values, the resolver walks them,
and :mod:`.resolver` converts the result to the public :mod:`hocon.value` types.
Nothing outside this package sees them.

- :class:`Scalar`, :class:`Lst`, :class:`Obj`, :class:`Subst`, :class:`Concat`
  are the five value kinds of §1.1.
- :class:`Slot` is the pair (object, key) that holds a **stack**: every
  assignment of the key that was not dropped, top (latest) first. A stack is a
  plain ``list`` and never contains a stack.
- An object is read through :meth:`Obj.get_field` / :meth:`Obj.field_keys` /
  :attr:`Obj.fields`. Objects built while resolving are lazy (§10.2): the
  merge overlay (:class:`.merge.Overlay`), the restricted :class:`Patch`, and
  the §5.5 :class:`.substituted.Substituted`. They compute a field only when
  it is asked for, and the full field map only when the object is iterated.
- :class:`Partial` is a multi-entry merged value. It exists only while
  resolving under a restriction (§3.4).
- :class:`Unresolved` is what stays unresolved under ``allow_unresolved``
  (§8.2). It is py's stand-in for Lightbend leaving the reference in place.
- :data:`MISSING` is "no value" (an undefined optional, an empty
  concatenation, a stack where nothing contributed).

Identity matters: a :class:`Subst` occurrence, a :class:`Concat` and a
:class:`Slot` are memoized by instance (§5), and a document :class:`Subst` is
marked by instance (§6.1; a created one by :attr:`Subst.marker`), so none of
them defines ``__eq__``.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Iterator
from typing import Final

from ...value import ScalarValueType

__all__ = [
    "MISSING",
    "Concat",
    "Lst",
    "Missing",
    "Obj",
    "Partial",
    "Patch",
    "Path",
    "Rest",
    "Result",
    "Scalar",
    "Slot",
    "Stack",
    "Subst",
    "Unresolved",
    "Val",
    "carries_stack",
    "field_resolved",
    "freeze",
    "has_path",
    "ignores_fallbacks",
    "is_inert",
    "is_resolved",
    "stack_carries",
    "stack_keeps",
    "stack_ignores_fallbacks",
]

Path = tuple[str, ...]


class Rest:
    """A restriction (§3.4): the suffix ``path[start:]`` of a lookup's path,
    sharing the path instead of copying it (§10.2 item 10). Every level of
    ``${a.k.k.…}`` restricts to a suffix of the one path; copied, the suffixes
    of an n-level path cost O(n^2) to build and to hash as memo keys.

    It hashes and compares by content, so two lookups of the same suffix
    written in different places share memo entries as a tuple would. The
    suffix hashes of a path are computed once, right to left, and shared by
    every cursor into it (:meth:`of`, :meth:`tail`)."""

    __slots__ = ("_hashes", "_path", "_start")

    def __init__(self, path: Path, start: int, hashes: list[int]) -> None:
        self._path = path
        self._start = start
        self._hashes = hashes

    @staticmethod
    def of(path: Path, start: int) -> Rest:
        """``path[start:]``; ``start`` is below ``len(path)``."""
        hashes = [0] * (len(path) + 1)
        h = hash(())
        for i in range(len(path) - 1, -1, -1):
            h = hash((path[i], h))
            hashes[i] = h
        hashes[len(path)] = hash(())
        return Rest(path, start, hashes)

    @property
    def head(self) -> str:
        """The first key."""
        return self._path[self._start]

    def tail(self) -> Rest:
        """The suffix after the first key (empty when this has one key)."""
        return Rest(self._path, self._start + 1, self._hashes)

    def __len__(self) -> int:
        return len(self._path) - self._start

    def __iter__(self) -> Iterator[str]:
        p = self._path
        for i in range(self._start, len(p)):
            yield p[i]

    def __hash__(self) -> int:
        return self._hashes[self._start]

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Rest):
            return NotImplemented
        if self._path is other._path:
            return self._start == other._start
        n = len(self)
        if n != len(other) or hash(self) != hash(other):
            return False
        a, b = self._path, other._path
        i, j = self._start, other._start
        return all(a[i + d] == b[j + d] for d in range(n))


class Scalar:
    """A string, number, boolean or null. ``raw`` is the source text (or the
    joined text of a concatenation). ``quoted`` records whether a string was
    written quoted: only an unquoted whitespace string after a list or an
    object is dropped by a concatenation (§1.3 rule 3)."""

    __slots__ = ("quoted", "raw", "value_type")

    def __init__(self, raw: str, value_type: ScalarValueType, quoted: bool) -> None:
        self.raw = raw
        self.value_type = value_type
        self.quoted = quoted

    def is_unquoted_string(self) -> bool:
        return self.value_type == "string" and not self.quoted


class Lst:
    """A list. Each item is one value; items are not stacks. ``built`` is
    True for a list made while resolving (§10.2 item 9: such a list is inert
    only when it is resolved), False for one written in the document."""

    __slots__ = ("built", "items")

    def __init__(self, items: list[Val], built: bool = False) -> None:
        self.items = items
        self.built = built


class Slot:
    """The pair (object, key) holding a stack (§1.1).

    ``path`` is the key's full path from the document root. ``synth`` is True
    for a slot created while resolving (§3.5, a merged leaf): a view maps it by
    its path and its entries (:meth:`content`), not by identity. ``origin`` is
    the slot this slot stands for: itself, or the slot whose
    view-mapped stack it carries through a restricted lookup (§3.4), or that
    a §5.5 rewrite derives from. A derived slot keeps ``synth``: an alias of a
    merged leaf is that merged leaf, never a document slot (§10.1). A view
    maps a document slot through its origin.
    """

    __slots__ = ("_content", "key", "origin", "path", "stack", "synth")

    def __init__(
        self,
        key: str,
        stack: Stack,
        path: Path,
        synth: bool = False,
        origin: Slot | None = None,
    ) -> None:
        self.key = key
        self.stack = stack
        self.path = path
        self.synth = synth
        self.origin: Slot = origin if origin is not None else self
        self._content: tuple[int, ...] | None = None

    def content(self) -> tuple[int, ...]:
        """A merged leaf's identity besides its path (§3.5): the entry
        instances it is built from. A slot derived from another (an alias of
        §3.4, a §5.5 rewrite) answers with its origin's, so it has the same
        identity. Only asked for while resolving, when stacks no longer
        change."""
        if self.origin is not self:
            return self.origin.content()
        if self._content is None:
            self._content = tuple(id(x) for x in self.stack)
        return self._content


class Obj:
    """An object: an insertion-ordered map from key to :class:`Slot`. ``flag``
    is ignoresFallbacks (§1.2), set only by the F6 rule of §2.1.

    ``frozen`` objects never change again, so "resolved" and "carries ignored
    fallbacks" are computed once (§10.2). The structure builder makes its
    objects unfrozen and freezes the tree when it is done (:func:`freeze`);
    everything made while resolving is frozen from the start.
    """

    __slots__ = ("_car", "_carl", "_fields", "_flag", "_inert", "_res", "_unres", "frozen")

    def __init__(
        self, fields: dict[str, Slot] | None = None, flag: bool = False, frozen: bool = True
    ) -> None:
        self._fields: dict[str, Slot] | None = fields if fields is not None else {}
        self._flag = flag
        self.frozen = frozen
        self._res: bool | None = None
        self._car: bool | None = None
        self._unres: list[str] | None = None
        self._carl: list[str] | None = None
        self._inert: bool | None = None

    @property
    def flag(self) -> bool:
        return self._flag

    @property
    def fields(self) -> dict[str, Slot]:
        """The full field map. A lazy object builds it on first use."""
        assert self._fields is not None
        return self._fields

    def get_field(self, k: str) -> Slot | None:
        return self.fields.get(k)

    def field_keys(self) -> list[str]:
        """The keys in order. The caller must not change the list: a lazy
        object hands out the one it keeps (§10.2 item 6)."""
        return list(self.fields)

    def nkeys(self) -> int:
        """The number of keys, without listing them (§10.2 item 7)."""
        return len(self.fields)

    def is_resolved(self) -> bool:
        """§1.2: every field holds one resolved entry."""
        if self._res is None or not self.frozen:
            self._res = _resolved_tree(self)
        return self._res

    def unresolved_keys(self) -> Iterator[str]:
        """The keys whose field is not a single resolved value (§10.2 item 5).
        A plain object lists them once; an object built while resolving
        yields them lazily, without building its field map."""
        if self._unres is None or not self.frozen:
            self._unres = [k for k, s in self.fields.items() if not field_resolved(s)]
        return iter(self._unres)

    def carries(self) -> bool:
        """§5.5: flagged, or a child stack carries ignored fallbacks."""
        if self._car is None or not self.frozen:
            self._car = self.flag or next(self.carrying(), None) is not None
        return self._car

    def inert(self) -> bool:
        """§10.2 item 9: every entry of every field is inert (see
        :func:`is_inert`). Kept only once frozen: the parser still writes into
        its objects in place (item 8). Walked without recursion, so a deeply
        nested value does not reach the interpreter's limit here."""
        known = self._known_inert()
        if known is not None:
            return known
        # (object, its entries not yet looked at, the nested object waited on)
        frames: list[tuple[Obj, Iterator[Val], Obj | None]] = [(self, self._entries(), None)]
        done: dict[int, bool] = {}  # by id: every object it names is held by a frame
        verdict = True
        while frames:
            o, entries, waited = frames.pop()
            ok = True
            if waited is not None:
                ok = done[id(waited)]
            descend: Obj | None = None
            if ok:
                for e in entries:
                    if isinstance(e, Obj):
                        sub = e._known_inert()
                        if sub is None:
                            sub = done.get(id(e))
                        if sub is None:
                            descend = e
                            break
                        if not sub:
                            ok = False
                            break
                    elif not is_inert(e):
                        ok = False
                        break
            if descend is not None:
                frames.append((o, entries, descend))
                frames.append((descend, descend._entries(), None))
                continue
            done[id(o)] = ok
            if o.frozen:
                o._inert = ok
            verdict = ok
        return verdict

    def _known_inert(self) -> bool | None:
        return self._inert if self._inert is not None and self.frozen else None

    def _entries(self) -> Iterator[Val]:
        for k in self.field_keys():
            s = self.get_field(k)
            if s is not None:
                yield from s.stack

    def carrying(self) -> Iterator[str]:
        """The keys whose stack carries ignored fallbacks (§5.5). A plain
        object lists them once; an object built while resolving answers
        without a field map (§10.2 item 7)."""
        if self._carl is None or not self.frozen:
            self._carl = [k for k, s in self.fields.items() if carries_stack(s.stack)]
        return iter(self._carl)


class Patch(Obj):
    """§3.4 restricted object: ``base`` with one key replaced (``field``) or
    removed (``field`` is None), without copying the other keys (§10.2)."""

    __slots__ = ("_keys", "base", "field", "key")

    def __init__(self, base: Obj, key: str, field: Slot | None) -> None:
        super().__init__(None, base.flag)
        self._fields = None  # built on first iteration
        self.base = base
        self.key = key
        self.field = field
        self._keys: list[str] | None = None

    @property
    def fields(self) -> dict[str, Slot]:
        if self._fields is None:
            out = dict(self.base.fields)
            if self.field is None:
                out.pop(self.key, None)
            else:
                out[self.key] = self.field
            self._fields = out
        return self._fields

    def get_field(self, k: str) -> Slot | None:
        return self.field if k == self.key else self.base.get_field(k)

    def unresolved_keys(self) -> Iterator[str]:
        # §10.2 item 5: only the replaced key can differ from the base, so no
        # field map is built.
        for k in self.base.unresolved_keys():
            if k != self.key:
                yield k
        if self.field is not None and not field_resolved(self.field):
            yield self.key

    def is_resolved(self) -> bool:
        if self._res is None:
            self._res = next(self.unresolved_keys(), None) is None
        return self._res

    def field_keys(self) -> list[str]:
        # §10.2 item 6: the base's keys, the removed one left out (once).
        if self._keys is None:
            if self.field is None:
                self._keys = [k for k in self.base.field_keys() if k != self.key]
            else:
                self._keys = self.base.field_keys()
        return self._keys

    def nkeys(self) -> int:
        # A removed key is one fewer; a replaced key is the same count.
        removed = self.field is None and self.base.get_field(self.key) is not None
        return self.base.nkeys() - (1 if removed else 0)

    def carrying(self) -> Iterator[str]:
        # §10.2 item 7: only the replaced key can differ from the base.
        for k in self.base.carrying():
            if k != self.key:
                yield k
        if self.field is not None and carries_stack(self.field.stack):
            yield self.key

    def carries(self) -> bool:
        if self._car is None:
            self._car = self.flag or next(self.carrying(), None) is not None
        return self._car


class Subst:
    """One ``${…}`` / ``${?…}`` occurrence.

    ``path`` is the full path, relativized by an include (§7.1);
    ``prefix_len`` is the number of segments the include added, so
    ``path[prefix_len:]`` is the path as written. ``list_suffix`` marks
    ``${X[]}`` (S13c). ``line`` / ``col`` locate it for error messages.

    ``root`` is None for a substitution written in the document (including
    the relativized copies of §7.1). For one that §5.5 creates, it is the
    document substitution at the root of the chain of lookups that produced
    the object it was created in. :attr:`marker` is its cycle-marker identity
    (§6.1): a document substitution is its own instance; a created one is
    (its root, its path), the same marker however often §5.5 creates it
    (§10.1, §11 J8 [o3co]). Marked by instance, a merged-leaf look-back that
    rebuilds the object every round created a fresh marker every round and
    recursed without bound (rv150, rv152, rv153).

    ``undefined`` is set by :mod:`.replace`, never by a parse: nothing defines
    it, whatever the document holds at its path, so it is not looked up.
    """

    __slots__ = (
        "col",
        "line",
        "list_suffix",
        "marker",
        "optional",
        "path",
        "prefix_len",
        "root",
        "undefined",
    )

    def __init__(
        self,
        path: Path,
        optional: bool,
        prefix_len: int = 0,
        list_suffix: bool = False,
        line: int = 0,
        col: int = 0,
        root: Subst | None = None,
        undefined: bool = False,
    ) -> None:
        self.path = path
        self.optional = optional
        self.prefix_len = prefix_len
        self.list_suffix = list_suffix
        self.line = line
        self.col = col
        self.root = root
        self.undefined = undefined
        # The root outlives the resolve (the tree holds it), so its id is a
        # stable part of the marker.
        self.marker: Hashable = id(self) if root is None else (id(root), path)


class Concat:
    """A value concatenation that still has a :class:`Subst` among its pieces
    after parse-time consolidation (§1.4). ``fpath`` is the path of the field
    the concatenation is written in; the concatenation memo keys on the view's
    mappings strictly below it (§5.2)."""

    __slots__ = ("col", "fpath", "line", "pieces")

    def __init__(self, pieces: list[Val], fpath: Path, line: int = 0, col: int = 0) -> None:
        self.pieces = pieces
        self.fpath = fpath
        self.line = line
        self.col = col


class Partial:
    """A merged value with several entries, top first (§3.2, §3.4). Produced
    only by a stack walk under a restriction."""

    __slots__ = ("_carries", "_keeps", "stack")

    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self._carries: bool | None = None  # carries_stack(stack), once (§10.2)
        self._keeps: bool | None = None  # an entry is kept unresolved, once


class Unresolved:
    """What stays unresolved under ``allow_unresolved`` (§8.2): an undefined
    required substitution, a concatenation holding one, or a merge stack
    holding one. It absorbs the list item it appears in. ``value`` is the
    model value that could not be resolved (None for a merge stack whose
    unresolved part is nested in an entry). For a kept concatenation,
    ``pieces`` are its pieces, not joined, a kept concatenation among them
    flattened into them; a concatenation it is substituted into flattens it
    in turn, so its known pieces meet their new neighbours and a type error
    among them still raises (as in Lightbend, which flattens nested
    concatenations; §8.2).
    For a merge stack, ``stack`` is every entry an unrestricted walk kept,
    top first: entries stay apart only when one is or holds something
    unresolved, which neither merges nor ends the walk (§3.2; Lightbend's
    delayed merge goes on below it too). A field keeps them as its stack."""

    __slots__ = ("_carries", "_keeps", "pieces", "stack", "value")

    def __init__(
        self,
        value: Subst | Concat | None,
        pieces: list[Val] | None = None,
        *,
        stack: list[Val] | None = None,
    ) -> None:
        self.value = value
        self.pieces = pieces
        self.stack = stack
        self._carries: bool | None = None  # carries_stack(stack), once (§10.2)
        self._keeps: bool | None = None  # an entry is kept unresolved, once


def stack_keeps(v: Partial | Unresolved) -> bool:
    """A multi-entry result has an entry that is itself kept unresolved
    (§8.2: a kept stack), computed once per result (§10.2)."""
    if v._keeps is None:
        st = v.stack
        v._keeps = st is not None and len(st) > 1 and any(isinstance(x, Unresolved) for x in st)
    return v._keeps


def stack_carries(v: Partial | Unresolved) -> bool:
    """``carries_stack`` of a multi-entry result's entries, computed once per
    result: a memoized result is met again by every reference to it, so
    walking its N entries each time would be O(N) per reference (§10.2)."""
    if v._carries is None:
        assert v.stack is not None
        v._carries = carries_stack(v.stack)
    return v._carries


class Missing:
    """The type of :data:`MISSING`."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "MISSING"


MISSING: Final = Missing()

Val = Scalar | Lst | Obj | Subst | Concat | Partial | Unresolved
Stack = list[Val]
# What resolving a value can give: a value or MISSING.
Result = Val | Missing


def field_resolved(s: Slot) -> bool:
    """A field holds a single resolved value."""
    return len(s.stack) == 1 and is_resolved(s.stack[0])


def is_resolved(v: Val) -> bool:
    """§1.2: no Subst and no stack with more than one entry anywhere inside."""
    if isinstance(v, Scalar):
        return True
    if isinstance(v, Lst):
        return all(is_resolved(i) for i in v.items)
    if isinstance(v, Obj):
        return v.is_resolved()
    return False


def _resolved_tree(root: Obj) -> bool:
    """``root`` is resolved: walked without recursion through plain objects
    and lists, so a deeply nested document does not hit the interpreter's
    recursion limit. A lazy object (overlay, patch, substituted) answers for
    itself. When the answer is yes, every frozen plain object on the way is
    resolved too and remembers it."""
    seen: list[Obj] = []
    todo: list[Val] = []
    for s in root.fields.values():
        if len(s.stack) != 1:
            return False
        todo.append(s.stack[0])
    while todo:
        v = todo.pop()
        if isinstance(v, Scalar):
            continue
        if isinstance(v, Lst):
            todo.extend(v.items)
            continue
        if type(v) is Obj:
            if v.frozen and v._res is not None:
                if not v._res:
                    return False
                continue
            seen.append(v)
            for s in v.fields.values():
                if len(s.stack) != 1:
                    return False
                todo.append(s.stack[0])
            continue
        if isinstance(v, Obj):
            if not v.is_resolved():
                return False
            continue
        return False  # a substitution, a concatenation, a partial stack
    for o in seen:
        if o.frozen:
            o._res = True
    return True


def is_inert(v: Val) -> bool:
    """§10.2 item 9: a value that folding under itself cannot change, because
    no substitution or concatenation in it can be reached by a look-back
    through the stack that holds it: a scalar; a list written in the document
    (its items look back through their own fields); a list built while
    resolving, when it is resolved (under ``allow_unresolved`` one that keeps
    an unresolved item is a kept form, kept per copy); an object whose every
    field holds only inert entries."""
    if isinstance(v, Scalar):
        return True
    if isinstance(v, Lst):
        return not v.built or is_resolved(v)
    if isinstance(v, Obj):
        return v.inert()
    return False


def ignores_fallbacks(v: Val) -> bool:
    """§1.2: a scalar always; a list when it is resolved; an object by its flag;
    a substitution, a concatenation (and anything else) never."""
    if isinstance(v, Scalar):
        return True
    if isinstance(v, Lst):
        return is_resolved(v)
    if isinstance(v, Obj):
        return v.flag
    return False


def stack_ignores_fallbacks(st: Stack) -> bool:
    """§1.2: a stack ignores fallbacks exactly when its *last* entry does."""
    return ignores_fallbacks(st[-1])


def carries_stack(st: Stack) -> bool:
    """§5.5 "carries ignored fallbacks" for a stack: one entry carries it, or a
    multi-entry stack ignores fallbacks or has an entry that carries it.
    Scalars, lists, substitutions and concatenations never carry it."""
    if len(st) == 1:
        e = st[0]
        return isinstance(e, Obj) and e.carries()
    return stack_ignores_fallbacks(st) or any(isinstance(e, Obj) and e.carries() for e in st)


def has_path(v: Val, path: Iterable[str]) -> bool:
    """§5.3 presence: whether a resolved value has the whole ``path``."""
    for k in path:
        s = v.get_field(k) if isinstance(v, Obj) else None
        if s is None or len(s.stack) != 1:
            return False
        v = s.stack[0]
    return True


def freeze(v: Val) -> None:
    """Mark every object of a finished tree frozen (§10.2). A frozen object's
    subtree is frozen already, so the walk stops there. A stack the parser
    wrote on top of in place (a ``deque``, :func:`.merge.write`) becomes a
    list again: only unfrozen objects hold one."""
    todo: list[Val] = [v]
    while todo:
        x = todo.pop()
        if isinstance(x, Obj):
            if x.frozen:
                continue
            x.frozen = True
            x._res = x._car = None  # anything computed while it could still change
            x._unres = x._carl = x._inert = None
            for s in x.fields.values():
                if type(s.stack) is not list:
                    s.stack = list(s.stack)
                todo.extend(s.stack)
        elif isinstance(x, Lst):
            todo.extend(x.items)
        elif isinstance(x, Concat):
            todo.extend(x.pieces)
