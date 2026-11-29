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
from hocon._internal.resolver import merge, structure_builder
from hocon._internal.resolver.convert import to_hocon
from hocon._internal.resolver.substituted import Substituted
from hocon._internal.resolver.substitution_resolver import SubstitutionResolver
from hocon._internal.resolver.types import ResolveOptions
from hocon._internal.resolver.values import Obj, Patch, Rest, Scalar, Slot, Subst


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
