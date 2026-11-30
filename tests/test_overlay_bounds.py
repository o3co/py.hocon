"""py.hocon#88: an overlay of many layers with distinct keys (a concatenation
of N objects, joined before a list) is built in time and memory linear in
the layers' keys (§10.2)."""

from __future__ import annotations

import random
import time
from typing import Any

import pytest

import hocon
from hocon._internal.resolver import merge
from hocon._internal.resolver.merge import Overlay
from hocon._internal.resolver.substituted import Substituted
from hocon._internal.resolver.values import Obj, Scalar, Slot, Subst, Val


def _join(n: int, allow_unresolved: bool) -> str:
    objs = "".join(f"o{i} = {{{i} = {i}}}\n" for i in range(n))
    refs = " ".join(f"${{o{i}}}" for i in range(n))
    return objs + f"x = {refs} [1]" + (" ${missing}" if allow_unresolved else "") + "\n"


def _resolve(n: int, allow_unresolved: bool) -> hocon.Config:
    cfg = hocon.parse(_join(n, allow_unresolved), env={}, resolve_substitutions=False)
    return cfg.resolve(allow_unresolved=allow_unresolved, use_system_environment=False)


@pytest.mark.parametrize("allow_unresolved", [False, True], ids=["strict", "allow-unresolved"])
def test_the_join_asks_each_layer_once_per_own_key(
    monkeypatch: pytest.MonkeyPatch, allow_unresolved: bool
) -> None:
    # The objects join into one overlay of N §5.5 wrappers, each with its own
    # key, which §1.3 rule 0 then turns into a list. Building the overlay's
    # field map asked every layer for every key: N^2 lookups, and a cached
    # miss in every wrapper for every key. Count the wrappers' lookups for N
    # and 2N: linear growth is 2x.
    calls = [0]
    orig = Substituted.get_field

    def counted(self: Substituted, k: str) -> Slot | None:
        calls[0] += 1
        return orig(self, k)

    monkeypatch.setattr(Substituted, "get_field", counted)

    def count(n: int) -> int:
        calls[0] = 0
        cfg = _resolve(n, allow_unresolved)
        if not allow_unresolved:
            assert cfg.get_list("x") == [*range(n), 1]
        return calls[0]

    small, large = count(300), count(600)
    assert small > 0
    assert large < 3 * small, (small, large)


@pytest.mark.parametrize("allow_unresolved", [False, True], ids=["strict", "allow-unresolved"])
def test_the_same_wide_object_joined_n_times_asks_the_top_layer_only(
    monkeypatch: pytest.MonkeyPatch, allow_unresolved: bool
) -> None:
    # `${o} ${o} ... [1]` with o's N keys: every key's top slot is a scalar,
    # so its fold stops at the top layer and no lower layer is asked. Asking
    # every layer for every key (py.hocon#88 review) was N x N lookups.
    calls = [0]
    orig = Substituted.get_field

    def counted(self: Substituted, k: str) -> Slot | None:
        calls[0] += 1
        return orig(self, k)

    monkeypatch.setattr(Substituted, "get_field", counted)

    def count(n: int) -> int:
        calls[0] = 0
        o = "o = {" + ", ".join(f"{i} = {i}" for i in range(n)) + "}\n"
        text = o + "x = " + " ".join(["${o}"] * n) + " [1]"
        text += (" ${missing}" if allow_unresolved else "") + "\n"
        cfg = hocon.parse(text, env={}, resolve_substitutions=False)
        cfg = cfg.resolve(allow_unresolved=allow_unresolved, use_system_environment=False)
        if not allow_unresolved:
            assert cfg.get_list("x") == [*range(n), 1]
        return calls[0]

    small, large = count(150), count(300)
    assert small > 0
    assert large < 3 * small, (small, large)


