"""py.hocon#88: an overlay of many layers with distinct keys (a concatenation
of N objects, joined before a list) is built in time and memory linear in
the layers' keys (§10.2)."""

from __future__ import annotations

import time

import pytest

import hocon
from hocon._internal.resolver.merge import Overlay
from hocon._internal.resolver.substituted import Substituted
from hocon._internal.resolver.values import Obj, Scalar, Slot, Subst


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
