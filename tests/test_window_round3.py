"""Round 3 of the resolution-model contract (o3co/xx.hocon#150).

- §11 J8 [o3co]: a reference that §5.5 creates is marked as (the document
  substitution at the root of its creation chain, its path), not as the new
  instance (§6.1, §10.1). rv150–rv155 pin it in xx.hocon; the sources are
  inlined here because the corpus CI fetches may not have them yet.
- §8.2: a concatenation is kept unjoined only when a piece is an unresolved
  substitution, a kept stack or a kept concatenation; a kept concatenation
  used as a piece is flattened into the enclosing one. An unresolved object
  next to a list is a type error (dr49).
- §10.2 items 6–10: the cost bounds. Each is checked by what it forbids (a
  field map built, a stack copied, a value folded under itself, a level looked
  up twice), not by wall-clock time, except the alias chains, which run in a
  subprocess with a time cap so that a regression fails instead of hanging.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from typing import Any

import pytest

import hocon
from hocon import ParseError, ResolveError
from hocon._internal.resolver import limits, merge, structure_builder
from hocon._internal.resolver.convert import to_hocon
from hocon._internal.resolver.substituted import Substituted
from hocon._internal.resolver.substitution_resolver import SubstitutionResolver
from hocon._internal.resolver.types import ResolveOptions
from hocon._internal.resolver.values import (
    Lst,
    Obj,
    Patch,
    Rest,
    Scalar,
    Slot,
    Subst,
    Unresolved,
    carries_stack,
)


def _value(text: str) -> Any:
    return hocon.parse(text, env={}).to_object()


def _deferred(text: str) -> hocon.Config:
    return hocon.parse(text, env={}, resolve_substitutions=False)


# --------------------------------------------------------------- §11 J8

_J8_CASES = [
    (
        "rv150",
        "x = ${?d.k}\nd = {k = ${?d.k} [1]} ${?a}\nd.k = [${?c}]\nd = ${?d}\n",
        {"d": {"k": []}, "x": []},
    ),
    (
        "rv151",
        "d = {k = ${?d.k} [1]} ${?a}\nd.k = [${?c}]\nd = ${?d}\nx = ${?d.k}\n",
        {"d": {"k": []}, "x": []},
    ),
    (
        "rv152",
        "e = {k = ${?d.k} [1]} ${?e.k}\nd = ${?c} {k = ${?c} [1]}\n"
        "d.k = [${?d.k}]\nd = ${?d}\n",
        {"d": {"k": []}, "e": {"k": [1]}},
    ),
    (
        "rv153",
        "d = ${?d.k} {k += 1}\nd.k = [${?e.k}]\nd = ${?d}\n"
        "d = {k = ${?d.k}} ${?d.k.m}\na = {}\na = ${?d.k}\n",
        {"a": [], "d": {"k": []}},
    ),
    # rv155 (o3co-J8): Lightbend gives p = [1]; J8 leaves p absent (#149).
    (
        "rv155",
        "p = ${?d.k}\nd = {k = [1]} ${?p}\nd = ${?d}\nd.k = ${?zz}\nd = ${?d}\n",
        {"d": {"k": [1]}},
    ),
]


@pytest.mark.parametrize(
    ("text", "want"), [c[1:] for c in _J8_CASES], ids=[c[0] for c in _J8_CASES]
)
def test_created_reference_marker_terminates(text: str, want: Any) -> None:
    assert _value(text) == want


def test_created_reference_reentry_required_is_a_cycle_error() -> None:
    # rv154 (o3co-J8): Lightbend gives {d: {k: [1]}, p: [1]}; J8 a cycle error.
    # It must be the cycle error, not the nesting guard's ParseError.
    text = "p = ${?d.k}\nd = {k = [1]} ${?p}\nd.k = ${?zz}\nd = ${d}\n"
    with pytest.raises(ResolveError, match="cycle") as e:
        _value(text)
    assert not isinstance(e.value, ParseError)


def _carrying_base() -> Obj:
    # k's stack has two entries and ignores fallbacks (its bottom entry is a
    # scalar): it carries (§5.5).
    return Obj({"k": Slot("k", [Obj({}), Scalar("1", "number", False)], ("d", "k"))})


def test_created_reference_is_marked_by_its_root_and_path() -> None:
    doc = Subst(("d",), True)
    first = Substituted(_carrying_base(), doc, ("d",)).get_field("k")
    second = Substituted(_carrying_base(), doc, ("d",)).get_field("k")
    assert first is not None and second is not None
    r1, r2 = first.stack[0], second.stack[0]
    assert isinstance(r1, Subst) and isinstance(r2, Subst)
    assert r1 is not r2
    assert r1.marker == r2.marker  # the same marker however often it is created
    assert r1.marker != doc.marker
    assert doc.marker == id(doc)  # a document reference is its own instance
    # A reference created from an object that a created reference returned
    # keeps the document reference at the root of the chain.
    inner = Substituted(
        Obj({"m": Slot("m", [Obj({}), Scalar("1", "number", False)], ("d", "k", "m"))}),
        r1,
        ("d", "k"),
    ).get_field("m")
    assert inner is not None and isinstance(inner.stack[0], Subst)
    assert inner.stack[0].root is doc
    other = Substituted(_carrying_base(), doc, ("e",)).get_field("k")
    assert other is not None and isinstance(other.stack[0], Subst)
    assert other.stack[0].marker != r1.marker  # another path is another marker


# --------------------------------------------------------------- §8.2 kept concatenations


def test_unresolved_object_next_to_a_list_is_a_type_error() -> None:
    # dr49: Lightbend 1.4.10 raises WrongType at resolve().
    cfg = _deferred("x = {k = ${missing}}\ny = ${x} [1, 2, 3]\n")
    with pytest.raises(ResolveError, match="cannot concatenate"):
        cfg.resolve(allow_unresolved=True, use_system_environment=False)


def test_list_next_to_an_unresolved_object_is_a_type_error() -> None:
    cfg = _deferred("x = {k = ${missing}}\ny = [1] ${x}\n")
    with pytest.raises(ResolveError, match="cannot concatenate"):
        cfg.resolve(allow_unresolved=True, use_system_environment=False)


def test_kept_concatenation_is_flattened_into_the_enclosing_one() -> None:
    # `a` is kept (${missing} is unresolved); used as a piece of `b`, its known
    # list meets the object: WrongType, as in Lightbend.
    cfg = _deferred("a = ${missing} [1]\nb = ${a} {x = 2}\n")
    with pytest.raises(ResolveError, match="cannot concatenate"):
        cfg.resolve(allow_unresolved=True, use_system_environment=False)


def test_numeric_object_next_to_a_list_converts_first() -> None:
    # §1.3 rule 0 comes first: the object converts to a list, which joins
    # (Lightbend: [${missing}, 1]). The item stays unresolved.
    cfg = _deferred("x = {0 = ${missing}}\ny = ${x} [1]\n")
    out = cfg.resolve(allow_unresolved=True, use_system_environment=False)
    assert out.is_resolved() is False  # y's first item is still ${missing}


def test_kept_concatenation_still_loads_when_its_pieces_agree() -> None:
    cfg = _deferred("a = ${missing} [1]\nb = ${a} [2]\nc = x${missing}\nd = ${c}y\n")
    out = cfg.resolve(allow_unresolved=True, use_system_environment=False)
    assert out.is_resolved() is False


# --------------------------------------------------------------- §10.2 item 6 / 7


def _resolve_model(text: str) -> object:
    """Resolve and convert to public values (which lists every key of the
    result), without the public API's copies around it."""
    tree = hocon.parse(text, env={}, resolve_substitutions=False)._res_obj_root
    assert tree is not None
    opts = ResolveOptions(env={}, use_system_environment=False)
    return to_hocon(SubstitutionResolver(tree, opts).resolve())