@pytest.mark.parametrize("allow_unresolved", [False, True], ids=["strict", "allow-unresolved"])
def test_a_wide_nested_overlay_is_not_asked_for_keys_it_lacks(
    monkeypatch: pytest.MonkeyPatch, allow_unresolved: bool
) -> None:
    # `x = ${p} ${x} ${o} [1]`: the earlier x is an overlay of N copies of o
    # (N keys), and p's N/2 keys are disjoint from them. Asking that overlay
    # for p's keys is a miss it answers by scanning its N layers: N x N
    # lookups (py.hocon#88 review). A layer is asked only for keys it has.
    calls = [0]
    orig = Substituted.get_field

    def counted(self: Substituted, k: str) -> Slot | None:
        calls[0] += 1
        return orig(self, k)

    monkeypatch.setattr(Substituted, "get_field", counted)

    def count(n: int) -> int:
        calls[0] = 0
        o = "o = {" + ", ".join(f"{i} = {i}" for i in range(n)) + "}\n"
        x = "x = " + " ".join(["${o}"] * n) + "\n"
        p = "p = {" + ", ".join(f"{n + i} = {i}" for i in range(n // 2)) + "}\n"
        text = o + x + p + "x = ${p} ${x} ${o} [1]"
        text += (" ${missing}" if allow_unresolved else "") + "\n"
        cfg = hocon.parse(text, env={}, resolve_substitutions=False)
        cfg = cfg.resolve(allow_unresolved=allow_unresolved, use_system_environment=False)
        if not allow_unresolved:
            assert cfg.get_list("x") == [*range(n), *range(n // 2), 1]
        return calls[0]

    small, large = count(150), count(300)
    assert small > 0
    assert large < 3 * small, (small, large)


def test_a_fold_that_stops_below_the_top_layer_stops_asking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each k_i's fold stops at its second slot: p's object, then the
    # literal's flagged object (F6), which ignores fallbacks. The N copies of
    # o below it are never asked for k_i. Collecting slots until a key's
    # first slot ignored fallbacks asked every copy (py.hocon#88 review): N x N.
    calls = [0]
    orig = Substituted.get_field

    def counted(self: Substituted, k: str) -> Slot | None:
        calls[0] += 1
        return orig(self, k)

    monkeypatch.setattr(Substituted, "get_field", counted)

    def count(n: int) -> int:
        calls[0] = 0
        o = "o = {" + ", ".join(f"k{i} = {{a = 1}}" for i in range(n)) + "}\n"
        p = "p = {" + ", ".join(f"k{i} = {{c = 1}}" for i in range(n)) + "}\n"
        lit = "{" + ", ".join(f"k{i} = 5, k{i} = {{b = 1}}" for i in range(n)) + "}"
        text = o + p + "x = " + " ".join(["${o}"] * n) + f" {lit} ${{p}}\n"
        cfg = hocon.parse(text, env={}, resolve_substitutions=False)
        x = cfg.resolve(use_system_environment=False).get_config("x")
        assert sorted(x.get_config("k0").keys()) == ["b", "c"]
        return calls[0]

    small, large = count(150), count(300)
    assert small > 0
    assert large < 3 * small, (small, large)


def test_nested_overlays_of_one_wide_object_are_not_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Overlay([wide, Overlay([wide]) x N, tail]): the top layer closes wide's
    # N keys and only tail's key stays open. Listing each nested overlay's N
    # keys to choose how to ask it cost N x N keys and memory (py.hocon#91
    # review); asking it for the one open key costs one lookup. Count the
    # keys the overlays list for N and 2N.
    listed = [0]
    orig = Overlay.field_keys

    def counted(self: Overlay) -> list[str]:
        out = orig(self)
        listed[0] += len(out)
        return out

    monkeypatch.setattr(Overlay, "field_keys", counted)
    one = [Scalar("1", "number", False)]

    def count(n: int) -> int:
        listed[0] = 0
        wide = Obj({f"k{i}": Slot(f"k{i}", one, (f"k{i}",)) for i in range(n)})
        tail = Obj({"t": Slot("t", one, ("t",))})
        ov = Overlay([wide, *[Overlay([wide]) for _ in range(n)], tail])
        assert len(ov.fields) == n + 1
        return listed[0]

    small, large = count(300), count(600)
    assert small > 0
    assert large < 3 * small, (small, large)


@pytest.mark.parametrize("deep", [1, 2], ids=["one-level", "two-levels"])
def test_a_shared_key_nests_as_deep_as_before(deep: int) -> None:
    # Each object shares a key whose objects fold into a chain of nested
    # overlays, one per object. A lookup through the chain costs one frame
    # per level, as on main: 600 levels resolve (py.hocon#88 review: a fold
    # split into generators cost four frames per level, and failed from
    # about 250).
    n = 600
    inner = "{a%d = %d}"
    for _ in range(deep):
        inner = "{k = " + inner + "}"
    objs = "".join(f"o{i} = " + inner % (i, i) + "\n" for i in range(n))
    text = objs + "x = " + " ".join(f"${{o{i}}}" for i in range(n)) + "\n"
    cfg = hocon.parse(text, env={}, resolve_substitutions=False)
    got = cfg.resolve(use_system_environment=False).get_config("x" + ".k" * deep)
    assert got.get_int("a0") == 0 and got.get_int(f"a{n - 1}") == n - 1


def test_get_field_folds_in_its_own_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    # A lookup through nested overlays recurses through get_field; a fold
    # step called from it (a _Fold) adds a frame at the leaf, which cost a
    # level of nesting on a shared key two levels deep (987 against main's
    # 988, py.hocon#91 review). get_field writes the step out.
    made = [0]
    orig = merge._Fold.__init__

    def counted(self: Any) -> None:
        made[0] += 1
        orig(self)

    monkeypatch.setattr(merge._Fold, "__init__", counted)
    one = [Scalar("1", "number", False)]
    def child(i: int) -> Obj:
        return Obj({f"a{i}": Slot(f"a{i}", one, ("k", f"a{i}"))})

    layers = [Obj({"k": Slot("k", [child(i)], ("k",))}) for i in range(3)]
    assert Overlay(layers).get_field("k") is not None
    assert made[0] == 0


def test_a_layer_met_again_reuses_its_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    # The same nested overlay as N layers: its keys are worked out once per
    # pass, not at each occurrence (py.hocon#91 review).
    calls = [0]
    orig = merge._known_keys

    def counted(layer: Obj, n_open: int) -> Any:
        calls[0] += 1
        return orig(layer, n_open)

    monkeypatch.setattr(merge, "_known_keys", counted)
    one = [Scalar("1", "number", False)]
    top = Obj({f"k{i}": Slot(f"k{i}", [Obj({})], (f"k{i}",)) for i in range(50)})
    nested = Overlay([Obj({f"k{i}": Slot(f"k{i}", one, (f"k{i}",))}) for i in range(8)])
    assert len(Overlay([top, *[nested] * 100]).fields) == 50
    assert calls[0] == 1  # the nested overlay, once for its 100 occurrences


def _random_layers(rng: random.Random) -> list[Obj]:
    keys = ["a", "b", "c", "d"]
    one = Scalar("1", "number", False)

    def value() -> list[Val]:
        r = rng.random()
        if r < 0.4:
            return [one]
        inner = Obj({"x": Slot("x", [one], ("x",))}, rng.random() < 0.3)
        return [inner] if r < 0.8 else [inner, one]

    shared = Obj({k: Slot(k, value(), (k,)) for k in rng.sample(keys, rng.randint(1, 4))})
    doc = Subst(("d",), False)
    out: list[Obj] = []
    for _ in range(rng.randint(1, 8)):
        r = rng.random()
        if r < 0.3:
            out.append(Substituted(shared, doc, ("d",)))  # §5.5 wrappers of one object
        elif r < 0.4:
            out.append(shared)
        else:
            picked = rng.sample(keys, rng.randint(1, 4))
            out.append(Obj({k: Slot(k, value(), (k,)) for k in picked}, rng.random() < 0.2))
    return out


def _canon(x: Val) -> Any:
    if isinstance(x, Obj):
        fields = []
        for k in x.field_keys():
            f = x.get_field(k)
            assert f is not None
            fields.append((k, [_canon(e) for e in f.stack]))
        return ("obj", x.flag, fields)
    if isinstance(x, Scalar):
        return ("scalar", x.raw, x.value_type)
    return ("other", type(x).__name__, id(x))


def _form(s: Slot | None) -> Any:
    return None if s is None else (s.synth, [_canon(x) for x in s.stack])


def test_the_two_fold_copies_agree() -> None:
    # get_field writes the fold step out; _fold_all (fields) uses _Fold. On
    # the same layers both give the same slot for every key: the same
    # entries in the same order (a folded entry is built anew on each
    # overlay, so entries are compared by their form).
    rng = random.Random(88)
    for _ in range(2000):
        layers = _random_layers(rng)
        lazy, bulk = Overlay(list(layers)), Overlay(list(layers))
        keys = lazy.field_keys()
        by_key = {k: _form(lazy.get_field(k)) for k in keys}
        assert {k: _form(s) for k, s in bulk.fields.items()} == by_key


def test_a_key_walk_starts_from_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    # A key walk recurses through nested overlays, so where it starts sets
    # how deep a document can nest. Every walk starts in Overlay.fields, as
    # on main: started two frames below it (_fold_all counting a nested
    # layer's keys), the shared-key shape loaded one level less than main
    # (984 against 985 under the default recursion limit).
    import sys

    orig = Overlay.field_keys
    callers: set[str] = set()

    def walking(self: Overlay) -> list[str]:
        if self._keys is None and self._kref is None:  # this call walks
            callers.add(sys._getframe(1).f_code.co_name)
        return orig(self)

    monkeypatch.setattr(Overlay, "field_keys", walking)
    n = 50
    objs = "".join(f"o{i} = {{k = {{a{i} = {i}}}}}\n" for i in range(n))
    text = objs + "x = " + " ".join(f"${{o{i}}}" for i in range(n)) + "\n"
    hocon.parse(text, env={}).to_object()
    assert callers == {"fields"}


def test_a_wrapper_does_not_record_a_miss() -> None:
    # A miss is answered by the base again; recorded, it cost an entry per
    # missing key in every wrapper (py.hocon#88).
    base = Obj({"k": Slot("k", [Scalar("1", "number", False)], ("d", "k"))})
    w = Substituted(base, Subst(("d",), True), ("d",))
    for i in range(100):
        assert w.get_field(f"missing{i}") is None
    hit = w.get_field("k")
    assert hit is not None and w.get_field("k") is hit  # a hit is still kept
    assert w._cache == {"k": hit}


def test_push_top_does_not_shift_the_layers() -> None:
    # consolidate adds each object of `${a} ${b} ...` on top of one overlay;
    # inserting at the front of a list moved every layer below it, O(N) per
    # object. 100k pushes take about 0.01 s as a deque and about 2 s as a
    # list (CPU, Apple M-series).
    one = [Scalar("1", "number", False)]
    layers = [Obj({str(i): Slot(str(i), one, (str(i),))}) for i in range(100_000)]
    ov = Overlay([layers[-1]])
    t0 = time.process_time()
    for layer in reversed(layers[:-1]):
        ov.push_top(layer)
    elapsed = time.process_time() - t0
    assert list(ov.layers) == layers
    assert elapsed < 0.5, elapsed
