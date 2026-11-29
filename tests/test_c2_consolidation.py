"""xx.hocon#167 (the C2 consolidation of the resolution model): what the
fixtures (rv166-rv169, dr54-dr61) and the sibling gate do not reach."""

from __future__ import annotations

import pytest

import hocon
from hocon import ResolveError
from hocon._internal.resolver.merge import fold_entries
from hocon._internal.resolver.substitution_resolver import SubstitutionResolver
from hocon._internal.resolver.types import ResolveOptions
from hocon._internal.resolver.values import Obj, Patch, Scalar, Slot
from hocon._internal.resolver.views import ROOT_VIEW, Below


def test_an_ancestor_that_resolves_to_nothing_ends_the_lookup() -> None:
    # Sibling gate A_02415 (the reference model's outcome in both modes):
    # b's look-back ${?b} gives nothing, so ${b.x.z} and ${b.x} find nothing.
    text = "c = ${b.x}\nb = ${?b}\nz.y.z = {}\nb = ${b.x.z}\n"
    with pytest.raises(ResolveError, match="could not resolve"):
        hocon.parse(text, env={})
    cfg = hocon.parse(text, env={}, resolve_substitutions=False).resolve(
        allow_unresolved=True, use_system_environment=False
    )
    assert not cfg.is_resolved()
    with pytest.raises(hocon.NotResolvedError):
        cfg.get_string("c")


def _n(v: str) -> Scalar:
    return Scalar(v, "number", False)


def test_a_raw_leaf_binds_only_the_mapped_slots_of_its_own_path() -> None:
    # §3.4 (#158): the raw leaf a's stack has three object entries. The view
    # maps a.x: the entry that has x at a.x gets the mapped stack; an entry
    # without x, and one whose x is another path's slot, are left as they are.
    x = Slot("x", [_n("1")], ("a", "x"))
    own = Obj({"x": x})
    without = Obj({"y": Slot("y", [_n("2")], ("a", "y"))})
    elsewhere = Obj({"x": Slot("x", [_n("3")], ("b", "x"))})
    view = ROOT_VIEW.with_(x, Below([_n("7"), _n("8"), _n("9")], 1, fold_entries))
    r = SubstitutionResolver(Obj({}), ResolveOptions())
    st = [own, without, elsewhere]
    bound = r._bind(st, view, view.paths_below(("a",)), 1)
    assert bound is not st and bound[1] is without and bound[2] is elsewhere
    assert isinstance(bound[0], Patch)
    got = bound[0].get_field("x")
    # the substitute below the first entry, folded: 8 ignores fallbacks
    assert got is not None and [e.raw for e in got.stack if isinstance(e, Scalar)] == ["8"]
    assert got.origin is x  # an alias of the mapped slot: the same identity
    untouched = [without, elsewhere]
    assert r._bind(untouched, view, [("a", "x")], 1) is untouched  # nothing mapped: the same stack


@pytest.mark.parametrize(
    "text",
    [
        "c = [${m}]\nc = {a = ${n}}\nd = ${c} [1]\n",
        "c = [${m}]\nc = {a = ${n}}\nd = [1] ${c}\n",
        "c = [${m}]\nc = {a = ${n}}\nd = ${c} {y = 1}\ne = ${d} [1]\n",
    ],
    ids=["before-list", "after-list", "merged-then-list"],
)
def test_a_pending_merge_whose_entries_only_hold_unresolved_values(text: str) -> None:
    # §8.2 (xx.hocon#167 dk2): c keeps two entries, each only holding an
    # unresolved value, the top an object that carries no ignored fallbacks:
    # a pending merge, NotResolved next to a list, as the reference model
    # (py had required an entry kept unresolved itself; review of #167).
    cfg = hocon.parse(text, env={}, resolve_substitutions=False)
    with pytest.raises(hocon.NotResolvedError):
        cfg.resolve(allow_unresolved=True, use_system_environment=False)


def test_a_long_run_of_objects_in_a_kept_concatenation_stays_flat() -> None:
    # §8.2's join check over 1,500 object pieces before a list: the run is
    # joined as consolidate joins it (one flat overlay), not one nested
    # overlay per piece, which exhausted the stack (Codex review of #167).
    text = "o = {0 = 42}\nx = " + " ".join(["${o}"] * 1500) + " [1] ${missing}\n"
    cfg = hocon.parse(text, env={}, resolve_substitutions=False)
    assert not cfg.resolve(allow_unresolved=True, use_system_environment=False).is_resolved()


def test_a_kept_stack_is_classified_once_for_all_its_references(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # §10.2: every ${b} meets the same memoized kept stack of N entries;
    # whether it carries ignored fallbacks is computed once, not per
    # reference (that was O(N) per reference: quadratic).
    from hocon._internal.resolver import values

    calls = [0]
    orig = values.carries_stack

    def counted(st: list[object]) -> bool:
        calls[0] += 1
        return orig(st)  # type: ignore[arg-type]

    from hocon._internal.resolver import substitution_resolver

    monkeypatch.setattr(values, "carries_stack", counted)
    monkeypatch.setattr(substitution_resolver, "carries_stack", counted, raising=False)
    n = 300
    text = "b = {y = 1}\n" + "b = ${missing}\n" * n + "l = [" + ", ".join(["${b}"] * n) + "]\n"
    hocon.parse(text, env={}, resolve_substitutions=False).resolve(
        allow_unresolved=True, use_system_environment=False
    )
    assert calls[0] < 20


@pytest.mark.parametrize("allow_unresolved", [False, True], ids=["strict", "allow-unresolved"])
def test_w2_shadow_check_does_not_rescan_the_stack(
    monkeypatch: pytest.MonkeyPatch, allow_unresolved: bool
) -> None:
    # §10.2: a restricted ${a.x} walks objects alternating with raw lists;
    # each object's W2 shadow check (§3.2) reads the walk's kept flag rather
    # than scanning the stack merged so far for an Unresolved entry, which
    # was O(N) per object: quadratic. Count the Unresolved type checks the
    # resolver makes for N and 2N objects: linear growth is about 2x.
    import builtins

    from hocon._internal.resolver import substitution_resolver
    from hocon._internal.resolver.values import Unresolved

    calls = [0]

    def counted(obj: object, cls: type | tuple[type, ...]) -> bool:
        if cls is Unresolved:
            calls[0] += 1
        return builtins.isinstance(obj, cls)

    monkeypatch.setattr(substitution_resolver, "isinstance", counted, raising=False)

    def count(n: int) -> int:
        calls[0] = 0
        text = "r = ${a.x}\n" + "a = [${?v}]\na = {x = 1}\n" * n + "a = {x = 1, y = ${?u}}\n"
        cfg = hocon.parse(text, env={}, resolve_substitutions=False).resolve(
            allow_unresolved=allow_unresolved, use_system_environment=False
        )
        assert cfg.get_int("r") == 1
        return calls[0]

    small, large = count(200), count(400)
    assert small > 0
    assert large < 3 * small, (small, large)
