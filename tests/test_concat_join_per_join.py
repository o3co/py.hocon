"""py.hocon#93: a concatenation's object joins are folded join by join
(xx.hocon#178, resolution-model §10.2 item 1), item 9's duplicate skip judged
against the joining object's own entries only. Judged against everything
folded from the layers above (one flat fold), the same object joined twice
lost its later join and keys came out in another order.

The expected values are the reference model's (xx.hocon#178, 3f7edcc), key
order included; the documents are #178's ring and the smallest documents of
its concat-join gate families that py main got wrong."""

from __future__ import annotations

import json
import random

import pytest

import hocon
from hocon._internal.resolver.merge import Overlay
from hocon._internal.resolver.substituted import Substituted
from hocon._internal.resolver.values import Obj, Scalar, Slot, Subst, Val

_RING = (
    "a0 = {k1 = 1} ${?a1} {y = ${?a1}} ${?a1}\n"
    "a1 = {k2 = 1} ${?a2} {y = ${?a2}} ${?a2}\n"
    "a2 = {k0 = 1} ${?a0} {y = ${?a0}} ${?a0}\n"
)
_RING_WANT = {
    "a0": {"k1": 1, "k2": 1, "k0": 1, "y": {"k0": 1, "k2": 1, "y": {"k0": 1}}},
    "a1": {"k2": 1, "k0": 1, "y": {"k0": 1}},
    "a2": {"k0": 1},
}

_CASES = {
    "ring": (_RING, _RING_WANT),
    # the same object joined three times before and once after another piece
    "duplicate_0573": (
        (
            "a0 = {k1 = 1} ${?a1} ${?a1} ${?a1} {y = ${?a1}} ${?a1}\n"
            "a1 = {k0 = 1} ${?a0} ${?a0} ${?a0} {y = ${?a0}} ${?a0}\n"
        )
        * 2
        + "pad = [1, 1]\n",
        {
            "a0": {
                "k1": 1,
                "k0": 1,
                "y": {"k0": 1, "k1": 1, "y": {"k0": 1, "k1": 1, "y": {"k0": 1}}},
            },
            "a1": {"k0": 1, "k1": 1, "y": {"k0": 1, "k1": 1, "y": {"k0": 1}}},
            "pad": [1, 1],
        },
    ),
    # a ring of joins written twice, with an object every link shares
    "armed_0166": (
        (
            "a0 = {x = 1} {k1 = 1} ${?a1} {y = ${?a1}} ${?a1}\n"
            "a1 = {x = 1} {k0 = 1} ${?a0} {y = ${?a0}} ${?a0}\n"
        )
        * 2,
        {
            "a0": {
                "x": 1,
                "k1": 1,
                "k0": 1,
                "y": {
                    "x": 1,
                    "k0": 1,
                    "k1": 1,
                    "y": {"x": 1, "k0": 1, "k1": 1, "y": {"x": 1, "k0": 1}},
                },
            },
            "a1": {
                "x": 1,
                "k0": 1,
                "k1": 1,
                "y": {"x": 1, "k0": 1, "k1": 1, "y": {"x": 1, "k0": 1}},
            },
        },
    ),
    # the joined result over a scalar: F6 copies it flagged, with the same fields
    "flagged_0050": (
        _RING + "b = 5\nb = {k1 = 1} ${?a1} {y = ${?a1}} ${?a1}\n",
        {**_RING_WANT, "b": _RING_WANT["a0"]},
    ),
    "flagged_0930": (
        _RING + "b = [1]\nb = {k1 = 1} ${?a1} {y = ${?a1}} ${?a1}\n",
        {**_RING_WANT, "b": _RING_WANT["a0"]},
    ),
}


@pytest.mark.parametrize("allow_unresolved", [False, True], ids=["strict", "allow-unresolved"])
@pytest.mark.parametrize("name", list(_CASES))
def test_joins_are_folded_join_by_join(name: str, allow_unresolved: bool) -> None:
    text, want = _CASES[name]
    cfg = hocon.parse(text, env={}, resolve_substitutions=False)
    got = cfg.resolve(allow_unresolved=allow_unresolved, use_system_environment=False)
    # json.dumps keeps the key order on both sides
    assert json.dumps(got.to_object()) == json.dumps(want)


def _canon(x: Val) -> object:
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


def _form(s: Slot | None) -> object:
    return None if s is None else (s.synth, [_canon(x) for x in s.stack])


def test_the_two_chain_fold_copies_agree() -> None:
    # A concatenation's overlay folds a key in get_field (written out) and in
    # fields (_chain_fold). On the same layers both give the same slot for
    # every key; the layers repeat one object (§5.5 wrappers of it, and the
    # object itself), so item 9's skip is met.
    rng = random.Random(93)
    one = Scalar("1", "number", False)
    keys = ["a", "b", "c"]

    def value() -> list[Val]:
        r = rng.random()
        if r < 0.4:
            return [one]
        inner = Obj({rng.choice(keys): Slot("x", [one], ("x",))}, rng.random() < 0.2)
        return [inner] if r < 0.85 else [inner, one]

    for _ in range(2000):
        shared = Obj({k: Slot(k, value(), (k,)) for k in rng.sample(keys, rng.randint(1, 3))})
        doc = Subst(("d",), False)
        layers: list[Obj] = []
        for _ in range(rng.randint(2, 7)):
            r = rng.random()
            if r < 0.35:
                layers.append(Substituted(shared, doc, ("d",)))
            elif r < 0.55:
                layers.append(shared)
            else:
                picked = rng.sample(keys, rng.randint(1, 3))
                layers.append(Obj({k: Slot(k, value(), (k,)) for k in picked}))
        lazy, bulk = Overlay(list(layers)), Overlay(list(layers))
        lazy.chain = bulk.chain = True
        by_key = {k: _form(lazy.get_field(k)) for k in lazy.field_keys()}
        assert {k: _form(s) for k, s in bulk.fields.items()} == by_key
