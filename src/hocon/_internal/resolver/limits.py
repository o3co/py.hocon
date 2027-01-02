"""What one resolve may build (xx.hocon ``docs/resolution-model.md``): the
limits after a cycle break (§10.3, [o3co] J6, E24) and the size of a value
(§10.4, [o3co] J11, E25).

**After a cycle break.**
A cycle break (an optional substitution frame catching a re-entry under E23
rule 1, the closing frame or one further out, other than a self re-entry: a
substitution meeting only its own marker) arms the limits. They stay armed until the
outermost active substitution frame finishes: that is the break's region.
While armed, a resolve may start at most :data:`LOOKUP_LIMIT` lookups and
build at most :data:`WEIGHT_PER_VALUE` × V weight units, V being the number of
values in the document. Past either limit it fails with
:class:`~hocon.errors.ResolutionLimitError`, which no optional catches.

**The size of a value**, with or without a cycle. Substitutions may add at most
:data:`SIZE_ALLOWANCE` weight units to what the document itself weighs. That is
checked on the result, whose shared parts are written out once per place, and,
with V² / 8 more, on the sum of what concatenations and kept merge stacks build
on the way. Past either it fails with the same error.

The resolver tells :class:`Limits` where it is (a frame starts or ends, a
break is caught, a lookup starts, a join or a lookup finishes, a value is kept,
the result is there); everything
about counting and weighing lives here.
"""

from __future__ import annotations

from ...errors import ResolutionLimitError
from .merge import is_whitespace_string
from .substituted import Substituted
from .utils import path_to_key
from .values import Concat, Lst, Obj, Path, Scalar, Subst, Unresolved, Val

__all__ = [
    "LOOKUP_LIMIT",
    "SIZE_ALLOWANCE",
    "WEIGHT_PER_VALUE",
    "Limits",
    "document_size",
    "document_values",
]

#: L: lookups started while armed, per resolve.
LOOKUP_LIMIT = 100_000
#: B = WEIGHT_PER_VALUE × V weight units built while armed, per resolve (no cap).
WEIGHT_PER_VALUE = 10_000
#: W: weight units substitutions may add to the document's own size (§10.4).
SIZE_ALLOWANCE = 5_000_000

_MESSAGE = "resolution limit exceeded after a cycle break"
_SIZE_MESSAGE = "resolved value too large"


def document_values(root: Val) -> int:
    """V: the values of the document as §1.4 and §2 build it. A scalar, a
    substitution, a list and an object count 1 each; a list adds its items,
    an object every entry of every slot's stack (keys count nothing); a
    concatenation counts only its pieces."""
    n = 0
    todo: list[Val] = [root]
    while todo:
        v = todo.pop()
        if isinstance(v, Concat):
            todo.extend(v.pieces)
            continue
        n += 1
        if isinstance(v, Lst):
            todo.extend(v.items)
        elif isinstance(v, Obj):
            for s in v.fields.values():
                todo.extend(s.stack)
    return n


def document_size(root: Val) -> int:
    """D: the document counted as :func:`document_values` counts it, each
    value with its own weight and each key with its text (§10.4)."""
    n = 0
    todo: list[Val] = [root]
    while todo:
        v = todo.pop()
        if isinstance(v, Concat):
            todo.extend(v.pieces)
            continue
        n += _own_weight(v)
        if isinstance(v, Lst):
            todo.extend(v.items)
        elif isinstance(v, Obj):
            for k, s in v.fields.items():
                n += _key_weight(k)
                todo.extend(s.stack)
    return n


def _own_weight(v: Val) -> int:
    """1, plus 1 per 16 UTF-8 bytes of a scalar's text (its source text for a
    number, a boolean or null). Objects and lists weigh 1; keys nothing."""
    if isinstance(v, Scalar):
        return 1 + _utf8_length(v.raw) // 16
    return 1


def _key_weight(k: str) -> int:
    """What a key adds to the size of a value (§10.4): 1 per 16 bytes."""
    return _utf8_length(k) // 16