def _count_field_maps(monkeypatch: pytest.MonkeyPatch, cls: type[Obj]) -> list[int]:
    built = [0]
    prop = cls.__dict__["fields"]

    def fields(self: Obj) -> Any:
        if self._fields is None:
            built[0] += 1
        return prop.fget(self)

    monkeypatch.setattr(cls, "fields", property(fields))
    return built


def test_overlay_keys_walk_through_substituted_wrappers(monkeypatch: pytest.MonkeyPatch) -> None:
    # selfcat: every assignment lists the keys of an overlay over a §5.5
    # wrapper of the previous one. Listing them builds no wrapper field map.
    built = _count_field_maps(monkeypatch, Substituted)
    text = "a = {}\n" + "".join(f"a = ${{a}} {{k{i} = {i}}}\n" for i in range(60))
    _resolve_model(text)
    assert built[0] == 0


def test_carries_is_answered_without_a_field_map(monkeypatch: pytest.MonkeyPatch) -> None:
    # subst_patch_nested / subst_overlay_nested: each reader's restricted
    # result is a new patch (or overlay); asking whether it carries ignored
    # fallbacks must not build its field map.
    patches = _count_field_maps(monkeypatch, Patch)
    n = 50
    readers = "".join(f"r{i} = ${{p.a.k{i}.v}}\n" for i in range(n))
    keys = ", ".join(f"k{i} {{ v = {i} }}" for i in range(n))
    _resolve_model(readers + f"p = ${{o}}\no = {{ a = {{ u = ${{?nope}}, {keys} }} }}\n")
    assert patches[0] == 0


