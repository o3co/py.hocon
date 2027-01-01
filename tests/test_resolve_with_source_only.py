"""``resolve_with`` looks substitutions up in the source only
(o3co/xx.hocon#202; resolution-model §8.4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hocon import Config, ResolveError, parse, parse_file

ERROR = "error"


def deferred(text: str) -> Config:
    return parse(text, resolve_substitutions=False)


def source(text: str) -> Config:
    return parse(text, env={})


def resolved(receiver: Config, src: str) -> Any:
    try:
        return receiver.resolve_with(source(src), use_system_environment=False).to_object()
    except ResolveError:
        return ERROR


# Receiver, source, result. Every result is Lightbend 1.4.10's.
LIGHTBEND: list[tuple[str, str, Any]] = [
    ("x = ${a}\na = 1", "a = 2", {"a": 1, "x": 2}),
    ("x = ${a}\na = 1", "b = 2", ERROR),
    ("x = ${?a}\na = 1", "b = 2", {"a": 1}),
    ("x = ${a}", "a = 2\nb = 3", {"x": 2}),
    ("x = ${a}", "a = null", {"x": None}),
    ("x = ${a.b}", "a.b = 2", {"x": 2}),
    ("x = ${a.b}", "a = 2", ERROR),
    ("x = ${x}", "x = 2", {"x": 2}),
    ("x = ${?x}", "y = 2", {}),
    ("a.x = ${?m}", "a.x = 2", {"a": {}}),
    ("v = ${?m}", "v = 2", {}),
    ("a += 2", "a = [7]", {"a": [7, 2]}),
    ("a = ${a} [2]", "a = [7]", {"a": [7, 2]}),
    ("a += 2", "b = 1", {"a": [2]}),
    ("a = {x = 1, y = ${a.x}}", "a.x = 5", {"a": {"x": 1, "y": 5}}),
    ("a = {x = 1}\na = {y = ${a.x}}", "a.x = 5", {"a": {"x": 1, "y": 5}}),
    ("a = {x = 1}\na = {y = ${a.x}}", "b = 1", ERROR),
    ("a = [1]\na = [${a}]", "a = 5", {"a": [5]}),
    ("a = [1]\na = [${a}]", "b = 5", ERROR),
    ("a = null\na = {x = ${a}}", "a = 5", {"a": {"x": 5}}),
    ("x = ${o}", "o = {k = 1}", {"x": {"k": 1}}),
    ("x = ${o}{c = 1}", "o = {d = 2}", {"x": {"c": 1, "d": 2}}),
    ("x = ${o}[3]", "o = [1, 2]", {"x": [1, 2, 3]}),
    ("x = ${a}${b}", "a = 1\nb = 2", {"x": "12"}),
    ("x = ${a}[1]", "a = 2", ERROR),
    ("x = ${a} ${?m} s", "a = 1", {"x": "1  s"}),
    ("x = ${?m}${?n}", "a = 1", {}),
    ("x = [${?m}, ${a}, 3]", "a = 1", {"x": [1, 3]}),
    ("x = [{y = ${a}}]", "a = 1", {"x": [{"y": 1}]}),
    ("x = ${m}\ny = ${x}", "x = 3\nm = 4", {"x": 4, "y": 3}),
    ("x = ${m}\nx = 5", "a = 1", {"x": 5}),
    ("x = {y = ${m}}\nx = 5", "a = 1", {"x": 5}),
    # a scalar or a list hides what is assigned before it
    ("a = {k = [1]}\na = [5]\na.k += 2", "a.k = [7]", {"a": {"k": [7, 2]}}),
]

# Lightbend has no answer here (ConfigException.BugOrBroken): a field with
# several assignments left. Its own earlier ones are read by a look-back, and
# merged as in any document.
SEVERAL_ASSIGNMENTS: list[tuple[str, str, Any]] = [
    ("a = [1]\na += 2", "a = [7]", {"a": [1, 2]}),
    ("a = [1]\na = ${a} [2]", "b = 1", {"a": [1, 2]}),
    ("a = {x = 1}\na = ${a}{y = 2}", "b = 1", {"a": {"x": 1, "y": 2}}),
    ("a = {b = {c = 1}}\na = ${a.b}", "a.b = {d = 5}", {"a": {"b": {"c": 1}, "c": 1}}),
    ("a = ${?m}\na += 2", "a = [7]", {"a": [7, 2]}),
    ("a = {x = 1}\na = ${b}", "b = {y = 2}", {"a": {"x": 1, "y": 2}}),
    ("a = ${b}\na = {x = 1}", "b = {z = 3}\na = {y = 2}", {"a": {"x": 1, "z": 3}}),
    ("a = 1\na = ${?m}", "b = 1", {"a": 1}),
    ("a = ${m}\na = ${b}", "b = 5", {"a": 5}),
    ("a = ${m}\na = ${b}", "b = {k = 1}", ERROR),
    ("x = ${o}\nx.k += 2", "o = {k = [1]}\nx.k = [7]", {"x": {"k": [1, 2]}}),
    ("x = ${o}\nx.j.k = ${x.j.k} [2]", "o.j.k = [1]", {"x": {"j": {"k": [1, 2]}}}),
    ("x = {k = [1]}\nx = ${?m}\nx.k += 2", "b = 1", {"x": {"k": [1, 2]}}),
    # a scalar or a list hides what is assigned before it
    ("a = ${o}\na = ${s}\na.k += 2", "o.k = [1]\ns = 3\na.k = [7]", {"a": {"k": [7, 2]}}),
    ("a = ${o}\na = ${s} x\na.k += 2", "o.k = [1]\ns = y\na.k = [7]", {"a": {"k": [7, 2]}}),
    ("a = ${o}\na = ${l} [1]\na.k += 2", "o.k = [1]\nl = [3]\na.k = [7]", {"a": {"k": [7, 2]}}),
    # nothing inside a list is looked back to
    ("a = [{b = 1, b = ${?a.b}}]", "a.b = 2", {"a": [{"b": 2}]}),
    ("a = [{b = 1, b = ${a.b}}]", "a.b = 2", {"a": [{"b": 2}]}),
    ("a = [[{b = {c = 1}, b = {c = ${a.b.c}}}]]", "a.b.c = 2", {"a": [[{"b": {"c": 2}}]]}),
    ("a = [{b = 1, b = ${a.b}}]", "c = 2", ERROR),
]


@pytest.mark.parametrize(("receiver", "src", "want"), LIGHTBEND + SEVERAL_ASSIGNMENTS)
def test_a_substitution_reads_the_source_and_not_the_receiver(
    receiver: str, src: str, want: Any
) -> None:
    config = deferred(receiver)
    # Nothing is left to resolve where a later value dropped it.
    assert (config.to_object() if config.is_resolved() else resolved(config, src)) == want


# Receiver, source, fallback, result: resolved with the source as far as it
# goes, then with the fallback. Every result is Lightbend 1.4.10's.
PARTLY: list[tuple[str, str, str, Any]] = [
    ("x = ${a}\ny = ${m}", "a = 1", "m = 2", {"m": 2, "x": 1, "y": 2}),
    ("x = ${a}\ny = ${m}", "a = 1", "a = 9\nm = 2", {"a": 9, "m": 2, "x": 1, "y": 2}),
    ("x = ${?a}\ny = ${m}", "b = 1", "a = 9\nm = 2", {"a": 9, "m": 2, "y": 2}),
    ("x = ${a}${m}", "a = 1", "m = 2", {"m": 2, "x": "12"}),
    ("x = [${?a}, ${m}]", "b = 1", "a = 9\nm = 2", {"a": 9, "m": 2, "x": [2]}),
    ("x = ${m}\ny = ${x}", "x = 3", "m = 9", {"m": 9, "x": 9, "y": 3}),
    ("x = ${m}\nm = 1", "a = 1", "b = 2", {"b": 2, "m": 1, "x": 1}),
    (
        "x = ${o}\ny = ${m}",
        "o = {k = 1}",
        "x = {j = 2}\nm = 3",
        {"m": 3, "x": {"j": 2, "k": 1}, "y": 3},
    ),
    (
        "x = ${o}\ny = ${m}",
        "o = null\no = {k = 1}",
        "x = {j = 2}\nm = 3",
        {"m": 3, "x": {"j": 2, "k": 1}, "y": 3},
    ),
    (
        "a = null\na = {k = ${v}}\ny = ${m}",
        "v = 1",
        "a = {j = 2}\nm = 3",
        {"a": {"k": 1}, "m": 3, "y": 3},
    ),
    ("a.x = ${v}\ny = ${m}", "a.z = 1\nv = 2", "m = 3", {"a": {"x": 2}, "m": 3, "y": 3}),
    (
        "x = ${o} ${p} {j = 2}\ny = ${m}",
        "o = {k = 1, l = {a = 1}}\np = {k = 3, l = {b = 2}}",
        "m = 1",
        {"m": 1, "x": {"j": 2, "k": 3, "l": {"a": 1, "b": 2}}, "y": 1},
    ),
    (
        "a = {k = [1]}\na = [5]\na.k += 2\nz = ${m}",
        "a.k = [7]",
        "m = 1",
        {"a": {"k": [7, 2]}, "m": 1, "z": 1},
    ),
    (
        "a = ${o}\na = [${u}]\na.k += 2\nz = ${m}",
        "o.k = [1]\na.k = [7]",
        "m = 1\nu = 1",
        {"a": {"k": [7, 2]}, "m": 1, "u": 1, "z": 1},
    ),
]


@pytest.mark.parametrize(("receiver", "src", "fallback", "want"), PARTLY)
def test_what_a_partial_resolve_with_left_is_a_document_of_its_own(
    receiver: str, src: str, fallback: str, want: Any
) -> None:
    left = deferred(receiver).resolve_with(
        source(src), allow_unresolved=True, use_system_environment=False
    )
    assert not left.is_resolved()
    done = left.with_fallback(source(fallback)).resolve(use_system_environment=False)
    assert done.to_object() == want


def test_a_partial_result_does_not_remember_the_source() -> None:
    left = deferred("x = ${m}\ny = ${?a}").resolve_with(
        source("a = {k = 1}\nb = 2"), allow_unresolved=True, use_system_environment=False
    )
    with pytest.raises(ResolveError):
        left.with_fallback(deferred("m = ${b}")).resolve(use_system_environment=False)
    done = left.with_fallback(source("m = 3")).resolve(use_system_environment=False)
    assert done.to_object() == {"x": 3, "y": {"k": 1}, "m": 3}


# Lightbend has no answer here (ConfigException.BugOrBroken).
@pytest.mark.parametrize(
    ("receiver", "src", "fallback", "want"),
    [
        # never joined: a later value hides it
        ("x = ${a}[1]\nx = ${b}\ny = ${m}", "a = 2\nb = 5", "m = 3", {"x": 5, "y": 3, "m": 3}),
        # a scalar or a list hides what is assigned before it
        (
            "a = ${o}\na = ${s}\na.k += 2\nz = ${m}",
            "o.k = [1]\ns = 3\na.k = [7]",
            "m = 1",
            {"a": {"k": [7, 2]}, "m": 1, "z": 1},
        ),
        # joined once the object can be read as a list
        ("x = ${l}{0 = 1, 0 = ${m}}", "l = [7]", "m = 2", {"x": [7, 2], "m": 2}),
    ],
)
def test_what_a_partial_resolve_with_left_without_an_answer_of_lightbends(
    receiver: str, src: str, fallback: str, want: Any
) -> None:
    left = deferred(receiver).resolve_with(
        source(src), allow_unresolved=True, use_system_environment=False
    )
    done = left.with_fallback(source(fallback)).resolve(use_system_environment=False)
    assert done.to_object() == want


def test_a_value_used_twice_is_not_changed_by_what_is_written_on_it() -> None:
    left = deferred("x = ${o}{j = 1}\nx.k = 5\nx.l.a = 6\ny = ${o}\nz = ${m}").resolve_with(
        source("o = {k = 1, l = {a = 1}}"), allow_unresolved=True, use_system_environment=False
    )
    done = left.with_fallback(source("m = 2")).resolve(use_system_environment=False)
    assert done.to_object() == {
        "x": {"k": 5, "l": {"a": 6}, "j": 1},
        "y": {"k": 1, "l": {"a": 1}},
        "z": 2,
        "m": 2,
    }


@pytest.mark.parametrize(
    ("src", "want"),
    [
        ("p.v = 2\nv = 3", {"p": {"x": 2, "v": 1}}),
        ("v = 3", {"p": {"x": 3, "v": 1}}),
        ("q = 3", ERROR),
    ],
)
def test_an_included_substitution_reads_its_full_path_then_its_own(
    tmp_path: Path, src: str, want: Any
) -> None:
    (tmp_path / "i.conf").write_text("x = ${v}\nv = 1")
    (tmp_path / "main.conf").write_text('p { include "i.conf" }')
    receiver = parse_file(str(tmp_path / "main.conf"), resolve_substitutions=False)
    assert resolved(receiver, src) == want


def test_the_environment_is_read_after_the_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RW_ONLY", "env")
    monkeypatch.setenv("RW_LIST_0", "e0")
    receiver = deferred("x = ${RW_ONLY}\ny = ${?RW_LIST[]}\nz = ${m}\nRW_ONLY = own")
    want = {"x": "env", "y": ["e0"], "z": 1, "RW_ONLY": "own"}
    assert receiver.resolve_with(source("m = 1")).to_object() == want
    got = receiver.resolve_with(source("m = 1\nRW_ONLY = src")).to_object()
    assert got == {**want, "x": "src"}
    # Put in place also when something else is left unresolved.
    left = receiver.resolve_with(source("a = 1"), allow_unresolved=True)
    done = left.with_fallback(source("m = 1")).resolve(use_system_environment=False)
    assert done.to_object() == {**want, "m": 1}
