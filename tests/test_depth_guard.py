"""A value deeper than the interpreter's stack fails with the library's typed
error at every public entry point, never a bare ``RecursionError``.

Each entry point that converts or walks a tree is guarded as a whole (the
receiver's and the source's conversions, the resolve, and any post-processing
such as key-shape filtering and placeholder stripping): ``parse`` /
``parse_file`` raise ``ParseError``, ``Config.resolve`` / ``resolve_with``
``ResolveError``, and every other ``Config`` method and ``from_map``
``ConfigError``. No recursion limit is raised by the library.

The deep values are built level by level, never by a call that recurses: a
resolved Config from a ``HoconObject`` tree (5,000 levels, the public API), and
unresolved ones (a 3,000-level tree for resolve / resolve_with, a 5,000-level
kept list for the getters) assembled from the resolver's values, because
building them through the public API recurses per level and CPython 3.12+
limits that C recursion separately. Each case runs in a subprocess with a
timeout, so a regression fails instead of crashing the run.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

import hocon

_SETUP = textwrap.dedent(
    """
    import sys
    from typing import Any
    import hocon
    from hocon import HoconArray, HoconObject, HoconScalar, Config

    N = 5000

    def deep_object():
        v = HoconScalar("1", "number")
        for _ in range(N):
            v = HoconObject({"k": v})
        lst = HoconScalar("1", "number")
        for _ in range(N):
            lst = HoconArray([lst])
        return Config(HoconObject({"k": v.fields["k"], "l": lst}))

    def nested_dict(n=N):
        d = 1
        for _ in range(n):
            d = {"k": d}
        return d

    def nest(open_, close, n):
        return open_ * n + "1" + close * n

    def toml_table(n):
        return "a = " + nest("{b = ", "}", n)

    def toml_array(n):
        return "a = " + nest("[", "]", n)

    def json_doc(n):
        return '{"a": ' + nest("[", "]", n) + "}"

    def json_objects(n):
        return '{"a": ' + nest('{"a": ', "}", n) + "}"

    def toml_dotted(n):
        return ".".join(["a"] * n) + " = 1"

    def yaml_flow(n):
        return "a: " + nest("[", "]", n)

    from hocon.adapters import json5, jsonc, toml, yaml

    DEEP = deep_object()
    DEEP2 = deep_object()
    SHALLOW = hocon.parse("s = 1", env={})
    SHALLOW_UNRES = hocon.parse("z = ${?u}", env={}, resolve_substitutions=False)

    # The unresolved values are assembled level by level. Building them
    # through the public API would itself recurse per level, and CPython
    # 3.12+ limits that C recursion separately from the recursion limit, so no
    # raised limit or thread stack gets past it on every platform.
    from hocon._internal.resolver.convert import Placeholder
    from hocon._internal.resolver.types import ResolveOptions
    from hocon._internal.resolver.values import Obj, Slot, Subst

    def deep_unresolved(n=3000):
        # k.k.(n levels).z = ${?u}: the resolver recurses once per level
        v = Obj({"z": Slot("z", [Subst(("u",), True)], ("k",) * n + ("z",))})
        for i in range(n, 0, -1):
            v = Obj({"k": Slot("k", [v], ("k",) * i)})
        return Config(
            HoconObject({}),
            resolved=False,
            res_obj_root=v,
            resolve_opts=ResolveOptions(),
            pending=HoconObject({"k": Placeholder(None)}),
        )

    def deep_pending():
        # k = [[ … [${U}] … ]] kept unresolved: the placeholder check walks it
        v = Placeholder(None)
        for _ in range(N):
            v = HoconArray([v])
        return Config(
            HoconObject({}),
            resolved=False,
            res_obj_root=SHALLOW_UNRES._res_obj_root,
            resolve_opts=ResolveOptions(),
            pending=HoconObject({"k": v}),
        )

    def deep_peek():
        # k = a kept stack whose top object is an overlay nested N deep: the
        # scalar getters' peek (k.x) asks it for x, which recurses per level
        from hocon._internal.resolver.merge import Overlay
        from hocon._internal.resolver.values import Scalar, Unresolved

        o = Obj({"x": Slot("x", [Scalar("1", "number", False)], ("k", "x"))})
        for _ in range(N):
            o = Overlay([o])
        return Config(
            HoconObject({}),
            resolved=False,
            res_obj_root=SHALLOW_UNRES._res_obj_root,
            resolve_opts=ResolveOptions(),
            pending=HoconObject({"k": Placeholder([o, Unresolved(Subst(("U",), False))])}),
        )

    UNRES, PENDING, PEEK = deep_unresolved(), deep_pending(), deep_peek()
    assert not UNRES.is_resolved() and not PENDING.is_resolved()
    """
)

_RUN = (
    _SETUP
    + textwrap.dedent(
        """
    import tempfile, os
    call = sys.argv[1]
    try:
        eval(call)
        print("no error")
    except Exception as e:
        print(type(e).__module__ + "." + type(e).__name__ + "|" + str(e))
    """
    )
)

_DEEP_TEXT = '"k = " + "{k = " * N + "1" + "}" * N'
_PARSE_FILE = (
    "(lambda d: (open(os.path.join(d, 'a.conf'), 'w').write("
    + _DEEP_TEXT
    + "), hocon.parse_file(os.path.join(d, 'a.conf'), env={})))(tempfile.mkdtemp())"
)
_PARSE = "hocon.errors.ParseError"
_RESOLVE = "hocon.errors.ResolveError"
_CONFIG = "hocon.errors.ConfigError"
_ADAPTER = "hocon.adapters.AdapterError"

# (entry point, call, the typed error it must raise, the prefix of its message:
# a Config method names itself; get_int / get_float go through get_number)
_CASES = [
    # parse: the whole build, resolve and conversion
    ("parse", f"hocon.parse({_DEEP_TEXT}, env={{}})", _PARSE, ""),
    ("parse_file", _PARSE_FILE, _PARSE, ""),
    ("from_map", "hocon.from_map(nested_dict())", _CONFIG, "from_map: "),
    # resolve / resolve_with: receiver and source conversions, the resolve,
    # key-shape filtering and placeholder stripping
    ("resolve", "UNRES.resolve(use_system_environment=False)", _RESOLVE, "resolve: "),
    (
        "resolve-allow-unresolved",
        "UNRES.resolve(allow_unresolved=True, use_system_environment=False)",
        _RESOLVE,
        "resolve: ",
    ),
    ("resolve_with-receiver", "UNRES.resolve_with(SHALLOW)", _RESOLVE, "resolve_with: "),
    ("resolve_with-source", "SHALLOW_UNRES.resolve_with(DEEP)", _RESOLVE, "resolve_with: "),
    ("with_fallback-receiver", "DEEP.with_fallback(SHALLOW)", _CONFIG, "with_fallback: "),
    ("with_fallback-fallback", "SHALLOW.with_fallback(DEEP)", _CONFIG, "with_fallback: "),
    # export
    ("to_object", "DEEP.to_object()", _CONFIG, "to_object: "),
    ("render_hocon", "DEEP.render_hocon()", _CONFIG, "render_hocon: "),
    ("decode", "DEEP.decode(Any)", _CONFIG, "decode: "),
    ("get", "DEEP.get('k')", _CONFIG, "get: "),
    ("getitem", "DEEP['k']", _CONFIG, "__getitem__: "),
    ("eq", "DEEP == DEEP2", _CONFIG, "__getitem__: "),
    ("get_list", "DEEP.get_list('l')", _CONFIG, "get_list: "),
    # the scalar getters through a kept stack whose top object is a deeply
    # nested overlay (the peek asks it for the key), and the other getters on
    # a deep unresolved value (the placeholder check walks it)
    ("peek-get_string", "PEEK.get_string('k.x')", _CONFIG, "get_string: "),
    ("peek-get_number", "PEEK.get_number('k.x')", _CONFIG, "get_number: "),
    ("peek-get_int", "PEEK.get_int('k.x')", _CONFIG, "get_number: "),
    ("peek-get_float", "PEEK.get_float('k.x')", _CONFIG, "get_number: "),
    ("peek-get_boolean", "PEEK.get_boolean('k.x')", _CONFIG, "get_boolean: "),
    ("peek-get_duration", "PEEK.get_duration('k.x')", _CONFIG, "get_duration: "),
    ("peek-get_bytes", "PEEK.get_bytes('k.x')", _CONFIG, "get_bytes: "),
    ("peek-get_period", "PEEK.get_period('k.x')", _CONFIG, "get_period: "),
    ("pending-get_value", "PENDING.get_value('k.x')", _CONFIG, "get_value: "),
    ("pending-get_config", "PENDING.get_config('k.x')", _CONFIG, "get_config: "),
    ("pending-get_list", "PENDING.get_list('k.x')", _CONFIG, "get_list: "),
    ("pending-decode", "PENDING.decode(Any, 'k.x')", _CONFIG, "decode: "),
    ("pending-get", "PENDING.get('k')", _CONFIG, "get: "),
    ("pending-getitem", "PENDING['k']", _CONFIG, "__getitem__: "),
    ("pending-contains", "'k.x' in PENDING", _CONFIG, "__contains__: "),
]

# The format adapters raise AdapterError at every depth. At 5,000 levels the
# decoders overflow first (TOML tables and arrays, JSONC, JSON5, the YAML
# parser). The 700-level object cases are decoded without overflowing (JSONC
# objects, TOML dotted keys, a YAML tree handed in) and overflow only in the
# conversion to a Config, where from_map's own guard used to give ConfigError.
_CASES += [
    ("toml-table-5000", "toml.parse(toml_table(5000))", _ADAPTER, "toml: "),
    ("toml-array-5000", "toml.parse(toml_array(5000))", _ADAPTER, "toml: "),
    ("jsonc-array-5000", "jsonc.parse(json_doc(5000))", _ADAPTER, "jsonc: "),
    ("json5-5000", "json5.parse(json_doc(5000))", _ADAPTER, "json5: "),
    ("yaml-parse-5000", "yaml.parse(yaml_flow(5000))", _ADAPTER, "yaml: "),
    ("yaml-from_value-5000", "yaml.from_value(nested_dict(5000))", _ADAPTER, "yaml: "),
    ("jsonc-object-700", "jsonc.parse(json_objects(700))", _ADAPTER, "jsonc: "),
    ("toml-dotted-700", "toml.parse(toml_dotted(700))", _ADAPTER, "toml: "),
    ("yaml-from_value-700", "yaml.from_value(nested_dict(700))", _ADAPTER, "yaml: "),
]

@pytest.mark.parametrize(
    ("call", "error", "prefix"), [c[1:] for c in _CASES], ids=[c[0] for c in _CASES]
)
def test_a_value_past_the_stack_is_a_typed_error(call: str, error: str, prefix: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", _RUN, call],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    got, _, message = done.stdout.strip().partition("|")
    assert got == error, done.stdout[-500:]
    # The depth guard's own error, from the entry point named, not some other
    # error of that class reached on the way.
    assert message.startswith(prefix) and "nested too deeply" in message, message[:300]


def _deep_config(n: int = 5000) -> hocon.Config:
    v: hocon.HoconValue = hocon.HoconScalar("1", "number")
    for _ in range(n):
        v = hocon.HoconObject({"k": v})
    return hocon.Config(hocon.HoconObject({"k": v}))


def test_in_process_config_methods_raise_their_typed_error() -> None:
    # The same guards in this process, under the default limit, so a
    # regression shows with its traceback (and the coverage run sees them).
    deep = _deep_config()
    with pytest.raises(hocon.ConfigError, match="^to_object: input is nested too deeply"):
        deep.to_object()
    receiver = hocon.parse("z = ${?u}", env={}, resolve_substitutions=False)
    with pytest.raises(hocon.ResolveError, match="^resolve_with: input is nested too deeply"):
        receiver.resolve_with(deep)


def test_in_process_yaml_parse_raises_adapter_error() -> None:
    from hocon.adapters import AdapterError, yaml

    pytest.importorskip("ruamel.yaml")
    with pytest.raises(AdapterError, match="^yaml: input is nested too deeply"):
        yaml.parse("a: " + "[" * 5000 + "1" + "]" * 5000)
