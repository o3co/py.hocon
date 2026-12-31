"""Objects merged over each other must not cost time and memory that double with
every level of nesting. Before, each merge kept a full copy of the lower
object, copies inside it included: 20 lines 20 levels deep took minutes and
gigabytes, so the larger documents here never finished."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import hocon
from hocon._internal.resolver import substitution_resolver as sr

DEEP = 40


def _above(depth: int) -> str:
    return "k." * depth


def _siblings(depth: int, lines: int, value: Callable[[int], str]) -> str:
    """``k.k.….k0 = <value>``, ``k.k.….k1 = <value>``, …: all in one object
    *depth* levels down."""
    return "".join(f"{_above(depth)}k{i} = {value(i)}\n" for i in range(lines))


def _at(v: Any, path: str) -> Any:
    for k in path.split("."):
        v = v[k]
    return v


def _load(src: str) -> Any:
    return hocon.parse(src, env={}).to_object()


def test_plain_objects_merge_at_any_depth() -> None:
    v = _load(_siblings(DEEP, DEEP, str))
    for i in range(DEEP):
        assert _at(v, f"{_above(DEEP)}k{i}") == i


def test_a_deep_key_written_again_keeps_the_last_value() -> None:
    key = f"{_above(60)}v"
    assert _at(_load(f"{key} = 1\n{key} = 2\n{key} = 3\n"), key) == 3


def test_plain_objects_merge_in_an_unresolved_config() -> None:
    def deferred(src: str) -> hocon.Config:
        return hocon.parse_string(src, env={}, resolve_substitutions=False)

    below = deferred(_siblings(DEEP, DEEP + 1, lambda _: "0"))
    v = deferred(_siblings(DEEP, DEEP, str)).with_fallback(below).resolve().to_object()
    assert _at(v, f"{_above(DEEP)}k3") == 3
    assert _at(v, f"{_above(DEEP)}k{DEEP}") == 0


def test_no_out_of_date_value_is_left_behind() -> None:
    assert _load("c.b = ${c.b} [1]\nc.b = 9\nc.b = 1\n") == {"c": {"b": 1}}
    # p.q.r is gone once p.q is a string; its old value was still read.
    assert _load("p.w = 5\np.q.r = 1\np.q = v\nout = ${?p.q.r}\n") == {
        "p": {"w": 5, "q": "v"}
    }


def test_objects_with_substitutions_load_at_an_ordinary_depth() -> None:
    v = _load("x = 7\n" + _siblings(10, 60, lambda _: "${x}"))
    for i in range(60):
        assert _at(v, f"{_above(10)}k{i}") == 7


def test_too_many_overridden_values_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    assert sr._SAVED_WORK_CAP == 5_000_000
    monkeypatch.setattr(sr, "_SAVED_WORK_CAP", 10_000)
    with pytest.raises(hocon.ResolveError, match="too many overridden values to resolve"):
        _load(_siblings(DEEP, DEEP, lambda i: f"${{?undefined{i}}}"))
    # Nothing is counted without a saved value.
    monkeypatch.setattr(sr, "_SAVED_WORK_CAP", 0)
    _load(_siblings(DEEP, DEEP, str))


def _include(tmp_path: Path, text: str) -> Any:
    (tmp_path / "inner.conf").write_text(text)
    (tmp_path / "outer.conf").write_text('w { include "inner.conf" }\n')
    return hocon.parse_file(str(tmp_path / "outer.conf"), env={}).to_object()


def test_an_include_under_a_key_rewrites_every_path_once(tmp_path: Path) -> None:
    v = _include(tmp_path, "x = 7\n" + _siblings(10, 30, lambda _: "${x}"))
    for i in range(30):
        assert _at(v, f"w.{_above(10)}k{i}") == 7
    # `${a}` twice in one value shares what it stands for; its paths used to be
    # prefixed twice (`w.w.b`), so the value was missing.
    src = "b = 1\na = [${?b}]\na = ${a}${a}\na = ${a} [2]\nc = ${a}\n"
    assert _include(tmp_path, src) == {"w": {"b": 1, "a": [1, 1, 2], "c": [1, 1, 2]}}


@pytest.mark.parametrize("value", ["10 s", "[{ a = 1 }]"])
def test_text_and_lists_of_objects_need_no_saved_value(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sr, "_SAVED_WORK_CAP", 0)
    assert _at(_load(_siblings(DEEP, DEEP, lambda _: value)), f"{_above(DEEP)}k{DEEP - 1}")


def test_lists_count_by_their_length(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sr, "_SAVED_WORK_CAP", 1_000)
    src = _siblings(4, 10, lambda i: "${?u}" if i else "[" + ",".join(["1"] * 400) + "]")
    with pytest.raises(hocon.ResolveError, match="too many overridden values"):
        _load(src)


@pytest.mark.parametrize(
    "lines",
    ["b.c = 1\nb.d = 2", "b { c = 1 }\nb { d = 2 }", "b { c = 0 }\nb.d = 2\nb.c = 1"],
)
def test_a_substitution_below_several_plain_lines_is_kept(lines: str) -> None:
    v = _load(f"x {{ k = 1 }}\nb = ${{x}}\n{lines}\n")
    assert v == {"x": {"k": 1}, "b": {"k": 1, "c": 1, "d": 2}}
