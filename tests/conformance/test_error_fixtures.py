"""xx.hocon error-fixture conformance harness.

Discovers every fixture the canonical corpus marks as *must error* (synced by
``make testdata``) and asserts py.hocon rejects it. xx.hocon marks error
fixtures two ways (see xx.hocon ``docs/fixture-conventions.md``):

- **legacy JSON sidecar** — ``testdata/expected/<base>-expected-error.json``
  (``cycle.conf`` circular include, ``test13-reference-bad-substitutions``
  S13.10, ``subst-tokenize/st-err01–11`` S1.2.2–S1.2.5 / S11.7 / S13.19);
- **plain-text ``.error`` sidecar** — ``testdata/expected/<group>/<name>.error``
  (``SIDECAR_ERROR_CONFS`` / ``ENV_VAR_LIST_ERROR_CONFS``): concat-errors
  S10.4 / S10.13 / S10.19, include-reservation S12.5, self-ref-lookback sr05
  S13a.3, env-var-list ev03 S13c.3 / ev12a S13c.5, path-expr-whitespace pw06
  S11.7 (trailing dot), unquoted-starts us15 S8.6/E8.

Each sidecar names the error category (xx.hocon resolution-model §0): the
``Category`` line of a ``.error``, the ``category`` of a legacy JSON. py.hocon's
error is mapped onto the categories by ``tools/error_category.py``, the one
mapping every runner shares, and the category must be equal. A sidecar without a
category is a fault of the fixture.

Two fixtures carry NO sidecar because Lightbend silently accepts them, yet the
o3co strict-spec posture requires rejection (E9, S12.5): ir03 / ir04, pinned in
``_IMPL_OVERRIDE_ERRORS`` with the category they must fail with, as ts
(``IMPL_OVERRIDE_ERRORS``) and rs (``KNOWN_LIGHTBEND_QUIRKS``) pin them.

Held out of this harness:

- **deferred-resolution dr*** — ``<name>-expected.error`` sidecars belong to the
  E12 scenario-YAML lifecycle (parse-with-options → withFallback → resolve);
  they are not single-``.conf`` fixtures and cannot be driven by ``parse_file``.

us15-incomplete-exp (``a = 1e+x``) was a strict-xfail known gap until the lexer
reserved ``+`` inside unquoted runs (E8 step 4 / S8.1); it is now an ordinary
error fixture.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import error_category
import fetched
import pytest

import hocon

_HERE = Path(__file__).parent
_TESTDATA = _HERE / "testdata"
_EXPECTED = _TESTDATA / "expected"
_CONF = _TESTDATA / "hocon"

_ABSENT = fetched.absence(_EXPECTED, _CONF)

# E9 Lightbend-silent-accept quirks: no sidecar on disk, rejection is still
# normative (xx.hocon docs/fixture-conventions.md §Lightbend quirks), with the
# category each must fail with.
_IMPL_OVERRIDE_ERRORS: dict[str, str] = {
    # `include.foo = 1`
    "include-reservation/ir03-include-dot-foo-equals": error_category.PARSE,
    # `a = { include.bar = 1 }`
    "include-reservation/ir04-include-nested-object": error_category.PARSE,
}

# Known gaps: py.hocon fails the fixture with another category than its
# sidecar's, as (the category py gives, why). The test then xfails, and only
# while py gives exactly that category: the category wanted fails the run (the
# gap closed: remove the entry), and so does any other outcome. The category
# given is a real one: an error of no category (an internal error, a crash) is
# never a gap. An entry whose fixture is not on disk fails the run. None are open.
_CATEGORY_GAPS: dict[str, tuple[str, str]] = {}

# On-disk error-fixture census at the time of writing (guard floor): the
# fixtures with a sidecar under expected/ (legacy JSON and .error) and the
# per-impl overrides, 149 at xx.hocon#153.
_ERROR_FIXTURE_FLOOR = 149


def _discover() -> list[str]:
    """Return sorted fixture bases (posix-relative, no extension) that must error."""
    bases: set[str] = set()
    if not _EXPECTED.is_dir():
        return []
    for root, _dirs, files in os.walk(_EXPECTED):
        for f in files:
            rel = Path(root, f).relative_to(_EXPECTED).as_posix()
            if rel.startswith("deferred-resolution/"):
                continue  # E12 scenario YAMLs — see module docstring.
            if f.endswith("-expected-error.json"):
                bases.add(rel[: -len("-expected-error.json")])
            elif f.endswith(".error") and not f.endswith("-expected.error"):
                # `-expected.error` is the E12 scenario naming — excluded above,
                # filtered again here so a future group reusing it stays out.
                bases.add(rel[: -len(".error")])
    bases.update(_IMPL_OVERRIDE_ERRORS)
    return sorted(base for base in bases if (_CONF / (base + ".conf")).exists())


def _load_env_sidecar(conf: Path) -> dict[str, str]:
    """Env for a fixture = its ``.env`` sidecar only (ambient os.environ is NOT
    included, keeping the run deterministic). Same convention as
    ``test_conformance.py``."""
    env: dict[str, str] = {}
    sidecar = conf.with_suffix(".env")
    if sidecar.exists():
        for line in sidecar.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and "=" in line and not line.startswith("#"):
                k, val = line.split("=", 1)
                env[k] = val
    return env


def _expected_category(base: str) -> str:
    """The category the fixture's sidecar names (or its override's). A missing
    or unknown category is a fault of the fixture, never a gap."""
    if base in _IMPL_OVERRIDE_ERRORS:
        assert not any(
            (_EXPECTED / (base + suffix)).exists() for suffix in (".error", "-expected-error.json")
        ), (
            f"{base}: xx.hocon has a sidecar now; remove the _IMPL_OVERRIDE_ERRORS entry"
        )
        return _IMPL_OVERRIDE_ERRORS[base]
    legacy = _EXPECTED / (base + "-expected-error.json")
    if legacy.exists():
        got = json.loads(legacy.read_text(encoding="utf-8")).get("category")
    else:
        lines = (_EXPECTED / (base + ".error")).read_text(encoding="utf-8").split("\n")
        got = lines[1][len("Category: ") :] if lines[1].startswith("Category: ") else None
    assert got in error_category.CATEGORIES, (
        f"{base}: the sidecar names no error category ({got!r}) — a fault of the fixture"
    )
    return got


def _params() -> list:
    return [pytest.param(base, _CONF / (base + ".conf"), id=base) for base in _discover()]


_PARAMS = _params()


@fetched.parametrize("base,conf", _PARAMS, _ABSENT)
def test_error_fixture(base: str, conf: Path) -> None:
    want = _expected_category(base)
    env = _load_env_sidecar(conf)
    with pytest.raises(Exception) as excinfo:
        hocon.parse_file(str(conf), env=env)
    got = error_category.category(excinfo.value)
    gap = _CATEGORY_GAPS.get(base)
    if gap is not None:
        assert got != want, f"{base}: gives {want} now; remove its _CATEGORY_GAPS entry"
        assert got == gap[0], (
            f"{base}: known gap gives {gap[0]}, now {got}: {excinfo.value!r}"
        )
        pytest.xfail(f"{base}: {want} wanted, py gives {got} ({gap[1]})")
    assert got == want, (
        f"{base}: want {want}, got {got} — {type(excinfo.value).__name__}: {excinfo.value}"
    )


def test_category_gaps_are_on_disk() -> None:
    missing = sorted(set(_CATEGORY_GAPS) - set(b for b in _discover()))
    assert not missing, f"_CATEGORY_GAPS entries with no fixture: {missing}"
    untyped = sorted(
        b for b, (given, _) in _CATEGORY_GAPS.items() if given not in error_category.CATEGORIES
    )
    assert not untyped, f"_CATEGORY_GAPS entries not naming the category py gives: {untyped}"


def test_error_corpus_non_empty() -> None:
    # Guard against a silently-missing corpus (or a sync regression dropping
    # sidecars) producing a green run.
    assert len(_PARAMS) >= _ERROR_FIXTURE_FLOOR, (
        f"error-fixture corpus looks too small ({len(_PARAMS)} < {_ERROR_FIXTURE_FLOOR}) — "
        "run `make testdata`"
    )
