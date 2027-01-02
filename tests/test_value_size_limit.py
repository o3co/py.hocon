"""The size of a value (xx.hocon resolution-model §10.4, E25): substitutions
add at most 5,000,000 weight units to the document's own size. The shapes and
outcomes are those of xx.hocon ``generate/reference-model/limit_probes.py``.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

import hocon
from hocon import ResolutionLimitError

_X16 = "x" * 16
_WIDE = "[" + ", ".join(["1"] * 2000) + "]"
_LONG_KEY = "{ " + "k" * 100_000 + " = 1 }"


def _doubling(first: str, body: str, n: int) -> str:
    """a0 = first and a_i = body, P standing for a_(i-1): no cycle."""
    return f"a0 = {first}\n" + "".join(
        f"a{i} = " + body.replace("P", f"${{a{i - 1}}}") + "\n" for i in range(1, n + 1)
    )


def _kept_stacks(n: int) -> str:
    return "s0 = [${missing}]\n" + "".join(f"s{i} = ${{s{i - 1}}}\n" * 2 for i in range(1, n + 1))


def _text(weight: int) -> str:
    return '"' + "x" * (16 * (weight - 1)) + '"'


def _past_size(extra: int) -> str:
    """Adds 5,000,000 + extra to the document's own size."""
    texts = f"t = {_text(50_001)}\ne = {_text(100 + extra)}\n"
    return texts + "b = " + "${t}" * 100 + "\nc = ${e}\n"


def _resolve(src: str, allow_unresolved: bool = False) -> None:
    cfg = hocon.parse(src, env={}, resolve_substitutions=False)
    cfg.resolve(allow_unresolved=allow_unresolved, use_system_environment=False)


_SHAPES: dict[str, tuple[Callable[[int], str], int, bool]] = {
    # build, the last n that loads, allow_unresolved
    "list": (lambda n: _doubling("[1]", "[P, P]", n), 19, False),
    "object": (lambda n: _doubling("{ v = 1 }", "{ x = P, y = P }", n), 19, False),
    "text": (lambda n: _doubling(_X16, "PP", n), 21, False),
    "joined_list": (lambda n: _doubling("[1]", "P P", n), 21, False),
    "wide_list": (lambda n: _doubling(_WIDE, "[P, P]", n), 10, False),
    "long_key": (lambda n: _doubling(_LONG_KEY, "[P, P]", n), 8, False),
    "kept_concatenation": (lambda n: _doubling("x${missing}", "PP", n), 20, True),
    "kept_stack": (_kept_stacks, 20, True),
}


@pytest.mark.parametrize("name", _SHAPES)
def test_doubling(name: str) -> None:
    build, last, allow_unresolved = _SHAPES[name]
    _resolve(build(last), allow_unresolved)
    for n in (last + 1, 60):
        with pytest.raises(ResolutionLimitError, match="^resolved value too large: "):
            _resolve(build(n), allow_unresolved)


def test_the_limit_is_five_million_over_the_document() -> None:
    _resolve(_past_size(0))
    with pytest.raises(ResolutionLimitError) as e:
        hocon.parse(_past_size(1), env={}, origin_description="app.conf")
    want = "app.conf: resolved value too large: more than 5050204 weight units"
    assert (str(e.value), e.value.path) == (want, "")


_TEXT20 = _doubling(_X16, "PP", 20)


@pytest.mark.parametrize(
    ("src", "allow_unresolved"),
    [
        (_TEXT20 + "".join(f"b{i} = ${{a20}}x\n" for i in range(40)), False),
        (_TEXT20 + "b = x\nb = ${a20}x${b}\n" + "b = ${b}x\n" * 40, False),
        (_TEXT20 + "b = " + "${a20}" * 40 + "${missing}\n", True),
        ("z = ${?a60.x.y}\n" + _doubling("${missing}", "P", 60) * 2, True),
    ],
    ids=["many_fields", "one_field_rebuilt", "kept_concatenation", "kept_stacks_under_a_reader"],
)
def test_what_is_built_is_summed(src: str, allow_unresolved: bool) -> None:
    # Each value is under the limit; all of them together are not.
    with pytest.raises(ResolutionLimitError, match="^resolved value too large: "):
        _resolve(src, allow_unresolved)


def test_a_value_appended_to_many_times_loads() -> None:
    # It builds 500 × 150² / 2 = 5,625,000 items on the way; V² / 8 makes room
    # for that. (The probe's 4,000 appends pass the default recursion limit.)
    _resolve("a = []\n" + ("a = ${a} [" + "1, " * 499 + "1]\n") * 150)


def test_no_optional_substitution_catches_it() -> None:
    with pytest.raises(ResolutionLimitError, match=r"weight units built \(at a\d+\)$") as e:
        _resolve("z = ${?a20}\n" + _doubling(_X16, "PP", 30))
    assert e.value.path.startswith("a")
    assert e.value.line > 0


@pytest.mark.parametrize(("weight", "loads"), [(108, True), (109, False)])
def test_resolve_with_counts_the_receiver_and_the_source(weight: int, loads: bool) -> None:
    # The receiver before its substitutions are replaced weighs 103, the
    # source 50,506 + 1 + weight.
    receiver = hocon.parse(
        "b = " + "${t}" * 100 + "\nc = ${u}\nd = ${u}\n", env={}, resolve_substitutions=False
    )
    source = hocon.parse(f"t = {_text(50_506)}\nu = {_text(weight)}\n", env={})
    if loads:
        receiver.resolve_with(source)
    else:
        with pytest.raises(ResolutionLimitError, match="^resolved value too large: "):
            receiver.resolve_with(source)
