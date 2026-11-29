"""A value deeper than the interpreter's stack fails with the library's typed
error at every public entry point, never a bare ``RecursionError``.

Each entry point that converts or walks a tree is guarded as a whole (the
receiver's and the source's conversions, the resolve, and any post-processing
such as key-shape filtering and placeholder stripping): ``parse`` /
``parse_file`` raise ``ParseError``, ``Config.resolve`` / ``resolve_with``
``ResolveError``, and every other ``Config`` method and ``from_map``
``ConfigError``. No recursion limit is raised by the library.

The deep values (5,000 levels) are built through the public API: a resolved
Config from a ``HoconObject`` tree built iteratively, and the unresolved ones
with the interpreter's limit raised in a thread with a large stack (a caller
that raised it, then called again under the default). Each case runs in a
subprocess with a timeout, so a regression fails instead of crashing the run.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

_SETUP = textwrap.dedent(
    """
    import sys, threading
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

    def nested_dict():
        d = 1
        for _ in range(N):
            d = {"k": d}
        return d

    DEEP = deep_object()
    DEEP2 = deep_object()
    SHALLOW = hocon.parse("s = 1", env={})
    SHALLOW_UNRES = hocon.parse("z = ${?u}", env={}, resolve_substitutions=False)

    built = {}

    def build():
        # Built the way a caller that raised the limit would: deeper than the
        # default stack holds.
        built["unres"] = SHALLOW_UNRES.with_fallback(DEEP)
        text = "k = " + "[" * N + "${U}" + "]" * N
        built["pending"] = hocon.parse(
            text, env={}, resolve_substitutions=False
        ).resolve(allow_unresolved=True, use_system_environment=False)

    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(10 * N + 1000)
    threading.stack_size(1 << 28)
    t = threading.Thread(target=build)
    t.start()
    t.join()
    sys.setrecursionlimit(limit)  # every call below runs under the default
    UNRES, PENDING = built["unres"], built["pending"]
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
        print(type(e).__module__ + "." + type(e).__name__)
    """
    )
)

_DEEP_TEXT = '"k = " + "{k = " * N + "1" + "}" * N'

# (entry point, call, the typed error it must raise)
_CASES = [
    # parse: the whole build, resolve and conversion
    ("parse", f"hocon.parse({_DEEP_TEXT}, env={{}})", "ParseError"),
    (
        "parse_file",
        "(lambda d: (open(os.path.join(d, 'a.conf'), 'w').write("
        + _DEEP_TEXT
        + "), hocon.parse_file(os.path.join(d, 'a.conf'), env={})))(tempfile.mkdtemp())",
        "ParseError",
    ),
    ("from_map", "hocon.from_map(nested_dict())", "ConfigError"),
    # resolve / resolve_with: receiver and source conversions, the resolve,
    # key-shape filtering and placeholder stripping
    ("resolve", "UNRES.resolve(use_system_environment=False)", "ResolveError"),
    (
        "resolve-allow-unresolved",
        "UNRES.resolve(allow_unresolved=True, use_system_environment=False)",
        "ResolveError",
    ),
    ("resolve_with-receiver", "UNRES.resolve_with(SHALLOW)", "ResolveError"),
    ("resolve_with-source", "SHALLOW_UNRES.resolve_with(DEEP)", "ResolveError"),
    ("with_fallback-receiver", "DEEP.with_fallback(SHALLOW)", "ConfigError"),
    ("with_fallback-fallback", "SHALLOW.with_fallback(DEEP)", "ConfigError"),
    # export
    ("to_object", "DEEP.to_object()", "ConfigError"),
    ("render_hocon", "DEEP.render_hocon()", "ConfigError"),
    ("decode", "DEEP.decode(Any)", "ConfigError"),
    ("get", "DEEP.get('k')", "ConfigError"),
    ("getitem", "DEEP['k']", "ConfigError"),
    ("eq", "DEEP == DEEP2", "ConfigError"),
    ("get_list", "DEEP.get_list('l')", "ConfigError"),
    # getters on a deep unresolved value: the placeholder check walks it
    ("pending-get_string", "PENDING.get_string('k.x')", "ConfigError"),
    ("pending-get_number", "PENDING.get_number('k.x')", "ConfigError"),
    ("pending-get_int", "PENDING.get_int('k.x')", "ConfigError"),
    ("pending-get_float", "PENDING.get_float('k.x')", "ConfigError"),
    ("pending-get_boolean", "PENDING.get_boolean('k.x')", "ConfigError"),
    ("pending-get_duration", "PENDING.get_duration('k.x')", "ConfigError"),
    ("pending-get_bytes", "PENDING.get_bytes('k.x')", "ConfigError"),
    ("pending-get_period", "PENDING.get_period('k.x')", "ConfigError"),
    ("pending-get_value", "PENDING.get_value('k.x')", "ConfigError"),
    ("pending-get_config", "PENDING.get_config('k.x')", "ConfigError"),
    ("pending-get_list", "PENDING.get_list('k.x')", "ConfigError"),
    ("pending-decode", "PENDING.decode(Any, 'k.x')", "ConfigError"),
    ("pending-get", "PENDING.get('k')", "ConfigError"),
    ("pending-getitem", "PENDING['k']", "ConfigError"),
    ("pending-contains", "'k.x' in PENDING", "ConfigError"),
]


@pytest.mark.parametrize(
    ("call", "want"), [(c[1], c[2]) for c in _CASES], ids=[c[0] for c in _CASES]
)
def test_a_value_past_the_stack_is_a_typed_error(call: str, want: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", _RUN, call],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip() == f"hocon.errors.{want}"
