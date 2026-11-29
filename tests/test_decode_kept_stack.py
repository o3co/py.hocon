"""py.hocon#89: on an unresolved Config, decode reads a scalar below a kept
stack as the getters do (through the stack's top object where the key
ignores fallbacks; xx.hocon fixture-conventions "Getter assertions")."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from typing import Annotated, Any

import pytest

import hocon
from hocon import ConfigError, NotResolvedError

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
    # b.y is missing from the top object, and the kept stack does not ignore
    # fallbacks below it
    ("b = [[]]\nb = ${missing}\nb = {x=1}\n", "b.y"),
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


class _Mode(Enum):
    ON = "on"


@dataclass
class _D:
    x: int


@pytest.mark.parametrize(
    ("raw", "cls", "getter", "want"),
    [
        ("1.0", int, "get_int", 1),  # a whole float spelling
        ("true", bool, "get_boolean", True),
        ("10s", timedelta, None, timedelta(seconds=10)),
        ("10s", Annotated[int, hocon.Duration()], "get_duration", 10_000),
        ("on", _Mode, None, _Mode.ON),
    ],
    ids=["whole-float", "bool", "timedelta", "duration", "enum"],
)
def test_decode_reads_other_scalar_types_below_a_kept_stack(
    raw: str, cls: Any, getter: str | None, want: Any
) -> None:
    cfg = _kept(f"b = ${{missing}}\nb = {{x = {raw}}}\n")
    assert cfg.decode(cls, "b.x") == want
    if getter is not None:
        assert getattr(cfg, getter)("b.x") == want


@pytest.mark.parametrize("cls", [list[int], dict[str, int], _D], ids=["list", "dict", "dataclass"])
def test_a_scalar_below_a_kept_stack_is_not_a_container(cls: Any) -> None:
    # The probe reaches a scalar; a container target is the type error a
    # resolved Config gives, not NotResolved.
    cfg = _kept("b = ${missing}\nb = {x = 1}\n")
    with pytest.raises(ConfigError) as e:
        cfg.decode(cls, "b.x")
    assert not isinstance(e.value, NotResolvedError)
