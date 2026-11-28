"""A lookup through a kept merge stack under ``allow_unresolved``
(xx.hocon resolution-model §3.4, §5.3, §8.2 and §11 J7; xx.hocon#146).

``a = ${U}`` / ``a = { … }`` with ``U`` undefined keeps a merge stack: the
object on top of the unresolved ``${U}``. A lookup through it walks the
entries from the top and judges the key on its *raw* stack: it is found once
that stack ignores fallbacks, and reaching the kept ``${U}`` first raises
NotResolvedError from ``resolve()`` itself, also for ``${?…}``. A memoized
kept stack never answers the lookup, so the outcome does not depend on what
was resolved first (line order). Before #146, ``b = ${?c.x}`` read an
environment variable ``c.x`` when ``c`` was resolved first and was absent
when ``b`` was. The cross-impl fixtures are deferred-resolution dr36–dr42.
"""

from __future__ import annotations

import pytest

from hocon import NotResolvedError, parse_string


def _resolve(text: str, env: dict[str, str] | None = None) -> object:
    return parse_string(text, env=env or {}, resolve_substitutions=False).resolve(
        allow_unresolved=True
    )


def _orders(stack: str, reader: str) -> list[str]:
    """The reader written first, and written last (after the stack's copy)."""
    return [f"{reader}\n{stack}", f"{stack}\n{reader}"]


KEPT = "a = ${U}\na = {x = ${?unset}}\nc = ${a}"


@pytest.mark.parametrize("text", _orders(KEPT, "b = ${?c.x}"))
@pytest.mark.parametrize("env", [{}, {"c.x": "E"}])
def test_issue_146_repro_is_not_resolved_in_both_orders(text: str, env: dict[str, str]) -> None:
    with pytest.raises(NotResolvedError) as e:
        _resolve(text, env)
    assert e.value.path == "c.x"
    assert "may hold or hide it" in str(e.value)


@pytest.mark.parametrize(
    "stack",
    [
        "a = ${U}\na = {y = 1}\nc = ${a}",  # the key is missing from the object
        "a = ${U}\na = {x = {m = 1}}\nc = ${a}",  # an object does not ignore fallbacks
        "a = ${U}\na = {x = ${?unset}}\nc = ${a}\nd = ${c}",  # aliased twice
    ],
)
@pytest.mark.parametrize("reader", ["b = ${?c.x}", "b = ${c.x}"])
def test_key_not_cut_above_the_kept_value_is_not_resolved(stack: str, reader: str) -> None:
    for text in _orders(stack, reader):
        with pytest.raises(NotResolvedError):
            _resolve(text, {"c.x": "E"})


@pytest.mark.parametrize("text", _orders("a = ${U}\na = {x = {m = 1}}\nc = ${a}", "b = ${?c.x.m}"))
def test_a_deeper_path_through_the_kept_stack_is_not_resolved(text: str) -> None:
    with pytest.raises(NotResolvedError):
        _resolve(text)


@pytest.mark.parametrize("via", ["a", "c"])
def test_raw_stack_decides_even_when_the_key_resolves(via: str) -> None:
    # x = ${r} resolves to 5, which ignores fallbacks, but its raw stack (a
    # substitution) does not. Lightbend 1.4.10 gives 5 or NotResolved depending
    # on key names (dr41 / dr42); J7 is NotResolved in every order.
    stack = "a = ${U}\na = {x = ${r}}\nr = 5\nc = ${a}"
    for text in _orders(stack, "b = ${?" + via + ".x}"):
        with pytest.raises(NotResolvedError):
            _resolve(text)


@pytest.mark.parametrize("text", _orders("a = ${U}\na = {x = 1}\nc = ${a}", "b = ${?c.x}"))
def test_a_key_that_ignores_fallbacks_is_found(text: str) -> None:
    cfg = _resolve(text, {"c.x": "E"})
    assert cfg.get_int("b") == 1  # type: ignore[attr-defined]


@pytest.mark.parametrize("text", _orders("a = {x = 1}\na = ${U}\nc = ${a}", "b = ${?c.x}"))
def test_a_kept_stack_with_an_unresolved_top_is_not_an_object(text: str) -> None:
    # Not an object, so c.x is not found and the environment is read (§7.2).
    cfg = _resolve(text, {"c.x": "E"})
    assert cfg.get_string("b") == "E"  # type: ignore[attr-defined]


@pytest.mark.parametrize("t", ["{x = ${r}}", "{x = ${?unset}}", "{y = 1}"])
def test_no_memoized_result_answers_the_walk_of_a_kept_stack(t: str) -> None:
    # The object entry comes from a substitution. With the reader last, ${t}
    # is memoized first (as {x: 5} for x = ${r}); it must not answer the walk,
    # so the key is judged on its raw stack in both orders (dr43).
    stack = "a = ${U}\na = ${t}\nt = " + t + "\nr = 5\nc = ${a}"
    for text in _orders(stack, "b = ${?c.x}"):
        with pytest.raises(NotResolvedError):
            _resolve(text)


@pytest.mark.parametrize(
    "text", _orders("a = ${U}\na = ${t}\nt = {x = 1}\nc = ${a}", "b = ${?c.x}")
)
def test_a_cut_key_is_found_through_a_substitution_entry(text: str) -> None:
    assert _resolve(text).get_int("b") == 1  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "a", ["a = ${U}\na = ${t}\nt = {x = ${r}}", "a = ${U}\na = {x = ${r}}"]
)
def test_a_nested_copy_is_judged_on_the_raw_stack(a: str) -> None:
    # d.c is a copy of the kept stack inside an object: the descent through d
    # must not take c's memoized {x: 5} either.
    for text in _orders(a + "\nr = 5\nd = {c = ${a}}", "b = ${?d.c.x}"):
        with pytest.raises(NotResolvedError):
            _resolve(text)


@pytest.mark.parametrize("text", ["a = ${U}\na.l += 1", "a = ${U}\na = {x = ${?a.x}}"])
def test_a_look_back_through_a_kept_stack_is_not_resolved(text: str) -> None:
    # `a.l += 1` looks back with ${?a.l}, through the kept stack below it.
    with pytest.raises(NotResolvedError):
        _resolve(text)


@pytest.mark.parametrize(
    "text", _orders("a = ${U}\na = {x = ${r}}\nr = 5\nc = ${a}", "b = ${?c.x.m}")
)
def test_an_earlier_segment_is_resolved_toward_the_rest(text: str) -> None:
    # x is resolved toward m (§3.4): 5 ignores fallbacks and is not an object,
    # so c.x.m is not found and the environment is read, in both orders.
    assert _resolve(text, {"c.x.m": "E"}).get_string("b") == "E"  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "text", _orders("a = ${U}\na = [${V}]\na = {x = ${?unset}}\nc = ${a}", "b = ${?c.x}")
)
def test_a_list_before_the_kept_value_ends_the_walk(text: str) -> None:
    # J1: the walk stops at the list, x is found and resolves to nothing, so b
    # is absent in both orders (Lightbend reads the environment here).
    cfg = _resolve(text, {"c.x": "E"})
    assert not cfg.has("b")  # type: ignore[attr-defined]


def test_strict_resolve_is_unchanged() -> None:
    # Without allow_unresolved there is no kept stack: ${U} is an error.
    from hocon import ResolveError

    with pytest.raises(ResolveError):
        parse_string(KEPT + "\nb = ${?c.x}")
