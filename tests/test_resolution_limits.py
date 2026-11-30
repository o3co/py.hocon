"""§10.3 limits after a cycle break (xx.hocon resolution-model, E24).

The shapes are those of xx.hocon ``generate/reference-model/limit_probes.py``
that run quickly; each must have the same outcome as in the reference model.
The ``o3co-limit`` fixtures (rv140, rv142, rv147, rv149) are asserted here to fail
with ``ResolutionLimitError`` itself, as the runner contract asks; the
conformance harness only checks that they error.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import hocon
from hocon import ResolutionLimitError, ResolveError
from hocon._internal.resolver import limits


def _dense(k: int) -> str:  # k keys, each reading all k, written twice
    refs = "".join(f"${{?k{j}}}" for j in range(1, k + 1))
    return "".join(f"k{i} = {refs}\n" for i in range(1, k + 1)) * 2


def _ring(n: int, body: str) -> str:  # a_i = body(a_(i+1)), written twice
    return "".join(f"a{i} = " + body.replace("%", str((i + 1) % n)) + "\n" for i in range(n)) * 2


def _wide(w: int) -> str:  # a two-key cycle, each value reading the other key w times
    return ("a = " + "${?b}" * w + "\nb = " + "${?a}" * w + "\n") * 2


def _cyclic_chain(n: int) -> str:  # output weight n^2 / 2, inside one region
    links = "".join(f"c{i} = {{ v = ${{?c{i - 1}}} }}\n" for i in range(1, n + 1))
    return f"c0 = ${{?c{n}}}\n" + links


_SHAPES: list[tuple[str, Callable[[], str], str]] = [
    ("dense4", lambda: _dense(4), "loads"),
    ("dense5", lambda: _dense(5), "limit"),
    ("wide8", lambda: _wide(8), "loads"),
    ("ring_str16", lambda: _ring(16, "${?a%}${?a%}x"), "limit"),
    ("ring_arr16", lambda: _ring(16, "[${?a%}, ${?a%}]"), "loads"),
    ("ring_obj16", lambda: _ring(16, "{ x = ${?a%}, y = ${?a%} }"), "limit"),
    # The probe table has n = 500 and 2,000, which load once the interpreter's
    # recursion limit is raised (as the probe runners do): at the default
    # limit py stops this shape near n = 200 with its nesting ParseError, a
    # bound older than §10.3. The test stays below it.
    ("cyclic_chain_n150", lambda: _cyclic_chain(150), "loads"),
]


@pytest.mark.parametrize(("name", "build", "want"), _SHAPES, ids=[s[0] for s in _SHAPES])
def test_limit_probe_outcome(name: str, build: Callable[[], str], want: str) -> None:
    try:
        hocon.parse(build(), env={}).to_object()
        got = "loads"
    except ResolutionLimitError as e:
        assert "resolution limit exceeded after a cycle break: " in str(e)
        got = "limit"
    assert got == want


def test_self_reentry_and_env_overrides_do_not_arm() -> None:
    # `x = ${?x}` meets only itself and `${?PORT}` is an ordinary look-back:
    # neither opens a region, so a large acyclic doubling read after them is
    # uncharged and loads, though it builds far more than B for this document.
    s = 'x = ${?x}\nport = 8080\nport = ${?PORT}\ns = "' + "x" * 100 + '"\n'
    s += "s = ${s}${s}\n" * 14  # about 410,000 units, above B for this document
    assert hocon.parse(s, env={}).get_int("port") == 8080


def test_limit_error_is_a_resolve_error_no_optional_catches() -> None:
    assert issubclass(ResolutionLimitError, ResolveError)
    # The runaway sits under an optional reference: it still aborts.
    with pytest.raises(ResolutionLimitError):
        hocon.parse("r = ${?k1}\n" + _dense(5), env={})


_FIXTURES = Path(__file__).parent / "conformance" / "testdata" / "hocon" / "resolution-model"


@pytest.mark.parametrize(
    "name",
    [
        "rv140-limit-dense5",
        "rv142-limit-budget-40-values",
        "rv147-limit-budget-61-values-edge-cases",
        "rv149-limit-budget-escaped-surrogates-fails",
    ],
)
def test_o3co_limit_fixture_fails_with_the_limit(name: str) -> None:
    conf = _FIXTURES / f"{name}.conf"
    assert conf.is_file(), f"{conf.name} is not in the fetched corpus: run `make testdata`"
    with pytest.raises(ResolutionLimitError):
        hocon.parse_file(str(conf), env={})


# --- arming and region, in py's own suite (rv143–rv145 inline) ---
# Each reads a 405,531-unit string chain from a document of about 35 values
# (B about 350,000): any extra arming, or a region that lasts too long, fails.

_CHAIN = 's = "' + "x" * 99 + '"\n' + "s = ${s}${s}\n" * 14 + "s = {}\n"


def test_self_reentry_inside_the_frame_does_not_arm() -> None:
    # rv143: ${?z} meets only itself; the chain is read inside ${z}'s frame.
    got = hocon.parse("y = ${z}\nz = [${?z}, ${s}]\n" + _CHAIN, env={}).to_object()
    assert got == {"s": {}, "y": [{}], "z": [{}]}


def test_a_break_further_out_arms() -> None:
    # §10.3: c's required ${d} closes the cycle and passes the re-entry out
    # to d's ${?c}, the re-entered frame, which catches it (E23 rule 1). That
    # is not a self re-entry, so it arms, and the chain read next inside y's
    # frame is charged.
    with pytest.raises(ResolutionLimitError, match="weight units"):
        hocon.parse("y = ${d}\nd = [${?c}, ${s}]\nc = ${d}\n" + _CHAIN, env={}).to_object()


def test_own_path_exception_does_not_arm() -> None:
    # rv144: ${?z} in z's bottom entry reaches EMPTY on its own path (§4.4).
    got = hocon.parse("y = ${z}\nz = ${?z} [${s}]\nz = {}\n" + _CHAIN, env={}).to_object()
    assert got == {"s": {}, "y": {}, "z": {}}


def test_region_ends_with_the_outermost_frame() -> None:
    # rv145: the r/t break's region ends with ${?t}; u reads the chain after.
    got = hocon.parse("r = ${?t}\nt = [${?r}]\nu = [${s}]\n" + _CHAIN, env={}).to_object()
    assert got == {"r": [], "s": {}, "t": [], "u": [{}]}


def test_region_charges_the_chain_when_armed() -> None:
    # The control: the same chain read inside the r/t region (rv142's shape)
    # is charged and fails.
    with pytest.raises(ResolutionLimitError, match="weight units"):
        hocon.parse("r = ${?t}\nt = [${?r}, ${s}]\n" + _CHAIN, env={})


def test_escaped_surrogates_are_weighed_without_error() -> None:
    # A JSON-escaped emoji is kept as a surrogate pair, and a lone ``\ud800``
    # as its own code unit; weighing either inside a region (t is read while
    # the r/t break is armed) must not raise UnicodeEncodeError.
    src = 'r = ${?t}\nt = [${?r}, ${s}, ${l}]\ns = "\\ud83d\\ude00"\nl = "\\ud800"\n'
    assert hocon.parse(src, env={}).to_object()["t"] == ["\ud83d\ude00", "\ud800"]


def test_utf8_length_of_surrogates() -> None:
    # §10.3: text is weighed after escape decoding; a valid pair is the
    # 4-byte character it encodes, any other surrogate counts 3 (U+FFFD).
    from hocon._internal.resolver.limits import _utf8_length

    assert _utf8_length("\ud83d\ude00") == 4
    assert _utf8_length("\ud800") == 3
    assert _utf8_length("\ude00") == 3
    assert _utf8_length("\ude00\ud83d") == 6
    assert _utf8_length("a\ud800b") == 5


def test_message_carries_the_origin_like_the_cycle_error() -> None:
    # §10.3 asks that the message contain the text; py puts the origin
    # description first, as for its other substitution errors.
    with pytest.raises(ResolutionLimitError) as e:
        hocon.parse(
            "r = ${?t}\nt = [${?r}, ${s}]\n" + _CHAIN, env={}, origin_description="app.conf"
        )
    want = "app.conf: resolution limit exceeded after a cycle break: "
    assert str(e.value).startswith(want)


# --- allow_unresolved: an unresolved value weighs what it keeps ---


# limit_probes' allowUnresolved rows (xx.hocon#143): V, lookups and weight as
# the reference model counts them. An unresolved field keeps every entry of
# its stack, and a list holding an unresolved item does not end the walk. The
# ring_str rows moved in round 3 (xx.hocon#150): a kept concatenation used as
# a piece is flattened into the enclosing one (§8.2); no outcome changed.
_UNRESOLVED_ROWS = [
    ("ring_str_unresolved8", 8, "${?a%}${?a%}x${missing}", 65, 30, 201_300, "loads"),
    ("ring_str_unresolved10", 10, "${?a%}${?a%}x${missing}", 81, 35, 1_055_183, "limit"),
    ("ring_str_unresolved12", 12, "${?a%}${?a%}x${missing}", 97, 35, 1_049_687, "limit"),
    ("ring_str_unresolved16", 16, "${?a%}${?a%}x${missing}", 129, 36, 1_572_865, "limit"),
    ("ring_arr_unresolved8", 8, "[${?a%}, ${?a%}, ${missing}]", 65, 35, 63_679, "loads"),
    ("ring_arr_unresolved12", 12, "[${?a%}, ${?a%}, ${missing}]", 97, 45, 1_019_403, "limit"),
]


@pytest.mark.parametrize(
    ("n", "body", "values", "lookups", "weight", "want"),
    [r[1:] for r in _UNRESOLVED_ROWS],
    ids=[r[0] for r in _UNRESOLVED_ROWS],
)
def test_unresolved_probe_rows(
    n: int,
    body: str,
    values: int,
    lookups: int,
    weight: int,
    want: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _record_limits(monkeypatch)
    cfg = hocon.parse(_ring(n, body), env={}, resolve_substitutions=False)
    try:
        cfg.resolve(allow_unresolved=True, use_system_environment=False)
        got = "loads"
    except ResolutionLimitError:
        got = "limit"
    lim = seen[-1]
    assert (limits.document_values(lim._documents[0]), lim._lookups, lim._weight, got) == (
        values,
        lookups,
        weight,
        want,
    )


def _record_limits(monkeypatch: pytest.MonkeyPatch) -> list[limits.Limits]:
    seen: list[limits.Limits] = []
    init = limits.Limits.__init__

    def record(self: limits.Limits, *args: Any, **kwargs: Any) -> None:
        init(self, *args, **kwargs)
        seen.append(self)

    monkeypatch.setattr(limits.Limits, "__init__", record)
    return seen


@pytest.mark.parametrize(
    "doc",
    [
        "a = ${l} ${o}\na = ${U}\nl = [1]\no = {y = 1}\n",
        "a = {x = ${l} ${o}}\na = ${U}\nl = [1]\no = {y = 1}\n",
        "a = {x = ${l} ${o}}\na = ${U} {z = 1}\nl = [1]\no = {y = 1}\n",
    ],
)
def test_entries_under_an_unresolved_one_are_still_resolved(doc: str) -> None:
    # allow_unresolved: the walk goes on below an unresolved entry, as
    # Lightbend 1.4.10 resolves the rest of a delayed merge, so a type error
    # there raises (Lightbend: WrongType). py dropped those entries unread.
    cfg = hocon.parse(doc, env={}, resolve_substitutions=False)
    with pytest.raises(ResolveError, match="cannot concatenate"):
        cfg.resolve(allow_unresolved=True, use_system_environment=False)


def _partial(doc: str) -> hocon.Config:
    cfg = hocon.parse(doc, env={}, resolve_substitutions=False)
    return cfg.resolve(allow_unresolved=True, use_system_environment=False)


@pytest.mark.parametrize(
    "doc",
    [
        "a = ${U}\na = {x = 1}\nb = ${a.x}\n",
        "b = ${a.x}\na = ${U}\na = {x = 1}\n",
        "a = ${U}\na = {x = 1}\nb = ${?a.x}\n",
        "a = ${U}\na = {x = 1}\nc = ${a}\nb = ${c.x}\n",
        "b = ${c.x}\nc = ${a}\na = ${U}\na = {x = 1}\n",
        "a0 = ${U}\na0 = {x = 1}\na1 = ${a0}\na1 = {w = 2}\nb = ${a1.x}\n",
        "b = ${a1.x}\na0 = ${U}\na0 = {x = 1}\na1 = ${a0}\na1 = {w = 2}\n",
    ],
)
def test_lookup_into_an_object_under_an_unresolved_entry(doc: str) -> None:
    # The walk keeps the object under ${U}, so a lookup of a.x finds it (as
    # the reference model and Lightbend 1.4.10 do), in either order.
    assert _partial(doc).get("b") == 1


def test_lookup_into_an_object_over_an_unresolved_entry_stays_unresolved() -> None:
    # ${U} is on top: it may still replace the object, so b is not final.
    cfg = _partial("a = {x = 1}\nb = ${a.x}\na = ${U}\n")
    with pytest.raises(hocon.NotResolvedError):
        cfg.get("b")


def test_concatenation_with_a_kept_list_stack_stays_unresolved() -> None:
    # The field keeps [${U}] over [1]; a concatenation with it stays
    # unresolved instead of failing as a scalar next to a list.
    cfg = _partial("a = [1]\na = [${U}]\nb = ${a} [2]\n")
    assert not cfg.is_resolved()
    with pytest.raises(hocon.NotResolvedError):
        cfg.get("b")


def _alias_chain(n: int, lead: str = "a0 = ${U}\na0 = {z = 0}\n", wrap: bool = False) -> str:
    # a_i written twice over a_(i-1): each field keeps the whole stack of the
    # one before, twice.
    first = "a{i} = {{y = ${{a{j}}}}}\n" if wrap else "a{i} = ${{a{j}}}\n"
    return lead + "".join(
        (first + "a{i} = ${{a{j}}}\n").format(i=i, j=i - 1) for i in range(1, n + 1)
    )


_REGION = "r = ${?t}\nt = [${?r}, %s]\n"


@pytest.mark.parametrize(
    ("doc", "lookups", "weight"),
    [
        # §10.2 item 9 skips nothing once a kept value is met in a fold, so
        # the object both copies share is kept per copy, as Lightbend writes
        # the kept form (xx.hocon#150 b627690; an earlier draft gave 298).
        (_REGION % "${a6}" + _alias_chain(6), 14, 778),
        (_REGION % "${a6}" + _alias_chain(6, wrap=True), 14, 1018),
        (_REGION % "${a6}" + _alias_chain(6, "a0 = {z = 0}\na0 = ${U}\n"), 14, 778),
        # This row and the last two are the reference model's counts after
        # xx.hocon#167 (they were 7 / 28, 2 / 18 and 2 / 22).
        (_REGION % "${a4} ${a4}" + _alias_chain(4, 'a0 = "s"\na0 = ${U}\n'), 11, 108),
        (_REGION % "${a3}" + _alias_chain(3, "a0 = [1]\na0 = [${U}]\n"), 5, 27),
        # A kept stack walked again entry by entry: objects at its edge merge
        # (F5), and the entries in it are resolved again (§5.5).
        (
            "a = ${U}\na = {z = 0}\np.b = {x = ${a}}\np.b = {x = {w = 3}}\n" + _REGION % "${p.b}",
            1,
            11,
        ),
        (
            "s = {f = 5}\ns = {f = ${U}}\na = ${U}\na = ${s}\n"
            + "p.b.x = {w = 1}\np.b.x = ${a}\n"
            + _REGION % "${p.b}",
            2,
            14,
        ),
        (
            "a0 = ${U}\na0 = {k = 5}\na0 = {k = {y = 1}}\n"
            + "p.a1 = ${a0}\np.a1 = {w = 2}\nq = ${p}\n"
            + _REGION % "${q.a1}",
            2,
            9,
        ),
    ],
)
def test_kept_stacks_count_as_the_reference_model(
    doc: str, lookups: int, weight: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _record_limits(monkeypatch)
    _partial(doc)
    assert (seen[-1]._lookups, seen[-1]._weight) == (lookups, weight)


def test_a_kept_stack_walked_again_flags_a_resolved_object() -> None:
    # [{w = 3}, [${U}], {}] walked again: F6 flags {w = 3} over the list and
    # the walk stops, so c.x is final (as in the reference model).
    cfg = _partial("a = {}\na = [${U}]\np.b = {x = ${a}}\np.b = {x = {w = 3}}\nc = ${p.b}\n")
    assert cfg.get("c.x.w") == 3


def test_unresolved_ring_stops_on_weight() -> None:
    # limit_probes ring_str_unresolved20: a doubling ring that also carries an
    # undefined required reference. Under allow_unresolved each lap keeps
    # every piece of the last one; an unresolved value weighs 1 plus the
    # pieces it keeps, so it is charged as it doubles and stops (charged 1
    # per value, it ran for minutes).
    cfg = hocon.parse(_ring(20, "${?a%}${?a%}x${missing}"), env={}, resolve_substitutions=False)
    with pytest.raises(ResolutionLimitError, match="weight units"):
        cfg.resolve(allow_unresolved=True, use_system_environment=False)


_S99 = 's = "' + "x" * 99 + '"\n'


@pytest.mark.parametrize(
    ("doc", "weight"),
    [
        ("r = ${?t}\nt = [${?r}, ${a}]\na = ${U}\n", 4),
        ("r = ${?t}\nt = [${?r}, ${a}]\na = ${U} x\n", 8),
        ("r = ${?t}\nt = [${?r}, ${a}]\na = ${U} ${s}\n" + _S99, 29),
        ("r = ${?t}\nt = [${?r}, ${b}]\nb = [${a}, ${a}]\na = ${U} ${s} ${s}\n" + _S99, 126),
        # A field that keeps an unresolved stack, inside a looked-up object:
        # the object weighs each entry the field keeps.
        ("a = ${?b}\nb = {q = 0} ${?a} ${o}\no = {f = {p = 1}, f = ${U}}\n", 12),
        ("a = ${?b}\nb = [${?a}, ${o}]\no = [1]\no = [${U}]\n", 12),
    ],
)
def test_unresolved_weight_as_the_reference_model_counts(
    doc: str, weight: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An unresolved concatenation is kept, not joined: it is not charged at a
    # join, and a lookup that returns it charges 1 plus the written-out
    # weight of each piece it kept. The totals are the reference model's.
    seen = _record_limits(monkeypatch)
    cfg = hocon.parse(doc, env={}, resolve_substitutions=False)
    cfg.resolve(allow_unresolved=True, use_system_environment=False)
    assert seen[-1]._weight == weight


def test_unresolved_values_outside_a_region_still_load() -> None:
    cfg = hocon.parse("a = ${U} x\nb = [${a}, ${a}]\n", env={}, resolve_substitutions=False)
    assert not cfg.resolve(allow_unresolved=True, use_system_environment=False).is_resolved()


# --- resolve_with: V is the receiver's values plus the source's ---

_RECEIVER = "r = ${?t}\nt = [${?r}, ${s}]\n" + _CHAIN + "big = 5\n"


def test_resolve_with_counts_receiver_and_source() -> None:
    # The receiver alone has 36 values (B = 360,000); the chain read in the
    # r/t region builds 405,531 units. The source's 12 values raise B to
    # 480,000, though the merged lookup tree drops them (big = 5 hides the
    # list), so counting the merged tree would fail.
    recv = hocon.parse(_RECEIVER, env={}, resolve_substitutions=False)
    src = hocon.parse("big = [" + ", ".join(["1"] * 10) + "]\n")
    got = recv.resolve_with(src, use_system_environment=False).to_object()
    assert got["t"] == [{}]


def test_resolve_with_small_source_still_fails() -> None:
    # The control: a 2-value source leaves B at 380,000, below the chain.
    recv = hocon.parse(_RECEIVER, env={}, resolve_substitutions=False)
    with pytest.raises(ResolutionLimitError, match="weight units"):
        recv.resolve_with(hocon.parse("other = 1"), use_system_environment=False)


def test_resolve_with_allow_unresolved_still_limited() -> None:
    recv = hocon.parse(_RECEIVER + "u = ${U}\n", env={}, resolve_substitutions=False)
    with pytest.raises(ResolutionLimitError, match="weight units"):
        recv.resolve_with(
            hocon.parse("other = 1"), allow_unresolved=True, use_system_environment=False
        )


def test_with_fallback_counts_the_combined_root() -> None:
    # After with_fallback, V is the combined root: the fallback's list under
    # `big` is dropped by the merge (big = 5 is on top) and does not count;
    # under a key of its own it does.
    ten = "[" + ", ".join(["1"] * 10) + "]"
    recv = hocon.parse(_RECEIVER, env={}, resolve_substitutions=False)
    with pytest.raises(ResolutionLimitError, match="weight units"):
        recv.with_fallback(hocon.parse(f"big = {ten}")).resolve(use_system_environment=False)
    combined = recv.with_fallback(hocon.parse(f"more = {ten}"))
    assert combined.resolve(use_system_environment=False).to_object()["t"] == [{}]


@pytest.mark.parametrize(
    ("doc", "lookups", "weight"),
    [
        (
            _REGION % "${a}, ${c}"
            + "c = [${?U}${?U}${U}]\nc = ${?c}\na = ${?b}1\nb = ${?c}\nb = ${?U}\n",
            9,
            51,
        ),
        (
            "r = ${?t}\nt = [${?r}, x${b}, ${a}]\nb = ${?b}\n"
            + "a = ${?a}${?c}${c}x1\nb = ${U}\na = ${a}\n",
            8,
            24,
        ),
    ],
)
def test_a_kept_concatenation_is_memoized_like_any_result(
    doc: str, lookups: int, weight: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # §5.2: a concatenation kept unresolved (§8.2) is memoized, so a second
    # reader does not look its pieces up again. The counts are the reference
    # model's (round 3); without the memo py counted 11 and 9 lookups.
    seen = _record_limits(monkeypatch)
    _partial(doc)
    assert (seen[-1]._lookups, seen[-1]._weight) == (lookups, weight)


@pytest.mark.parametrize(
    ("doc", "weight"),
    [
        # limit_probes kept_duplicate_object: nothing is skipped once the kept
        # ${missing} is met, so a: {x: 1}, ${missing}, {x: 1}, ${missing}
        ("p = ${?q}\nq = ${?p}${a}\nb = ${missing}\nb = {x=1}\na = ${b}\na = ${b}\n", 24),
        # limit_probes j10_document_list_folded_once: the document list met
        # twice under a restriction is folded once (§11 J10; Lightbend 17)
        ("p = ${?q}\nq = ${?p}${a}\na = ${c.y}\nc.y {x : [${m}]}\nc : ${?c}\n", 11),
        # kept_guard_after_kept_value: once d's walk met the kept 1${b.y.k},
        # the entries it already folded are kept again (Lightbend: four, 26)
        ("p = ${?q}\nq = ${?p}${d}\nd = 1${b.y.k}\nd : ${?b} {}\nd = ${d}\n", 26),
        # kept_guard_overlay_field: the same in an overlay's field fold (37)
        (
            "p = ${?q}\nq = ${?p}${b}\nc {x {x = {} {}, y : 1}}\nb = ${?c}\n"
            "b : {y {}, k {}, x = ${c.k.x}}\nb : {}${?b}\n",
            37,
        ),
        # kept_reference_carries (xx.hocon#167, §8.2): b's kept stack carries
        # ignored fallbacks, so a = ${b} stays the reference (Lightbend: 5;
        # 20 if it were substituted)
        ("p = ${?q}\nq = ${?p}${a}\nb = [[]]\nb = ${missing}\nb = {x=1}\na = ${b}\n", 5),
        # kept_shadow_skip (xx.hocon#167, §3.2 W2): a.x = 2 is shadowed by the
        # kept stack's top object and skipped (Lightbend: 24; 28 if kept)
        ("p = ${?q}\nq = ${?p}${a}\nb = ${z}\nb = {x=1}\na.x = 2\na = ${b}\na = ${b}\n", 24),
    ],
    ids=[
        "kept_duplicate_object",
        "j10_document_list_folded_once",
        "kept_guard_after_kept_value",
        "kept_guard_overlay_field",
        "kept_reference_carries",
        "kept_shadow_skip",
    ],
)
def test_round3_kept_form_weights(
    doc: str, weight: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # xx.hocon#150 limit_probes rows: they load, with this weight charged
    # while armed (the kept form's written-out weight, §10.3).
    seen = _record_limits(monkeypatch)
    _partial(doc)
    assert seen[-1]._weight == weight

