"""An override of an object's leaf from an unset environment variable keeps the
default, also when a sibling is overridden afterwards (py.hocon#64, xx.hocon
rq39). Before, `db.port = ${?…}` after `db.host = ${?…}` dropped `db.host`.

The fix is narrow. The last tests pin what it leaves as it was, some of it
wrong; the resolution model of o3co/xx.hocon#67 replaces them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import hocon

DEFAULTS = "db { host = localhost, port = 5432 }\n"
URL = 'url = "jdbc://"${db.host}":"${db.port}\n'
KEPT = {"db": {"host": "localhost", "port": 5432}, "url": "jdbc://localhost:5432"}


def read(src: str, **env: str) -> object:
    return hocon.parse(src, env=env).to_object()


@pytest.mark.parametrize(
    "src",
    [
        DEFAULTS + "db.host = ${?H}\ndb.port = ${?P}\n" + URL,
        "db.host = localhost\ndb.port = 5432\ndb.host = ${?H}\ndb.port = ${?P}\n" + URL,
        DEFAULTS + "db { host = ${?H} }\ndb { port = ${?P} }\n" + URL,
        DEFAULTS + "db { host = ${?H}, port = ${?P} }\n" + URL,
    ],
    ids=["dotted overrides", "dotted defaults too", "object overrides", "one object with both"],
)
def test_unset_overrides_keep_the_defaults(src: str) -> None:
    assert read(src) == KEPT


def test_a_deeper_object() -> None:
    src = (
        "s.db { host = a, port = 1, user = u }\n"
        "s.db.host = ${?H}\ns.db.port = ${?P}\ns.db.user = ${?U}\n"
    )
    assert read(src) == {"s": {"db": {"host": "a", "port": 1, "user": "u"}}}


def test_a_variable_that_is_set_wins() -> None:
    src = DEFAULTS + "db.host = ${?H}\ndb.port = ${?P}\n" + URL
    assert read(src, H="example.org") == {
        "db": {"host": "example.org", "port": 5432},
        "url": "jdbc://example.org:5432",
    }


def test_an_earlier_value_in_the_overriding_object_is_the_fallback() -> None:
    src = DEFAULTS + "db { host = b, host = ${?H} }\n"
    assert read(src) == {"db": {"host": "b", "port": 5432}}


def test_other_literal_defaults() -> None:
    src = (
        "db { t = 10 s, l = [1, 2], z = null, n = 1 }\n"
        "db.t = ${?T}\ndb.l = ${?L}\ndb.z = ${?Z}\ndb.n = ${?N}\n"
    )
    assert read(src) == {"db": {"t": "10 s", "l": [1, 2], "z": None, "n": 1}}


def test_the_nearer_of_two_defaults_stays() -> None:
    assert read("a.b.x = 1\na { b.x = 2, b.x = ${?X} }\n") == {"a": {"b": {"x": 2}}}


def test_an_override_that_names_a_document_key_does_not_hide_its_value() -> None:
    src = "a { x = 1, y = 2 }\na.x = ${?b}\na = ${a}\nb = ${?a.y}\n"
    assert read(src) == {"a": {"x": 2, "y": 2}, "b": 2}


def test_a_required_override_does_not_fall_back() -> None:
    with pytest.raises(hocon.ResolveError):
        read(DEFAULTS + "db.host = ${H}\ndb.port = ${?P}\n")


@pytest.mark.parametrize(
    ("src", "want"),
    [
        (
            DEFAULTS + "db.host = ${?A}\ndb.host = ${?B}\ndb.port = ${?P}\n",
            {"db": {"port": 5432}},
        ),
        (
            "env.h = 1\n" + DEFAULTS + "db.host = ${?env.h2}\ndb.port = ${?P}\n",
            {"env": {"h": 1}, "db": {"port": 5432}},
        ),
        (DEFAULTS + "db.host = ${?db.none}\ndb.port = ${?P}\n", {"db": {"port": 5432}}),
    ],
    ids=["overridden twice", "a path that starts at a root key", "a path into its own object"],
)
def test_left_as_before(src: str, want: object) -> None:
    assert read(src) == want


def test_the_kept_default_is_not_what_a_reference_elsewhere_looks_back_to() -> None:
    src = "x = [1]\ndb { x = 1, copy = ${x} }\ndb.x = ${?M}\nx += 2\n"
    assert read(src) == {"x": [1, 2], "db": {"x": 1, "copy": [1, 2]}}
    src = "o { o = 1 }\no { o = ${?M}, history = ${o} }\n"
    assert read(src) == {"o": {"o": 1, "history": {"o": 1}}}


def test_an_included_default_is_left_as_before(tmp_path: Path) -> None:
    """Lightbend drops it."""
    (tmp_path / "inner.conf").write_text("db { x = 1, y = 2 }\n")
    main = tmp_path / "main.conf"
    main.write_text('include "inner.conf"\ndb.x = ${?X}\ndb.y = ${?Y}\n')
    assert hocon.parse_file(main, env={}).to_object() == {"db": {"y": 2}}