def _utf8_length(text: str) -> int:
    """UTF-8 bytes of ``text``. A string can hold surrogate code units (the
    lexer keeps an unpaired ``\\uXXXX``, and two can meet in a concatenation):
    a high-low pair counts as the 4 bytes of the character it encodes, and any
    other surrogate as the 3 bytes of U+FFFD, as UTF-16 text encoders (ts, go)
    count it. Never raises."""
    if text.isascii():
        return len(text)
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:
        joined = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
        return len(joined.encode("utf-8"))


class Limits:
    """The §10.3 and §10.4 state of one resolve. ``written`` is what the caller
    wrote, when that is not ``document``: for ``resolve_with``, the receiver
    before its substitutions are replaced, and the source."""

    def __init__(
        self, document: Obj, origin: str | None = None, written: tuple[Obj, ...] | None = None
    ) -> None:
        self._document = document
        self._written = written or (document,)
        self._origin = origin  # the origin description errors start with
        self._budget: int | None = None  # B, counted the first time it is needed
        self.armed = False
        self._depth = 0  # active substitution frames (§6.1 step 3)
        self._lookups = 0
        self._weight = 0
        # Written-out weight per resolved value instance, saturated just above
        # B (each instance is weighed once); the value is held so its id stays
        # unique.
        self._weights: dict[int, tuple[int, Val]] = {}
        self._built = 0  # §10.4: what concatenations and kept stacks built
        self._size_limits: tuple[int, int] | None = None

    @property
    def budget(self) -> int:
        if self._budget is None:
            # V is a property of the document, which never changes while
            # resolving, so counting it at the first charge gives the value
            # counted before resolving.
            self._budget = WEIGHT_PER_VALUE * document_values(self._document)
        return self._budget

    @property
    def size_limits(self) -> tuple[int, int]:
        """What the result may weigh, D + W, and what may be built on the way,
        D + W + V² / 8. Only asked for past W, so an ordinary document is never
        measured."""
        if self._size_limits is None:
            result = SIZE_ALLOWANCE + sum(map(document_size, self._written))
            values = sum(map(document_values, self._written))
            self._size_limits = (result, result + values * values // 8)
        return self._size_limits

    # ---- where the resolver is

    def frame_started(self, s: Subst) -> None:
        """A substitution reached §6.1 step 3 (not a memo hit, not active)."""
        if self.armed:
            self._lookups += 1
            if self._lookups > LOOKUP_LIMIT:
                raise self._error(
                    f"more than {LOOKUP_LIMIT} lookups (at ${{{path_to_key(s.path)}}})", s
                )
        self._depth += 1

    def frame_finished(self) -> None:
        """The frame returned or raised. The outermost one closes the region."""
        self._depth -= 1
        if self._depth == 0:
            self.armed = False

    def cycle_break(self, self_reentry: bool) -> None:
        """An optional frame caught a re-entry. A self re-entry (``x =
        ${?x}``: its own marker, no frame between) arms nothing; a break
        made further out arms."""
        if not self_reentry:
            self.armed = True

    def joined(self, pieces: list[Val], c: Concat) -> None:
        """A concatenation is about to join ``pieces`` (at least one)."""
        w = _join_weight(pieces)
        if self.armed:
            self._charge(w, c)
        if len(pieces) > 1:
            self._build(w, c.fpath, c.line, c.col)

    def kept(self, pieces: list[Val], c: Concat) -> None:
        """A concatenation is about to be kept with ``pieces`` (§8.2)."""
        self._build(1 + _join_weight(pieces), c.fpath, c.line, c.col)

    def kept_stack(self, entries: int, path: Path) -> None:
        """A field's walk returns a merge stack it keeps (§8.2)."""
        self._build(1 + entries, path, 0, 0)

    def finished(self, result: Val) -> None:
        """The resolve is done, and ``result`` not written out yet."""
        size = self._weigh(result, {}, SIZE_ALLOWANCE + 1, keys=True)
        if size <= SIZE_ALLOWANCE:
            return
        limit, _ = self.size_limits
        if self._weigh(result, {}, limit + 1, keys=True) > limit:
            raise self._too_large(f"more than {limit} weight units", "", 0, 0)

    def looked_up(self, v: Val, s: Subst) -> None:
        """An unrestricted lookup finished with ``v``."""
        if self.armed:
            self._charge(self._written_weight(v), s)

    # ---- counting

    def _charge(self, w: int, at: Subst | Concat) -> None:
        self._weight += w
        if self._weight > self.budget:
            where = (
                f"${{{path_to_key(at.path)}}}"
                if isinstance(at, Subst)
                else f"concatenation in {path_to_key(at.fpath)}"
            )
            raise self._error(f"more than {self.budget} weight units built (at {where})", at)

    def _build(self, w: int, path: Path, line: int, col: int) -> None:
        self._built += w
        if self._built > SIZE_ALLOWANCE and self._built > self.size_limits[1]:
            key = path_to_key(path)
            detail = f"more than {self.size_limits[1]} weight units built (at {key})"
            raise self._too_large(detail, key, line, col)

    def _written_weight(self, root: Val) -> int:
        """The written-out weight of §10.3, kept per instance for this resolve."""
        return self._weigh(root, self._weights, self.budget + 1)

    def _weigh(
        self, root: Val, done: dict[int, tuple[int, Val]], cap: int, keys: bool = False
    ) -> int:
        """The written-out weight of a resolved value: a part shared in
        several places counts once per place. Computed without recursion,
        once per instance (``done``), saturated at ``cap``. With ``keys``, the
        size of §10.4: each key adds its text."""
        todo: list[tuple[Val, bool]] = [(_unwrap(root), False)]
        while todo:
            v, children_done = todo.pop()
            if id(v) in done:
                continue
            parts = self._parts(v)
            if not children_done:
                todo.append((v, True))
                for p in parts:
                    if not _is_short(p):
                        u = _unwrap(p)
                        if id(u) not in done:
                            todo.append((u, False))
                continue
            w = _own_weight(v)
            if keys and isinstance(v, Obj):
                w += sum(map(_key_weight, v.fields))
            for p in parts:
                w += _own_weight(p) if _is_short(p) else done[id(_unwrap(p))][0]
                if w >= cap:
                    w = cap
                    break
            done[id(v)] = (w, v)
        return done[id(_unwrap(root))][0]

    def _parts(self, v: Val) -> list[Val]:
        """What a value's written-out weight adds to its own: a list's items,
        every entry of an object's slots, what an unresolved value keeps
        (allow_unresolved: a concatenation each of its pieces, unjoined, a
        kept concatenation among them flattened into them (§8.2); a merge
        stack its entries; an unresolved substitution nothing)."""
        if isinstance(v, Lst):
            return v.items
        if isinstance(v, Obj):
            return [x for s in v.fields.values() for x in s.stack]
        if isinstance(v, Unresolved):
            if v.stack is not None:  # a merge stack: every entry it kept
                return v.stack
            return v.pieces or []  # a concatenation: each piece, not joined
        return []

    def _error(self, detail: str, at: Subst | Concat) -> ResolutionLimitError:
        key = path_to_key(at.path) if isinstance(at, Subst) else path_to_key(at.fpath)
        return self._limit_error(f"{_MESSAGE}: {detail}", key, at.line, at.col)

    def _too_large(self, detail: str, key: str, line: int, col: int) -> ResolutionLimitError:
        return self._limit_error(f"{_SIZE_MESSAGE}: {detail}", key, line, col)

    def _limit_error(self, message: str, key: str, line: int, col: int) -> ResolutionLimitError:
        origin = f"{self._origin}: " if self._origin else ""  # as the cycle error
        return ResolutionLimitError(f"{origin}{message}", key, line, col)


def _is_short(v: Val) -> bool:
    """A scalar quicker to weigh at every place than to remember."""
    return isinstance(v, Scalar) and len(v.raw) < 256


def _unwrap(v: Val) -> Val:
    """§5.5 only clears flags: a substituted object weighs what its base does."""
    while isinstance(v, Substituted):
        v = v.base
    return v


def _join_weight(pieces: list[Val]) -> int:
    """What a join builds: a scalar's own weight, 1 plus the items of a list,
    1 for an object. Whitespace that §1.3 rule 3 drops (after a list or an
    object) counts nothing."""
    w = 0
    prev: Val | None = None
    for v in pieces:
        if isinstance(prev, (Lst, Obj)) and is_whitespace_string(v):
            continue
        if isinstance(v, Lst):
            w += 1 + len(v.items)
        else:
            w += _own_weight(v)  # a scalar's own weight; 1 for an object
        prev = v
    return w
