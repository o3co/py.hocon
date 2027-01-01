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
when ``b`` was. The cross-impl fixtures are deferred-resolution dr36–dr48.
"""

from __future__ import annotations

import time

import pytest

from hocon import ConfigError, NotResolvedError, ResolveError, parse_string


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
    assert "${?c.x}" in str(e.value)
    assert "may be held or hidden by a value kept unresolved" in str(e.value)
    # A ConfigError, like every NotResolvedError, not a ResolveError.
    assert isinstance(e.value, ConfigError)
    assert not isinstance(e.value, ResolveError)


def test_resolve_with_raises_it_too() -> None:
    # Only a look-back reads the receiver there.
    receiver = parse_string("a = ${U}\na = {y = 1}\na = ${?a.x}", resolve_substitutions=False)
    with pytest.raises(NotResolvedError) as e:
        receiver.resolve_with(parse_string("q = 1"), allow_unresolved=True)
    assert e.value.path == "a.x"  # the lookup, not resolve_with's source precondition


def test_the_error_names_the_lookup_and_the_blocked_value() -> None:
    text = "t = {c = ${a}}\nt = ${t} {d = ${t}, c = 0}\na = ${U}\na = {x = ${?unset}}"
    with pytest.raises(NotResolvedError) as e:
        _resolve(text + "\nz = ${?t.d.c.x}")
    assert e.value.path == "t.d.c.x"
    assert str(e.value) == (
        'cannot resolve ${?t.d.c.x} at line 5: "t.d.c.x" is not resolved, because it '
        '(the value at "t.c.x") may be held or hidden by a value kept unresolved '
        "(allow_unresolved)"
    )


KEPT_DEEP = "a = ${U}\na = {x = {m = {n = 1}}}\nc = ${a}"


@pytest.mark.parametrize(
    ("reader", "path", "why"),
    [
        # the last segment is blocked
        ("${?c.x}", "c.x", "it may be held or hidden"),
        # an intermediate segment is blocked: .path is still the requested path,
        # as in Lightbend ("c.x.y has not been resolved", dr48)
        ("${?c.x.m}", "c.x.m", 'its prefix "c.x" may be held or hidden'),
        ("${?c.x.m.n}", "c.x.m.n", 'its prefix "c.x" may be held or hidden'),
        ("${c.x.m.n}", "c.x.m.n", 'its prefix "c.x" may be held or hidden'),
    ],
)
def test_the_error_path_is_the_requested_path(reader: str, path: str, why: str) -> None:
    for text in _orders(KEPT_DEEP, "b = " + reader):
        with pytest.raises(NotResolvedError) as e:
            _resolve(text, {"c.x.m": "E"})
        assert e.value.path == path
        line = 1 if text.startswith("b = ") else 4
        assert str(e.value) == (
            f'cannot resolve {reader} at line {line}: "{path}" is not resolved, because '
            f"{why} by a value kept unresolved (allow_unresolved)"
        )


def test_the_error_carries_the_origin_description() -> None:
    cfg = parse_string(
        KEPT_DEEP + "\nb = ${?c.x.m}", resolve_substitutions=False, origin_description="app.conf"
    )
    with pytest.raises(NotResolvedError) as e:
        cfg.resolve(allow_unresolved=True)
    assert str(e.value).startswith("app.conf: cannot resolve ${?c.x.m} at line 4: ")
    assert e.value.path == "c.x.m"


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
    # §11 J1 v5 (xx.hocon#167): the walk stops at the list, and x's collected
    # stack (${?unset}) holds a non-object and does not ignore fallbacks, so
    # Lightbend's peek gives up: c.x is not found and the environment is read,
    # as in Lightbend, in both orders (it was "found", and b absent).
    cfg = _resolve(text, {"c.x": "E"})
    assert cfg.get_string("b") == "E"  # type: ignore[attr-defined]


@pytest.mark.parametrize("below", ["a = ${V}x", "a = [1] ${V}"])
def test_a_kept_concatenation_below_the_object_is_not_resolved(below: str) -> None:
    # A concatenation kept unresolved is a kept value too; a literal list with
    # an unresolved item is a list (J1, the test above).
    for text in _orders(below + "\na = {y = 1}\nc = ${a}", "b = ${?c.x}"):
        with pytest.raises(NotResolvedError):
            _resolve(text)


@pytest.mark.parametrize(
    "stack",
    [
        "a = ${U}\na = {x = ${r}}\nr = 5\nc = ${a}",
        "a = ${U}\na = ${t}\nt = {x = ${r}}\nr = 5\nd = {c = ${a}}",
    ],
)
def test_the_environment_is_not_read_when_the_key_is_not_resolved(stack: str) -> None:
    reader = "b = ${?c.x}" if "d = " not in stack else "b = ${?d.c.x}"
    for text in _orders(stack, reader):
        with pytest.raises(NotResolvedError):
            _resolve(text, {"c.x": "E", "d.c.x": "E"})


@pytest.mark.parametrize("reader", ["b = ${?a.x}", "b = ${?a.k.x}"])
def test_the_second_descent_reuses_its_own_results(reader: str) -> None:
    # A shared value (each t_i written twice over t_(i-1)) read through a kept
    # stack: the second descent must memoize its own restricted results, or it
    # takes 2^n lookups (about a minute at n = 22). Linear, it takes
    # milliseconds.
    lines = ["t0 = {x = 1}"]
    for i in range(1, 23):
        lines += [f"t{i} = ${{t{i - 1}}}", f"t{i} = ${{t{i - 1}}}"]
    top = "a = ${t22}" if reader.endswith("a.x}") else "a = {k = ${t22}}"
    text = "\n".join([*lines, "a = ${U}", top, reader])
    start = time.process_time()
    if reader.endswith("a.x}"):
        assert _resolve(text).get_int("b") == 1  # type: ignore[attr-defined]
    else:
        with pytest.raises(NotResolvedError):
            _resolve(text)
    assert time.process_time() - start < 5


@pytest.mark.parametrize("via", ["c.x.y", "d.c.x.y"])
def test_a_memoized_list_does_not_answer_the_second_descent(via: str) -> None:
    # `[5]` ignores fallbacks, the raw `[${r}]` does not: with the reader last
    # the memoized ${s} must not cut x (dr47 / dr48).
    stack = "a = ${U}\na = {x = ${s}}\ns = [${r}]\nr = 5\nc = ${a}\nd = {c = ${a}}"
    for text in _orders(stack, "b = ${?" + via + "}"):
        with pytest.raises(NotResolvedError):
            _resolve(text)


CYCLIC = [
    "a = ${c.a}\na.c.c : {c : ${?b.c.b} {c.a.c = {b : ${?b.b}} ${?b.a}}}",
    "c.b += 1\nc = ${?a}",
]


@pytest.mark.parametrize("text", ["\n".join(CYCLIC), "\n".join(reversed(CYCLIC))])
def test_the_second_descent_does_not_rerun_a_value_with_no_keys(text: str) -> None:
    # The second descent reruns memoized objects and kept stacks, but a value
    # with no keys (here ${c.a}, kept unresolved) still answers: rerunning it
    # would meet substitutions still being resolved and turn the lookup into a
    # cycle error in one order only. NotResolved in both orders, as Lightbend.
    with pytest.raises(NotResolvedError):
        _resolve(text, {"a.b": "EAB", "b": "EB"})


def test_strict_resolve_is_unchanged() -> None:
    # Without allow_unresolved there is no kept stack: ${U} is an error.
    from hocon import ResolveError

    with pytest.raises(ResolveError):
        parse_string(KEPT + "\nb = ${?c.x}")
