"""py.hocon#89: on an unresolved Config, decode reads a scalar below a kept
stack as the getters do (through the stack's top object where the key
ignores fallbacks; xx.hocon fixture-conventions "Getter assertions")."""

from __future__ import annotations

from typing import Any

import pytest

import hocon
from hocon import NotResolvedError

# (document, path): the getters read a value there.
_READ = [
    ("b = [[]]\nb = ${missing}\nb = {x=1}\na = ${b}\nz = ${?a.z}\n", "b.x"),  # dr54
    ("b = ${z}\na.x = ${a}\nb = {x=1}\na = ${b}\n", "a.x"),  # dr56
    ("b = ${z}\na.x = ${a}\nb = {x=1}\na = ${b}\n", "b.x"),  # dr56
    ('foo : "x "${foo.a}\nfoo : {a:1}\n', "foo.a"),  # dr57
    ("b = ${missing}\nb = {x = 1}\n", "b.x"),
    ("a = 1\nb = ${missing}\n", "a"),
]

# (document, path): the getters raise NotResolvedError there.
_NOT_RESOLVED = [
    ("b = [[]]\nb = ${missing}\nb = {x=1}\n", "b.y"),  # through the top object, not ignored
    ("b = {x = 1}\nb = ${missing}\n", "b.x"),  # the kept entry is on top
    ("b = ${missing}\nb = {x = {y = 1}}\n", "b.x.y"),
    ("a = 1\nb = ${missing}\n", "b"),
]


def _kept(text: str) -> hocon.Config:
    cfg = hocon.parse(text, env={}, resolve_substitutions=False)
    resolved = cfg.resolve(allow_unresolved=True, use_system_environment=False)
    assert not resolved.is_resolved()
    return resolved


@pytest.mark.parametrize(("text", "path"), _READ)
@pytest.mark.parametrize(
    ("cls", "getter"),
    [(int, "get_int"), (float, "get_float"), (str, "get_string")],
    ids=["int", "float", "str"],
)
def test_decode_reads_what_the_getter_reads(text: str, path: str, cls: type, getter: str) -> None:
    cfg = _kept(text)
    want: Any = getattr(cfg, getter)(path)
    got = cfg.decode(cls, path)
    assert got == want and type(got) is type(want)


@pytest.mark.parametrize(("text", "path"), _NOT_RESOLVED)
def test_decode_is_not_resolved_where_the_getter_is(text: str, path: str) -> None:
    cfg = _kept(text)
    with pytest.raises(NotResolvedError):
        cfg.get_int(path)
    with pytest.raises(NotResolvedError):
        cfg.decode(int, path)


def test_decode_of_an_object_below_a_kept_stack_is_still_not_resolved() -> None:
    # Only a scalar the getters read is decoded through the probe: an object
    # that holds a kept value is still unresolved for decode.
    cfg = _kept("b = ${missing}\nb = {x = 1}\nc { d = ${b} }\n")
    with pytest.raises(NotResolvedError):
        cfg.decode(dict[str, Any], "c")