# --------------------------------------------------------------- §10.2 item 8


@pytest.mark.parametrize(
    "text",
    [
        "k = [${?u}]\n" * 200,  # many_writes: F3 / F4
        "a.k = [${?u}]\n" * 200,  # nested_writes: F5, then F4 below it
        "".join(f"a.k{i} = {i}\n" for i in range(200)),  # path_widen: F5
        "a { b = 1 }\n" + "".join(f"a {{ c{i} = ${{?u}} }}\n" for i in range(200)),
    ],
    ids=["many_writes", "nested_writes", "path_widen", "object_writes"],
)
def test_parse_time_writes_copy_nothing(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    def no_copy(*_a: object, **_k: object) -> object:
        raise AssertionError("a parse-time write copied a stack or an object")

    monkeypatch.setattr(merge, "fallback", no_copy)
    monkeypatch.setattr(merge, "_merge_obj", no_copy)
    monkeypatch.setattr(structure_builder, "fallback", no_copy, raising=False)
    _deferred(text)


def test_parse_time_writes_keep_the_stack_order() -> None:
    text = "k = ${?u1}\nk = ${?u2}\nk = 3\nm = ${?u}\nm = [1]\nm = ${?v}\n"
    assert _value(text) == {"k": 3, "m": [1]}
    assert _value("a.k = [${?u}]\na.k = [1]\na.k += 2\n") == {"a": {"k": [1, 2]}}


@pytest.mark.parametrize(
    ("text", "want"),
    [
        # rv156–rv158: an object concatenation joined while parsing sees
        # ordinary stacks, although the parser wrote them in place.
        ("a = {x = ${?u_a}, x = ${?u_b}} {x = ${?u_c}}\n", {"a": {}}),
        (
            "p = 1\nq = 2\na = {x = ${?u_a}, x = ${?q}} {x = ${?u_c}}\n"
            "b = {y = ${p}, y = ${q}} {y = ${?u_d}}\n",
            {"a": {"x": 2}, "b": {"y": 2}, "p": 1, "q": 2},
        ),
        (
            "z = [1]\nw = [2]\na = {x = ${z}, x = ${w}} {x = ${w}, x = ${a.x} [3]}\n",
            {"a": {"x": [2, 3]}, "w": [2], "z": [1]},
        ),
    ],
    ids=["rv156", "rv157", "rv158"],
)
def test_parse_time_concatenation_sees_ordinary_stacks(text: str, want: Any) -> None:
    assert _value(text) == want


def test_an_included_object_is_not_written_in_place(tmp_path: Any) -> None:
    # The parser writes in place only into what it built: an included file's
    # objects are copied before a later write merges into them.
    (tmp_path / "inc.conf").write_text("a { x = 1 }\nb = [${?u}]\n")
    text = 'include "inc.conf"\na { y = 2 }\nb = [3]\ninclude "inc.conf"\nc = ${a}\n'
    out = hocon.parse(text, base_dir=str(tmp_path), env={}).to_object()
    assert out == {"a": {"x": 1, "y": 2}, "b": [], "c": {"x": 1, "y": 2}}


# --------------------------------------------------------------- §10.2 item 9


def _alias_chain(kind: str, n: int) -> str:
    if kind == "list":
        head = "z = ${?o.x.y}\nt0 = [${r}]\nr = 5\n"
        body = "".join(f"t{i} = ${{t{i - 1}}}\nt{i} = ${{t{i - 1}}}\n" for i in range(1, n + 1))
        return head + body + f"o = {{x = ${{t{n}}}}}\n"
    head = "z = ${?o.x.y}\ns0 = {x = [${r}]}\nr = 5\n"
    body = "".join(f"s{i} = ${{s{i - 1}}}\ns{i} = ${{s{i - 1}}}\n" for i in range(1, n + 1))
    return head + body + f"o = ${{s{n}}}\n"


_RUN = textwrap.dedent(
    """
    import json, sys
    import hocon
    text = sys.stdin.read()
    try:
        if sys.argv[1] == "parse":
            out = hocon.parse(text, env={}).to_object()
        else:
            cfg = hocon.parse(text, env={}, resolve_substitutions=False)
            out = cfg.resolve(allow_unresolved=True, use_system_environment=False).to_object()
        print(json.dumps(out))
    except Exception as e:
        print("ERR " + type(e).__module__ + "." + type(e).__name__)
    """
)


def _run_capped(text: str, mode: str, cap: float) -> str:
    """Resolve in a subprocess under the default recursion limit: a
    regression to the exponential walk times out instead of hanging."""
    done = subprocess.run(
        [sys.executable, "-c", _RUN, mode],
        input=text,
        capture_output=True,
        text=True,
        timeout=cap,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout.strip()


@pytest.mark.parametrize("kind", ["list", "obj"])
@pytest.mark.parametrize("mode", ["parse", "deferred"])
def test_alias_chain_written_twice_is_not_exponential(kind: str, mode: str) -> None:
    # list_alias_chain / obj_alias_chain at n = 100: 2^100 entries before.
    out = json.loads(_run_capped(_alias_chain(kind, 100), mode, 60))
    assert "z" not in out and out["o"] == {"x": [5]}


@pytest.mark.parametrize("kind", ["list", "obj"])
@pytest.mark.parametrize("mode", ["parse", "deferred"])
def test_alias_chain_past_the_stack_is_a_typed_error(kind: str, mode: str) -> None:
    # 5,000 levels read first need a Python frame per level. Past the
    # interpreter's stack the resolve fails with the library's typed error
    # (ParseError from parse, ResolveError from Config.resolve, as documented
    # in the README), never a bare RecursionError, and it fails at once
    # rather than after an exponential walk.
    out = _run_capped(_alias_chain(kind, 5000), mode, 60)
    want = "ERR hocon.errors.ParseError" if mode == "parse" else "ERR hocon.errors.ResolveError"
    assert out == want


def test_value_folded_under_itself_is_skipped_but_kept_entries_are_not() -> None:
    # Strict: two substitutions of the same memoized value fold once.
    assert _value("b = {x = 1}\na = ${b}\na = ${b}\n") == {"a": {"x": 1}, "b": {"x": 1}}
    # allow_unresolved: a kept entry is never skipped (Lightbend keeps both).
    cfg = _deferred("b = ${m}\na = ${b}\na = ${b}\n")
    out = cfg.resolve(allow_unresolved=True, use_system_environment=False)
    assert out.is_resolved() is False


# --------------------------------------------------------------- §10.2 item 10


def test_deep_path_is_looked_up_once_per_level(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = [0]
    orig = SubstitutionResolver._value_of

    def counted(self: SubstitutionResolver, *a: Any) -> Any:
        calls[0] += 1
        return orig(self, *a)

    monkeypatch.setattr(SubstitutionResolver, "_value_of", counted)

    def walks(n: int) -> int:
        calls[0] = 0
        path = ".".join(["a"] + ["k"] * n)
        _resolve_model(f"z = ${{{path}}}\na = {'{k = ' * n}1{'}' * n}\n")
        return calls[0]

    small, large = walks(60), walks(120)
    assert large <= 2 * small + 10  # linear in the depth, not quadratic


def test_a_restriction_shares_its_path_and_compares_by_content() -> None:
    # §10.2 item 10: each level's restriction is a cursor into the one path.
    a = Rest.of(("a", "k", "x"), 1)
    b = Rest.of(("z", "k", "x"), 1)  # another path, the same suffix
    assert a == b and hash(a) == hash(b) and list(a) == ["k", "x"]
    assert a.head == "k" and len(a) == 2
    t = a.tail()
    assert t._path is a._path  # shared, not copied
    assert t == b.tail() and list(t) == ["x"] and len(t.tail()) == 0
    assert a != t and a != Rest.of(("k", "y"), 0)


def _chain_values(kind: str, n: int) -> dict[str, Any]:
    v: Any = [5] if kind == "list" else {"x": [5]}
    return {(f"t{i}" if kind == "list" else f"s{i}"): v for i in range(n + 1)}


@pytest.mark.parametrize("kind", ["list", "obj"])
def test_alias_chain_written_twice_in_process(kind: str) -> None:
    # The same documents as the capped subprocess tests above, small enough
    # to run in this process: they pin the values (and give the coverage run
    # the fold-once paths). The subprocess test at n = 100 is the regression
    # guard for the bound; at n = 12 an exponential walk still finishes.
    text = _alias_chain(kind, 12)
    assert _value(text) == {"o": {"x": [5]}, "r": 5, **_chain_values(kind, 12)}
    out = _deferred(text).resolve(allow_unresolved=True, use_system_environment=False)
    assert out.get("o.x") == [5]


def test_numeric_object_holding_a_kept_stack_converts_to_an_unresolved_item() -> None:
    # §1.3 rule 0 under allow_unresolved: x.0 keeps an object over ${U} (a
    # kept stack); converted to a list, it is one unresolved item next to 1.
    text = "x { 0 = ${U} }\nx { 0 = {a = 1} }\ny = ${x} [1]\n"
    out = _deferred(text).resolve(allow_unresolved=True, use_system_environment=False)
    assert out.is_resolved() is False
    with pytest.raises(hocon.NotResolvedError):
        out.get("y")
    with pytest.raises(ResolveError, match="could not resolve"):
        _value(text)
    # The item keeps the whole stack (the object over ${U}), marked by ${U}.
    tree = _tree(text)
    opts = ResolveOptions(env={}, use_system_environment=False, allow_unresolved=True)
    root = SubstitutionResolver(tree, opts).resolve()
    assert isinstance(root, Obj)
    y = root.fields["y"].stack[0]
    assert isinstance(y, Lst) and len(y.items) == 2
    item, last = y.items
    assert isinstance(item, Unresolved) and isinstance(item.value, Subst)
    assert item.value.path == ("U",)
    assert item.stack is not None and len(item.stack) == 2
    assert isinstance(item.stack[0], Obj) and isinstance(last, Scalar) and last.raw == "1"


# --------------------------------------------------------------- lazy objects = their field map


def _tree(text: str) -> Obj:
    tree = hocon.parse(text, env={}, resolve_substitutions=False)._res_obj_root
    assert tree is not None
    return tree


def _eager(o: Obj) -> tuple[list[str], int, set[str]]:
    fields = o.fields
    return list(fields), len(fields), {k for k, s in fields.items() if carries_stack(s.stack)}


def _lazy(o: Obj) -> tuple[list[str], int, set[str]]:
    return list(o.field_keys()), o.nkeys(), set(o.carrying())


# `a` holds k = 5 under k = {x = 1} (F6 flags the object), so `a` carries
# ignored fallbacks (§5.5); `b` and `c` do not.
_DOC = "o { a { k = 5, k = {x = 1} }, b = 1, c { d = 2 } }\np { c { e = 3 }, f = 4 }\n"


@pytest.mark.parametrize(
    "build",
    [
        lambda o: Patch(o, "b", None),  # a key removed
        lambda o: Patch(o, "a", Slot("a", [Obj({})], ("o", "a"), True)),  # replaced, clean
        lambda o: Patch(o, "c", o.fields["a"]),  # replaced by a carrying field
        lambda o: Patch(Patch(o, "b", None), "zz", None),  # removing an absent key
        lambda o: Substituted(o, Subst(("o",), False), ("o",)),
    ],
    ids=["removed", "replaced", "replaced-carrying", "absent", "substituted"],
)
def test_patch_and_substituted_answer_as_their_field_map(build: Any) -> None:
    # §10.2 items 6 and 7: keys, key count and carrying keys are answered
    # without the field map, and must equal what the field map gives.
    o = _tree(_DOC).fields["o"].stack[0]
    assert isinstance(o, Obj)
    assert _lazy(build(o)) == _eager(build(o))


def test_overlay_answers_as_its_merged_fields() -> None:
    tree = _tree(_DOC)
    o, p = tree.fields["o"].stack[0], tree.fields["p"].stack[0]
    assert isinstance(o, Obj) and isinstance(p, Obj)

    def build() -> merge.Overlay:
        # A nested overlay, a patch and a §5.5 wrapper as layers. (Which
        # layer is the widest changes only the cost, not the answer.)
        inner = merge.Overlay([Patch(o, "b", None), p])
        return merge.Overlay([Substituted(p, Subst(("p",), False), ("p",)), inner, o])

    keys, n, carrying = _lazy(build())
    assert keys == ["a", "b", "c", "f"]  # bottom layer first (F5)
    assert n == 4
    assert carrying == _eager_carrying(build()) == {"a"}


def _eager_carrying(ov: merge.Overlay) -> set[str]:
    return {k for k, s in ov.fields.items() if carries_stack(s.stack)}


def test_overlay_carrying_looks_at_keys_outside_the_widest_layer() -> None:
    # r is the widest layer. k carries only once folded (F6 flags q's object
    # over r's 5), and a is held only by o: both are candidates although the
    # widest layer does not list them as carrying.
    doc = "q { k = {x = 1} }\nr { k = 5, m = 1, n = 2, w = 3 }\no { a { k = 5, k = {x = 1} } }\n"
    tree = _tree(doc)
    q, o, r = (tree.fields[k].stack[0] for k in ("q", "o", "r"))
    assert isinstance(q, Obj) and isinstance(o, Obj) and isinstance(r, Obj)
    lazy = set(merge.Overlay([q, o, r]).carrying())
    assert lazy == _eager_carrying(merge.Overlay([q, o, r])) == {"k", "a"}


def test_a_restriction_is_not_a_tuple() -> None:
    assert Rest.of(("a",), 0) != ("a",)


# --------------------------------------------------------------- b627690: items 8-10 keep outcomes

_ALIGNMENT_CASES = [
    # item 9: an object whose field holds a look-back is folded again
    (
        "rv159",
        "c = ${b.x}\nb.x.z = ${?b}\nb.x.z = {}\nb = ${b.x.z}\n",
        {"b": {"x": {"z": {"x": {}}}}, "c": {"z": {"x": {}}}},
    ),
    (
        "rv160",
        "z = ${?b.x.y}\na = {x = {y = ${?b.x.y}}}\nb.x.y = {x = ${a}}\nb = ${a}\na = ${a}\n",
        {"a": {"x": {}}, "b": {"x": {"y": {"x": {"x": {}}}}}, "z": {"x": {"x": {}}}},
    ),
    # item 8: no parse-time answer survives a later in-place write
    (
        "rv162",
        "r = ${q.n.p}\nq = ${a}\na = 5\na { n { p = 1 } }\na.n.z = ${c}\nc = 7\n",
        {"a": {"n": {"p": 1, "z": 7}}, "c": 7, "q": {"n": {"p": 1, "z": 7}}, "r": 1},
    ),
    # §11 J10: a document list met twice under a restriction is folded once
    (
        "rv163",
        "d = ${a.x}\nc.y.x = [${?a.x}]\na = ${c.y}\nc = ${?c}\na.x = {y = 1}\n",
        {"a": {"x": {"y": 1}}, "c": {"y": {"x": [{"y": 1}]}}, "d": {"y": 1}},
    ),
    (
        "rv164",
        "d = ${a}\nc.y.x = [${?a.x}]\na = ${c.y}\nc = ${?c}\na.x = {y = 1}\n",
        {"a": {"x": {"y": 1}}, "c": {"y": {"x": []}}, "d": {"x": {"y": 1}}},
    ),
]


@pytest.mark.parametrize(
    ("text", "want"), [c[1:] for c in _ALIGNMENT_CASES], ids=[c[0] for c in _ALIGNMENT_CASES]
)
def test_items_8_to_10_keep_outcomes(text: str, want: Any) -> None:
    assert _value(text) == want


def test_item_10_walks_a_multi_entry_result_again() -> None:
    # rv161: recording a multi-entry restricted result turned this error into
    # a value. (The reference model and py report the cycle through ${b.x};
    # Lightbend an unresolved ${b.x.y}. The fixture pins only that it errors.)
    with pytest.raises(ResolveError):
        _value(
            "b.x = ${?a.x}\nb.x.y = ${b.x}\nc.x = ${b.x.y}\nc = ${?b.x.y}\n"
            "b.x.y += ${?c.x.y}\na.x = [[]]\n"
        )


def test_j10_keeps_lightbends_error_category() -> None:
    # rv165: the unresolved ${m}, as Lightbend; folding both copies of the
    # document list gave a cycle error.
    with pytest.raises(ResolveError, match="could not resolve") as e:
        _value("a = ${c.y}\nc.y {x : [${m}]}\nc : ${?c}\nc : ${?c}\nc.y = ${c.y}\n")
    assert "part of a cycle" not in str(e.value)


def _getter(cfg: hocon.Config, path: str) -> Any:
    """The scenario runners' probe: the string getter, then the error."""
    try:
        return cfg.get_string(path)
    except hocon.NotResolvedError:
        return "NotResolved"
    except hocon.ConfigError as e:
        return "missing" if "path not found" in str(e) else "TypeError"


def test_getter_contract_on_kept_values() -> None:
    # dr53 (J10's shape under allow_unresolved) and dr50's corrected getter:
    # an object, a list or a kept stack with an object on top is a TypeError;
    # any other kept value NotResolved; a path passes through an object, and
    # through a kept stack's top object only where the key ignores fallbacks.
    dr53 = _deferred("a = ${c.y}\nc.y {x : [${m}]}\nc : ${?c}\na.x = {y = 1}\n").resolve(
        allow_unresolved=True, use_system_environment=False
    )
    assert not dr53.is_resolved()
    got = [_getter(dr53, p) for p in ("a.x", "a.x.y", "c.y.x")]
    assert got == ["TypeError", "1", "NotResolved"]
    dr50 = _deferred("b = {y = ${a.y}} ${U}\nb.y = 1\na = ${U} ${?b.x}\n").resolve(
        allow_unresolved=True, use_system_environment=False
    )
    assert [_getter(dr50, p) for p in ("a", "b", "b.y", "b.x")] == [
        "NotResolved",
        "TypeError",  # a kept stack with an object on top
        "1",  # y = 1 ignores fallbacks: the peek passes through
        "NotResolved",  # x is not in the top object: the kept ${U} may hold it
    ]
    kept = _deferred("a = ${U}\na = {x = {m = 1}, n = [1]}\n").resolve(
        allow_unresolved=True, use_system_environment=False
    )
    assert [_getter(kept, p) for p in ("a.x", "a.x.m", "a.n", "a.n.k")] == [
        "NotResolved",  # an object does not ignore fallbacks
        "NotResolved",
        "TypeError",  # a resolved list ignores fallbacks: passed, then a list
        "TypeError",  # below a list
    ]
    # x is an object flagged over 5 (F6): it ignores fallbacks, so the peek
    # passes through it; a key it lacks is missing, not NotResolved. Paths
    # beside the kept value read as in any Config.
    flagged = _deferred(
        "a = ${U}\na = {x = 5, x = {m = 1}}\ns = 1\nb = {x = 1}\nb = ${U}\n"
    ).resolve(allow_unresolved=True, use_system_environment=False)
    assert [_getter(flagged, p) for p in ("a.x.m", "a.x.zz", "s", "s.k", "nope", "b.x")] == [
        "1",
        "missing",
        "1",
        "TypeError",  # below a scalar
        "missing",
        "NotResolved",  # the kept ${U} on top is not an object
    ]


def test_a_joined_list_keeping_an_unresolved_item_is_kept_per_copy() -> None:
    # §10.2 item 9: a list built while resolving is inert only when resolved.
    # [${m}] [1] joins at resolve time into a list that keeps ${m}, a kept
    # form, so both copies of ${t} stay (weight 12, as the reference model);
    # treated as inert, one copy was dropped (weight 9).
    tree = _tree("s = [${m}]\nt = ${s} [1]\na = ${t}\na = ${t}\n")
    opts = ResolveOptions(env={}, use_system_environment=False, allow_unresolved=True)
    root = SubstitutionResolver(tree, opts).resolve()
    assert isinstance(root, Obj)
    st = root.fields["a"].stack
    assert len(st) == 2 and all(isinstance(x, Lst) and len(x.items) == 2 for x in st)
    assert limits.Limits((tree,))._written_weight(root) == 12


def test_inertness_of_a_deep_object_needs_no_recursion() -> None:
    # Obj.inert walks nested objects with its own stack: a value nested past
    # the interpreter's limit is answered, not a RecursionError.
    v: Obj = Obj({"x": Slot("x", [Scalar("1", "number", False)], ("x",))})
    for _ in range(5000):
        v = Obj({"k": Slot("k", [v], ("k",))})
    assert v.inert() is True
    w: Obj = Obj({"x": Slot("x", [Subst(("u",), True)], ("x",))})
    for _ in range(5000):
        w = Obj({"k": Slot("k", [w], ("k",))})
    assert w.inert() is False


def test_inertness_reuses_answers_within_and_across_calls() -> None:
    # An unfrozen object met twice in one walk is answered once; a frozen
    # object's answer is kept and answers a later call.
    shared = Obj({"x": Slot("x", [Scalar("1", "number", False)], ("x",))}, frozen=False)
    parent = Obj({"a": Slot("a", [shared], ("a",)), "b": Slot("b", [shared], ("b",))})
    assert parent.inert() is True and shared._inert is None  # not kept: not frozen
    bad = Obj({"x": Slot("x", [Subst(("u",), True)], ("x",))})
    assert bad.inert() is False and bad._inert is False  # kept: frozen
    one = Scalar("1", "number", False)
    holder = Obj({"a": Slot("a", [bad], ("a",)), "b": Slot("b", [one], ("b",))})
    assert holder.inert() is False
