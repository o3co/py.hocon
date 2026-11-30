"""E12 deferred-resolution scenario fixtures (dr01-dr30).

Layer-2 YAML scenario runner for the E12 corpus (deferred substitution
resolution — the Lightbend-aligned ``parse / withFallback / resolve()``
lifecycle; see xx.hocon ``docs/extra-spec-conventions.md`` §E12 and the fixture
group README under ``tests/conformance/testdata/hocon/deferred-resolution/``).

Each ``.yaml`` scenario declares input *sources* (``parseString`` with
``resolveSubstitutions: false`` per the runner contract, or ``fromMap``), an
explicit *build* step sequence (``take`` / ``extract`` / ``withFallback`` /
``resolve`` / ``resolveWith``), and an *expect* block (success: expected JSON +
``isResolved`` + getter assertions; error: category / step index / message
substring). Step semantics mirror rs.hocon's
``tests/deferred_resolution_fixtures.rs`` driver: sources build first (build
failures surface at the step that first uses the source), every build step
records its error so ``errorAt`` indexes stay aligned, and the artifact named
by the last step's ``as`` (default ``result``) is validated. Like the rs
driver, ``resolve``/``resolveWith`` default ``useSystemEnvironment`` to False
so ambient environment variables cannot leak into CI runs (every corpus step
sets it explicitly anyway).

Success trees are compared against the Lightbend-generated
``expected/deferred-resolution/<stem>-expected.json`` ground truth when present
(the whole stem; falling back to the in-YAML ``expect.json``), as JSON values
with their types and keys (``_tree``). Per the fixture conventions' runner
contract, a resolved success scenario with neither, or with both and they
differ, is a fixture fault (``_FixtureFault``); an expected tree on an
unresolved result fails unless the scenario states ``isResolved: false``.

py.hocon has zero runtime dependencies, so the scenarios are loaded with a
purpose-built mini-YAML reader instead of PyYAML. Supported subset (all the
corpus uses, verified by inspection; anything else raises ``_YamlSubsetError``):

- space-indented block mappings and block sequences (``- item``, one line each)
- full-line ``#`` comments and blank lines (outside block scalars)
- block scalars ``|`` / ``|-`` / ``>`` (folded lines joined with spaces)
- single-line flow collections ``{ k: v, ... }`` / ``[a, b]``, nestable
- double-quoted strings (minimal ``\\``-escape handling) and plain scalars
  typed as int / float / true / false / null / string

Error-category mapping for py.hocon (fixture README §"Error category mapping"):
``ParseError`` → ``hocon.ParseError``; ``ResolveError`` → ``hocon.ResolveError``;
``NotResolved`` → ``hocon.NotResolvedError``; ``TypeError`` → a concatenation
type error (a ``ResolveError`` whose message starts "cannot concatenate", raised
while parsing or resolving, S10.4 / S10.13; py has no subclass for it) or a
wrong-type ``ConfigError`` from ``parse`` / ``extract`` (an array root, "expected
<type> at …"), not "path not found" (Lightbend's Missing) nor NotResolved;
``CycleError`` → ``ResolveError`` (py has no dedicated cycle class — explicitly
allowed by the dr06/dr18 fixture notes).
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import fetched
import pytest

import hocon
from hocon import Config, ConfigError, NotResolvedError, ParseError, ResolveError

_HERE = Path(__file__).parent
_DR_YAML = _HERE / "conformance" / "testdata" / "hocon" / "deferred-resolution"
_DR_EXPECTED = _HERE / "conformance" / "testdata" / "expected" / "deferred-resolution"

_ABSENT = fetched.absence(_DR_YAML, pattern="*.yaml") or fetched.absence(_DR_EXPECTED)


# ─── mini-YAML reader (fixture-controlled subset; see module docstring) ────────


class _YamlSubsetError(ValueError):
    """Scenario file uses YAML outside the supported subset."""


class _TreeMismatch(AssertionError):
    """The resolved tree differs from the expected one, or a tree is expected
    and the result is unresolved (the only failure a known gap may have)."""


class _FixtureFault(Exception):
    """The scenario's tree expectation is broken: a resolved success scenario
    with neither a Lightbend ``-expected.json`` nor a YAML ``json``, or with both
    and they differ. A fault of the fixture, to be fixed in xx.hocon, not a gap
    of py: it is not an AssertionError, so no known gap, getter gap or pending
    alignment accepts it."""


_KEY_RE = re.compile(r"[A-Za-z0-9_.\-]+")
_INT_RE = re.compile(r"-?\d+")
_FLOAT_RE = re.compile(r"-?\d+\.\d+")


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_skippable(line: str) -> bool:
    s = line.strip()
    return not s or s.startswith("#")


def _typed_scalar(tok: str) -> Any:
    if tok == "null":
        return None
    if tok == "true":
        return True
    if tok == "false":
        return False
    if _INT_RE.fullmatch(tok):
        return int(tok)
    if _FLOAT_RE.fullmatch(tok):
        return float(tok)
    return tok


def _skip_spaces(s: str, pos: int) -> int:
    while pos < len(s) and s[pos] == " ":
        pos += 1
    return pos


def _parse_quoted(s: str, pos: int) -> tuple[str, int]:
    # s[pos] == '"'; minimal escape handling (corpus uses none).
    pos += 1
    out: list[str] = []
    while pos < len(s):
        ch = s[pos]
        if ch == "\\" and pos + 1 < len(s):
            out.append(s[pos + 1])
            pos += 2
            continue
        if ch == '"':
            return "".join(out), pos + 1
        out.append(ch)
        pos += 1
    raise _YamlSubsetError(f"unterminated quoted string: {s!r}")


def _parse_flow_value(s: str, pos: int) -> tuple[Any, int]:
    pos = _skip_spaces(s, pos)
    if pos >= len(s):
        raise _YamlSubsetError(f"missing flow value: {s!r}")
    ch = s[pos]
    if ch == "{":
        return _parse_flow_map(s, pos)
    if ch == "[":
        return _parse_flow_list(s, pos)
    if ch == '"':
        return _parse_quoted(s, pos)
    end = pos
    while end < len(s) and s[end] not in ",}]":
        end += 1
    return _typed_scalar(s[pos:end].strip()), end


def _parse_flow_map(s: str, pos: int) -> tuple[dict[str, Any], int]:
    pos = _skip_spaces(s, pos + 1)  # past '{'
    out: dict[str, Any] = {}
    if pos < len(s) and s[pos] == "}":
        return out, pos + 1
    while True:
        pos = _skip_spaces(s, pos)
        colon = s.find(":", pos)
        if colon < 0:
            raise _YamlSubsetError(f"missing ':' in flow mapping: {s!r}")
        key = s[pos:colon].strip()
        if not _KEY_RE.fullmatch(key):
            raise _YamlSubsetError(f"bad flow mapping key {key!r} in {s!r}")
        out[key], pos = _parse_flow_value(s, colon + 1)
        pos = _skip_spaces(s, pos)
        if pos < len(s) and s[pos] == ",":
            pos += 1
            continue
        if pos < len(s) and s[pos] == "}":
            return out, pos + 1
        raise _YamlSubsetError(f"unterminated flow mapping: {s!r}")


def _parse_flow_list(s: str, pos: int) -> tuple[list[Any], int]:
    pos = _skip_spaces(s, pos + 1)  # past '['
    out: list[Any] = []
    if pos < len(s) and s[pos] == "]":
        return out, pos + 1
    while True:
        item, pos = _parse_flow_value(s, pos)
        out.append(item)
        pos = _skip_spaces(s, pos)
        if pos < len(s) and s[pos] == ",":
            pos = _skip_spaces(s, pos + 1)
            continue
        if pos < len(s) and s[pos] == "]":
            return out, pos + 1
        raise _YamlSubsetError(f"unterminated flow list: {s!r}")


def _parse_inline_value(rest: str, lineno: int) -> Any:
    """Value on the same line as its key / dash. Flow collections and quoted
    strings are delimiter-parsed; anything else is one whole plain scalar
    (plain block scalars may contain commas, colons, '#', etc.)."""
    if rest[0] in '{["':
        value, pos = _parse_flow_value(rest, 0)
        if rest[pos:].strip():
            raise _YamlSubsetError(f"trailing content at line {lineno}: {rest[pos:]!r}")
        return value
    return _typed_scalar(rest)


def _parse_block_scalar(
    lines: list[str], i: int, key_indent: int, style: str
) -> tuple[str, int]:
    collected: list[str] = []
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            collected.append("")
            i += 1
            continue
        if _indent_of(line) <= key_indent:
            break
        collected.append(line)
        i += 1
    non_blank = [ln for ln in collected if ln.strip()]
    if not non_blank:
        raise _YamlSubsetError(f"empty block scalar near line {i + 1}")
    base = min(_indent_of(ln) for ln in non_blank)
    body = [ln[base:] if ln.strip() else "" for ln in collected]
    while body and body[-1] == "":
        body.pop()
    if style == ">":
        return " ".join(body) + "\n", i
    if style == "|":
        return "\n".join(body) + "\n", i
    return "\n".join(body), i  # "|-"


def _parse_child(lines: list[str], i: int, parent_indent: int) -> tuple[Any, int]:
    while i < len(lines) and _is_skippable(lines[i]):
        i += 1
    if i >= len(lines) or _indent_of(lines[i]) <= parent_indent:
        raise _YamlSubsetError(f"expected nested block after line {i}")
    child_indent = _indent_of(lines[i])
    if lines[i][child_indent:].startswith("- "):
        return _parse_sequence(lines, i, child_indent)
    return _parse_mapping(lines, i, child_indent)


def _parse_sequence(lines: list[str], i: int, indent: int) -> tuple[list[Any], int]:
    out: list[Any] = []
    while i < len(lines):
        line = lines[i]
        if _is_skippable(line):
            i += 1
            continue
        ind = _indent_of(line)
        if ind < indent:
            break
        content = line[ind:]
        if ind > indent or not content.startswith("- "):
            raise _YamlSubsetError(f"unexpected sequence item at line {i + 1}: {line!r}")
        item = content[2:].strip()
        if not item:
            raise _YamlSubsetError(f"multi-line sequence item at line {i + 1} unsupported")
        out.append(_parse_inline_value(item, i + 1))
        i += 1
    return out, i


def _parse_mapping(lines: list[str], i: int, indent: int) -> tuple[dict[str, Any], int]:
    out: dict[str, Any] = {}
    while i < len(lines):
        line = lines[i]
        if _is_skippable(line):
            i += 1
            continue
        ind = _indent_of(line)
        if ind < indent:
            break
        content = line[ind:]
        if ind > indent or content.startswith("- "):
            raise _YamlSubsetError(f"unexpected line {i + 1} in mapping: {line!r}")
        key, sep, rest = content.partition(":")
        if not sep or not _KEY_RE.fullmatch(key):
            raise _YamlSubsetError(f"bad mapping entry at line {i + 1}: {line!r}")
        rest = rest.strip()
        i += 1
        if rest == "":
            out[key], i = _parse_child(lines, i, ind)
        elif rest in ("|", "|-", ">"):
            out[key], i = _parse_block_scalar(lines, i, ind, rest)
        else:
            out[key] = _parse_inline_value(rest, i)
    return out, i


def _load_scenario(path: Path) -> dict[str, Any]:
    lines = path.read_text(encoding="utf-8").split("\n")
    scenario, i = _parse_mapping(lines, 0, 0)
    while i < len(lines):
        if not _is_skippable(lines[i]):
            raise _YamlSubsetError(f"{path.name}: trailing content at line {i + 1}")
        i += 1
    for required in ("description", "sources", "build", "expect"):
        if required not in scenario:
            raise _YamlSubsetError(f"{path.name}: missing required key {required!r}")
    return scenario


# ─── scenario runner (mirrors rs.hocon tests/deferred_resolution_fixtures.rs) ──


class _HarnessError(Exception):
    """Runner-internal wiring failure — never matches an expected error category."""


def _build_source(spec: dict[str, Any]) -> Config:
    if "parseString" in spec:
        po = spec.get("parseOptions") or {}
        origin = po.get("originDescription") or spec.get("originDescription")
        # Runner contract: default resolveSubstitutions=false unless set true.
        # env={} keeps the harness deterministic — parse() otherwise captures
        # dict(os.environ), which _effective_resolve_opts carries into the later
        # resolve step, so ambient environment could leak into CI results. No
        # fixture sets useSystemEnvironment=true, so an empty env is correct.
        return hocon.parse(
            spec["parseString"],
            resolve_substitutions=bool(po.get("resolveSubstitutions", False)),
            origin_description=origin,
            env={},
        )
    if "fromMap" in spec:
        return hocon.from_map(spec["fromMap"], spec.get("originDescription"))
    return hocon.empty(spec.get("originDescription"))


def _lookup(
    name: str, artifacts: dict[str, Config], source_errors: dict[str, Exception]
) -> Config:
    if name in artifacts:
        return artifacts[name]
    if name in source_errors:
        raise source_errors[name]
    raise _HarnessError(f"artifact {name!r} not found")


def _execute_step(
    step: dict[str, Any],
    artifacts: dict[str, Config],
    source_errors: dict[str, Exception],
) -> Exception | None:
    op = step.get("op")
    try:
        if op == "take":
            artifacts[step["as"]] = _lookup(step["source"], artifacts, source_errors)
        elif op == "extract":
            this = _lookup(step["this"], artifacts, source_errors)
            artifacts[step["as"]] = this.get_config(step["path"])
        elif op == "withFallback":
            this = _lookup(step["this"], artifacts, source_errors)
            other = _lookup(step["other"], artifacts, source_errors)
            artifacts[step["as"]] = this.with_fallback(other)
        elif op == "resolve":
            this = _lookup(step["this"], artifacts, source_errors)
            artifacts[step["as"]] = this.resolve(
                allow_unresolved=bool(step.get("allowUnresolved", False)),
                use_system_environment=bool(step.get("useSystemEnvironment", False)),
            )
        elif op == "resolveWith":
            this = _lookup(step["this"], artifacts, source_errors)
            source = _lookup(step["source"], artifacts, source_errors)
            artifacts[step["as"]] = this.resolve_with(
                source,
                allow_unresolved=bool(step.get("allowUnresolved", False)),
                use_system_environment=bool(step.get("useSystemEnvironment", False)),
            )
        else:
            raise _HarnessError(f"unknown op {op!r}")
    except Exception as exc:  # noqa: BLE001 — every step error feeds errorAt matching
        return exc
    return None


def _run_scenario(
    scenario: dict[str, Any],
) -> tuple[dict[str, Config], list[Exception | None], str]:
    artifacts: dict[str, Config] = {}
    source_errors: dict[str, Exception] = {}
    for name, spec in scenario["sources"].items():
        try:
            artifacts[name] = _build_source(spec)
        except Exception as exc:  # noqa: BLE001 — surfaced at the step that uses the source
            source_errors[name] = exc
    step_errors: list[Exception | None] = []
    final_name = "result"
    for step in scenario["build"]:
        step_errors.append(_execute_step(step, artifacts, source_errors))
        if step.get("as"):
            final_name = step["as"]
    return artifacts, step_errors, final_name


# ─── expectation validation ────────────────────────────────────────────────────

_CATEGORY_TYPES: dict[str, tuple[type[BaseException], ...]] = {
    "ParseError": (ParseError,),
    "ResolveError": (ResolveError,),
    "NotResolved": (NotResolvedError,),
    "TypeError": (ResolveError, ConfigError),
    "CycleError": (ResolveError,),
}

# py's concatenation type errors (merge._string_concat_error / _same_kind_error)
# are ResolveErrors told apart by their message; any other ResolveError (a
# cycle, an undefined substitution, an internal error) is not a TypeError. The
# ConfigErrors a step raises are parse's array root and extract's get_config:
# only their wrong-type forms count.
_TYPE_ERROR_MARK = "cannot concatenate "


def _is_type_error(err: Exception) -> bool:
    msg = str(err)
    if isinstance(err, ResolveError):
        return msg.startswith(_TYPE_ERROR_MARK)
    if isinstance(err, ConfigError) and not isinstance(err, NotResolvedError):
        return msg.startswith("expected ") or "rather than object at file root" in msg
    return False


# The runner fails on a key it does not know, so a fixture that asserts
# something new cannot pass by being skipped.
_EXPECT_KEYS = {
    "outcome", "json", "isResolved", "getter", "errorCategory", "errorAt", "errorContains",
}
_GETTER_KEYS = {
    "path", "probe", "expectString", "expectInt", "expectDouble", "expectArray", "expectError",
}

# The typed number reads (xx.hocon#171): expectInt and probe int read with the
# integer getter, expectDouble and probe double with the floating-point one. The
# fixture README asks an implementation with its own typed decoding path to
# assert the same expectations there, so each also reads with decode.
_Read = Callable[[Config, str], Any]
_NUMBER_READS: dict[str, tuple[tuple[str, _Read], ...]] = {
    "int": (
        ("get_int", lambda c, p: c.get_int(p)),
        ("decode int", lambda c, p: c.decode(int, p)),
    ),
    "double": (
        ("get_float", lambda c, p: c.get_float(p)),
        ("decode float", lambda c, p: c.decode(float, p)),
    ),
}


def _tree(v: Any) -> Any:
    """A decoded JSON value tagged with its type, for comparison: key order is
    ignored and numbers compare by value (``1`` is ``1.0``), but the string
    ``"1.5"`` is not the number ``1.5``, ``true`` is not ``1``, and a null-valued
    key is not a missing one."""
    if isinstance(v, dict):
        return {k: _tree(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_tree(x) for x in v]
    if isinstance(v, bool):
        return ("bool", v)
    if isinstance(v, (int, float)):
        return ("num", v)
    if v is None:
        return ("null",)
    return ("str", v)


def _lightbend_json(expected_dir: Path, stem: str) -> str | None:
    """The text of the scenario's Lightbend ``<stem>-expected.json`` in
    ``expected_dir`` (the whole scenario stem), or None when xx.hocon generated
    none for it."""
    path = expected_dir / f"{stem}-expected.json"
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _expected_tree(stem: str, expect: dict[str, Any], lightbend: str | None) -> Any:
    """The tree a success scenario expects (``_tree``-tagged): Lightbend's
    ``-expected.json`` when xx.hocon generated one, else the YAML
    ``expect.json``, or None when there is neither. Both, with different
    values, is a _FixtureFault."""
    from_yaml = _tree(json.loads(expect["json"])) if "json" in expect else None
    if lightbend is None:
        return from_yaml
    from_file = _tree(json.loads(lightbend))
    if from_yaml is not None and from_yaml != from_file:
        raise _FixtureFault(
            f"{stem}: the fixture disagrees with itself (fix it in xx.hocon): "
            f"Lightbend -expected.json is {from_file}, expect.json is {from_yaml}"
        )
    return from_file


def _tree_mismatch(
    stem: str, expect: dict[str, Any], cfg: Config, lightbend: str | None
) -> _TreeMismatch | None:
    """The tree comparison of a success scenario's result (fixture conventions,
    "Per-impl test runner contract"): none when the scenario states
    ``isResolved: false``; a _FixtureFault for a resolved result with no
    expected tree; a mismatch for an unresolved result where a tree is expected
    (whether or not the scenario says ``isResolved: true``) or a resolved tree
    that differs."""
    if expect.get("isResolved") is False:
        return None
    want = _expected_tree(stem, expect, lightbend)
    if want is None:
        if cfg.is_resolved():
            raise _FixtureFault(
                f"{stem}: a resolved success scenario with no Lightbend -expected.json "
                "and no expect.json: nothing checks its tree"
            )
        return None
    if not cfg.is_resolved():
        return _TreeMismatch(
            f"{stem}: a tree is expected, but the result is unresolved\n want: {want}"
        )
    got = _tree(json.loads(cfg._render_json_for_test()))
    if got != want:
        return _TreeMismatch(f"{stem}: JSON tree mismatch\n got:  {got}\n want: {want}")
    return None


def _is_category(err: ConfigError, want: str) -> bool:
    """A getter's error is the fixture's NotResolved or TypeError (Lightbend's
    WrongType: a ConfigError that is not NotResolvedError and not "path not
    found")."""
    if want == "NotResolved":
        return isinstance(err, NotResolvedError)
    return not isinstance(err, NotResolvedError) and str(err).startswith("expected ")


def _number_misses(
    cfg: Config, path: str, probe: str, check: Callable[[Any], bool], want: str
) -> list[tuple[str, str]]:
    """The typed number reads of ``path`` that do not give ``want``, as
    ("<read> <path> -> <what it gave>", detail); what a read gave is its error
    class or the value's repr. A read that raises anything but a ConfigError
    propagates."""
    misses: list[tuple[str, str]] = []
    for label, read in _NUMBER_READS[probe]:
        try:
            got: Any = read(cfg, path)
        except ConfigError as err:
            got = err
        if not check(got):
            gave = type(got).__name__ if isinstance(got, ConfigError) else repr(got)
            misses.append(
                (f"{label} {path} -> {gave}", f"{label} {path!r} gave {got!r}, want {want}")
            )
    return misses


def _assert_getter(stem: str, cfg: Config, g: dict[str, Any]) -> list[tuple[str, str]]:
    """Check one getter assertion. A typed number read that misses is
    returned as (miss, detail), for _validate_success to match against
    _GETTER_GAPS; every other miss fails here."""
    unknown = set(g) - _GETTER_KEYS
    assert not unknown, f"{stem}: unsupported getter assertion keys {sorted(unknown)}"
    expects = sorted(k for k in g if k.startswith("expect"))
    assert len(expects) == 1, f"{stem}: a getter assertion sets one expect key, got {expects}"
    path = g["path"]
    probe = g.get("probe")
    if probe is not None:
        assert probe in _NUMBER_READS, f"{stem}: unsupported probe {probe!r}"
        assert "expectError" in g, f"{stem}: probe goes with expectError, got {expects}"
    if "expectError" in g:
        want = g["expectError"]
        assert want in ("NotResolved", "TypeError"), f"{stem}: unsupported expectError {want!r}"
        if probe is not None:
            return _number_misses(
                cfg, path, probe,
                lambda got: isinstance(got, ConfigError) and _is_category(got, want), want,
            )
        # The string getter, as the fixture conventions' "Getter assertions"
        # probe (Lightbend's getString): NotResolved for a kept value it
        # cannot see through, TypeError (a ConfigError that is not
        # NotResolvedError and not "path not found") for an object, a list,
        # a kept stack with an object on top, or a path below a scalar or list.
        with pytest.raises(ConfigError) as e:
            cfg.get_string(path)
        err = e.value
        where = f"{stem}: getter {path!r}: {err!r}"
        assert _is_category(err, want), where
        if want == "TypeError":
            assert str(err).startswith("expected scalar at "), where
        return []
    if "expectInt" in g:
        n = g["expectInt"]
        return _number_misses(
            cfg, path, "int", lambda got: type(got) is int and got == n, repr(n)
        )
    if "expectDouble" in g:
        x = g["expectDouble"]
        return _number_misses(
            cfg, path, "double", lambda got: type(got) is float and got == x, repr(x)
        )
    if "expectString" in g:
        assert cfg.get_string(path) == g["expectString"], f"{stem}: getter {path!r}"
    if "expectArray" in g:
        assert cfg.get_list(path) == g["expectArray"], f"{stem}: getter {path!r}"
    return []


def _validate_success(
    stem: str,
    expect: dict[str, Any],
    artifacts: dict[str, Config],
    final_name: str,
    step_errors: list[Exception | None],
) -> None:
    for idx, err in enumerate(step_errors):
        assert err is None, f"{stem}: unexpected error at step {idx}: {err!r}"
    assert final_name in artifacts, f"{stem}: final artifact {final_name!r} not built"
    cfg = artifacts[final_name]
    if "isResolved" in expect:
        assert cfg.is_resolved() is expect["isResolved"], (
            f"{stem}: is_resolved() = {cfg.is_resolved()}, want {expect['isResolved']}"
        )
    mismatch = _tree_mismatch(stem, expect, cfg, _lightbend_json(_DR_EXPECTED, stem))
    # Getters run before a tree mismatch is raised, so a known gap's getters
    # are still checked.
    misses: list[tuple[str, str]] = []
    for g in expect.get("getter", []):
        misses += _assert_getter(stem, cfg, g)
    detail = "; ".join(d for _, d in misses)
    gap = _GETTER_GAPS.get(stem)
    if gap is None:
        assert not misses, f"{stem}: {detail}"
    else:
        failed = {label for label, _ in misses}
        assert failed == gap[0], (
            f"{stem}: listed getter gap {sorted(gap[0])}, but missed {sorted(failed)}: {detail}"
        )
    if mismatch is not None:
        raise mismatch
    if gap is not None:
        raise _GetterGap(f"{stem}: {detail}")


def _validate_error(
    stem: str, expect: dict[str, Any], step_errors: list[Exception | None]
) -> None:
    first = next(((i, e) for i, e in enumerate(step_errors) if e is not None), None)
    assert first is not None, (
        f"{stem}: expected {expect.get('errorCategory')} error but all steps succeeded"
    )
    idx, err = first
    assert not isinstance(err, _HarnessError), f"{stem}: harness wiring error: {err}"
    if "errorAt" in expect:
        assert idx == expect["errorAt"], (
            f"{stem}: error at step {idx}, want {expect['errorAt']} (err={err!r})"
        )
    category = expect["errorCategory"]
    assert category in _CATEGORY_TYPES, f"{stem}: unknown errorCategory {category!r}"
    assert isinstance(err, _CATEGORY_TYPES[category]), (
        f"{stem}: expected {category} ({_CATEGORY_TYPES[category]}), "
        f"got {type(err).__name__}: {err}"
    )
    if category == "TypeError":
        assert _is_type_error(err), (
            f"{stem}: expected a type error, got {type(err).__name__}: {err}"
        )
    if "errorContains" in expect:
        assert expect["errorContains"] in str(err), (
            f"{stem}: message {str(err)!r} lacks substring {expect['errorContains']!r}"
        )


# ─── test parametrization ──────────────────────────────────────────────────────

# Known gaps: scenarios whose expected tree py.hocon does not produce yet. Each
# is a strict xfail limited to the tree comparison (_TreeMismatch): an XPASS
# (the gap closed) fails the run, and so does any other failure — a step error,
# an isResolved mismatch, a getter, a crash. An entry whose scenario is not on
# disk has no effect.
# None are open: the #67 window's resolution layer closed dr31 / dr32
# (xx.hocon#139, resolution-model §8.3).
_KNOWN_GAPS: dict[str, str] = {}

# Scenarios of a spec change merged on xx.hocon main before py's alignment:
# py gives another outcome (a step error, a missing error, another category or
# getter). Each is a strict xfail limited to _PendingMismatch, the outcome
# mismatch the validators report: an XPASS fails the run, and so does a step
# that raised anything but a HOCON error (a crash, a harness wiring error),
# which _check_scenario re-raises as itself before validating.
# None are open: the xx.hocon#167 alignment closed dr54-dr58, dr60 and dr61.
_PENDING_ALIGNMENT: dict[str, str] = {}


class _PendingMismatch(AssertionError):
    """A _PENDING_ALIGNMENT scenario gave another outcome: the only failure
    its xfail accepts."""


# Getter gaps: scenarios where py's typed number reads do not give Lightbend's
# result yet. An entry names exactly the reads that miss and what each gives
# ("<read> <path> -> <error class or value>"): _validate_success raises
# _GetterGap, the only failure the strict xfail accepts, when those reads miss
# that way and no others miss. Fewer misses (the gap closed, fully or in part),
# more, or a listed read that misses another way fail the run, and so does a
# tree mismatch or any other failure. An entry whose scenario is not on disk yet (dr62-dr72 come
# with xx.hocon#172) has no effect: it is neither a pass nor a fail, and it
# becomes a strict xfail once the fixture is published.
_XX171_TRIM = (
    "pending xx.hocon#171: padding <= U+0020 on the getters and decode to float "
    "(coerce_number does not trim)"
)
_XX171_FRACTION = (
    "pending xx.hocon#171: the integer result of a fractional string "
    "(decode to int refuses 1.5; get_int truncates, as Lightbend)"
)
_REFUSED = " -> ConfigError"
# "1.0 ": decode to int trims (py.hocon#86); the getters and decode to float do not.
_PADDED_FLOAT = frozenset(r + _REFUSED for r in ("get_int a", "get_float a", "decode float a"))
# " 1": integer text, which no read trims.
_PADDED_INT = _PADDED_FLOAT | {"decode int a" + _REFUSED}
_GETTER_GAPS: dict[str, tuple[frozenset[str], str]] = {
    "dr63-number-string-trailing-space": (_PADDED_FLOAT, _XX171_TRIM),
    "dr64-number-string-trailing-tab": (_PADDED_FLOAT, _XX171_TRIM),
    "dr65-number-string-leading-space": (_PADDED_INT, _XX171_TRIM),
    "dr66-number-string-trailing-space-int": (_PADDED_INT, _XX171_TRIM),
    "dr72-number-string-fraction": (frozenset({"decode int a" + _REFUSED}), _XX171_FRACTION),
}


class _GetterGap(AssertionError):
    """A _GETTER_GAPS scenario missed exactly its listed reads: the only
    failure its xfail accepts."""


def _params(dr_yaml: Path = _DR_YAML) -> list[Any]:
    if not dr_yaml.is_dir():
        return []
    params: list[Any] = []
    for path in sorted(dr_yaml.glob("*.yaml")):
        stem = path.stem  # e.g. "dr01-basic-fallback"
        marks = []
        if stem in _KNOWN_GAPS:
            marks.append(
                pytest.mark.xfail(strict=True, raises=_TreeMismatch, reason=_KNOWN_GAPS[stem])
            )
        if stem in _PENDING_ALIGNMENT:
            marks.append(
                pytest.mark.xfail(
                    strict=True, raises=_PendingMismatch, reason=_PENDING_ALIGNMENT[stem]
                )
            )
        if stem in _GETTER_GAPS:
            marks.append(
                pytest.mark.xfail(strict=True, raises=_GetterGap, reason=_GETTER_GAPS[stem][1])
            )
        params.append(pytest.param(stem, _load_scenario(path), id=stem, marks=marks))
    return params


_PARAMS = _params()


@fetched.parametrize("stem,scenario", _PARAMS, _ABSENT)
def test_scenario(stem: str, scenario: dict[str, Any]) -> None:
    _check_scenario(stem, scenario)


def _check_scenario(stem: str, scenario: dict[str, Any]) -> None:
    """One scenario's run and verdict. The runner self-checks below call it
    directly: they need no fetched corpus."""
    artifacts, step_errors, final_name = _run_scenario(scenario)
    if stem in _PENDING_ALIGNMENT:
        # Only an outcome mismatch is the accepted gap: a step that raised
        # anything but a HOCON error fails the run as itself.
        for err in step_errors:
            if err is not None and (
                isinstance(err, _HarnessError)
                or not isinstance(err, (ParseError, ResolveError, ConfigError))
            ):
                raise err
        try:
            _validate(stem, scenario, artifacts, step_errors, final_name)
        except (AssertionError, pytest.fail.Exception) as e:
            # a validator's assert, or a getter's "DID NOT RAISE"
            raise _PendingMismatch(str(e)) from e
        return
    _validate(stem, scenario, artifacts, step_errors, final_name)


def _validate(
    stem: str,
    scenario: dict[str, Any],
    artifacts: dict[str, Config],
    step_errors: list[Exception | None],
    final_name: str,
) -> None:
    expect = scenario["expect"]
    unknown = set(expect) - _EXPECT_KEYS
    assert not unknown, f"{stem}: unsupported expect keys {sorted(unknown)}"
    outcome = expect.get("outcome")
    if outcome == "error":
        _validate_error(stem, expect, step_errors)
    elif outcome == "success":
        _validate_success(stem, expect, artifacts, final_name, step_errors)
    else:
        pytest.fail(f"{stem}: unknown expect.outcome {outcome!r}")


def test_corpus_complete() -> None:
    # Guard against a silently-missing corpus producing a green run.
    assert len(_PARAMS) >= 30, "deferred-resolution corpus looks too small — run `make testdata`"


# ─── runner self-checks: unknown keys and getter gaps ──────────────────────────

_NUMBER_SCENARIO = """\
description: a runner self-check

sources:
  receiver:
    parseString: |
      a = {value}

build:
  - {{ op: take, source: receiver, as: r0 }}
  - {{ op: resolve, this: r0, allowUnresolved: false, useSystemEnvironment: false, as: result }}

expect:
  outcome: success
{extra}  getter:
{getters}
"""
_INT_DOUBLE = '    - { path: "a", expectInt: 1 }\n    - { path: "a", expectDouble: 1.0 }'


def _write(
    dir_: Path, stem: str, value: str, getters: str = _INT_DOUBLE, extra: str | None = None
) -> Path:
    # extra defaults to the tree of `a = value` as the YAML json (a resolved
    # success scenario needs a tree expectation; dr62-dr72 have Lightbend's).
    if extra is None:
        extra = f'  json: |\n    {{"a": {value}}}\n'
    path = dir_ / f"{stem}.yaml"
    path.write_text(
        _NUMBER_SCENARIO.format(value=value, getters=getters, extra=extra), encoding="utf-8"
    )
    return path


@pytest.mark.parametrize(
    ("getters", "extra", "match"),
    [
        ('    - { path: "a", expectLong: 1 }', None, "unsupported getter assertion keys"),
        ('    - { path: "a", probe: long, expectError: TypeError }', None, "unsupported probe"),
        ('    - { path: "a", probe: int, expectInt: 1 }', None, "probe goes with expectError"),
        ('    - { path: "a", expectInt: 1, expectDouble: 1.0 }', None, "sets one expect key"),
        (_INT_DOUBLE, "  expectLong: 1\n", "unsupported expect keys"),
    ],
    ids=["getter-key", "probe", "probe-without-error", "two-expects", "expect-key"],
)
def test_unknown_key_fails_the_run(
    tmp_path: Path, getters: str, extra: str | None, match: str
) -> None:
    # A key the runner does not know fails, never skips (the fixture "1" passes
    # every known assertion).
    scenario = _load_scenario(_write(tmp_path, "dr00-x", '"1"', getters, extra))
    with pytest.raises(AssertionError, match=match):
        _check_scenario("dr00-x", scenario)


_GAP = "dr63-number-string-trailing-space"


@pytest.fixture
def _own_expected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The gap self-checks compare the tree with their own in-YAML json, not
    # with the published Lightbend file for the same stem.
    monkeypatch.setattr(sys.modules[__name__], "_DR_EXPECTED", tmp_path / "expected")


def test_getter_gap_without_its_fixture_is_not_collected(tmp_path: Path) -> None:
    # Before xx.hocon#172 is published the listed fixture is absent: it gives no
    # test, so neither a pass nor a strict-xfail XPASS.
    assert _GAP in _GETTER_GAPS
    _write(tmp_path, "dr01-x", '"1"')
    params = _params(tmp_path)
    assert [p.id for p in params] == ["dr01-x"]
    assert not params[0].marks
    assert _params(tmp_path / "absent") == []


@pytest.mark.usefixtures("_own_expected")
def test_getter_gap_with_its_fixture_is_a_typed_gap(tmp_path: Path) -> None:
    # Once the fixture is on disk the entry is a strict xfail that accepts
    # only _GetterGap, which the listed misses raise.
    _write(tmp_path, _GAP, '"1.0 "')
    [param] = _params(tmp_path)
    [mark] = param.marks
    assert mark.name == "xfail"
    assert mark.kwargs == {
        "strict": True, "raises": _GetterGap, "reason": _GETTER_GAPS[_GAP][1]
    }
    with pytest.raises(_GetterGap):
        _check_scenario(_GAP, param.values[1])


@pytest.mark.usefixtures("_own_expected")
@pytest.mark.parametrize(
    ("value", "extra", "match"),
    [
        ('"1.0"', None, "but missed \\[\\]"),
        ('"1.0x"', None, "but missed \\["),
        ('"1.0 "', '  json: |\n    {"a": "x"}\n', "JSON tree mismatch"),
        ('"1.0 " ]', "", "unexpected error at step"),
    ],
    ids=["gap-closed", "more-misses", "tree-mismatch", "step-error"],
)
def test_getter_gap_other_failures_fail_the_run(
    tmp_path: Path, value: str, extra: str | None, match: str
) -> None:
    # Fewer misses than listed (the gap closed), more, a tree mismatch or a
    # step error is not the gap.
    scenario = _load_scenario(_write(tmp_path, _GAP, value, extra=extra))
    with pytest.raises(AssertionError, match=match) as e:
        _check_scenario(_GAP, scenario)
    assert not isinstance(e.value, _GetterGap)


@pytest.mark.usefixtures("_own_expected")
def test_getter_gap_read_missing_another_way_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A listed read that gives a wrong value instead of its listed error.
    monkeypatch.setattr(Config, "get_int", lambda self, path: 2)
    scenario = _load_scenario(_write(tmp_path, _GAP, '"1.0 "'))
    with pytest.raises(AssertionError, match="get_int a -> 2") as e:
        _check_scenario(_GAP, scenario)
    assert not isinstance(e.value, _GetterGap)


# ─── runner self-checks: the tree comparison (fixture conventions' runner contract) ──
# Mirrors ts.hocon's synthetic cases (#272) and go.hocon's (#251): the
# Lightbend file when xx.hocon generated one, else the YAML json; both must
# agree; a resolved scenario with neither fails; a scenario that wants its
# result unresolved is not compared; an unresolved result where a tree is
# expected fails the comparison; the comparison keeps types and keys.

_TREE_SCENARIO = """\
description: a tree-comparison self-check

sources:
  receiver:
    parseString: |
      {hocon}

build:
  - {{ op: take, source: receiver, as: r0 }}
  - {{ op: resolve, this: r0, allowUnresolved: true, useSystemEnvironment: false, as: result }}

expect:
  outcome: success
{extra}"""
_RESOLVED = 'a = "1.0"'
_UNRESOLVED = "a = ${m}"


@pytest.fixture
def _expected_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "expected"
    d.mkdir()
    monkeypatch.setattr(sys.modules[__name__], "_DR_EXPECTED", d)
    return d


def _run_tree_case(
    dir_: Path,
    expected_dir: Path,
    hocon_text: str,
    *,
    json_text: str | None = None,
    is_resolved: bool | None = None,
    lightbend: str | None = None,
    stem: str = "dr99-tree",
) -> None:
    """Write a scenario resolving ``hocon_text`` (with this YAML json and
    isResolved, and this Lightbend -expected.json, each if given) and run it."""
    extra = ""
    if is_resolved is not None:
        extra += f"  isResolved: {str(is_resolved).lower()}\n"
    if json_text is not None:
        extra += f"  json: |\n    {json_text}\n"
    path = dir_ / f"{stem}.yaml"
    path.write_text(_TREE_SCENARIO.format(hocon=hocon_text, extra=extra), encoding="utf-8")
    if lightbend is not None:
        (expected_dir / f"{stem}-expected.json").write_text(lightbend, encoding="utf-8")
    _check_scenario(stem, _load_scenario(path))


def test_lightbend_file_is_found_by_the_whole_stem(tmp_path: Path) -> None:
    (tmp_path / "dr98-a-b-expected.json").write_text("{}", encoding="utf-8")
    assert _lightbend_json(tmp_path, "dr98-a") is None
    assert _lightbend_json(tmp_path, "dr98-a-b") == "{}"


@pytest.mark.parametrize(
    ("hocon_text", "json_text", "is_resolved", "lightbend"),
    [
        (_RESOLVED, None, None, '{"a": "1.0"}'),
        (_RESOLVED, '{"a": "1.0"}', None, None),
        (_RESOLVED, '{"a":"1.0"}', None, '{\n  "a" : "1.0"\n}\n'),
        (_UNRESOLVED, None, None, None),
        (_UNRESOLVED, None, False, None),
        (_UNRESOLVED, None, False, '{"a": "x"}'),
        ("a = 1.0", None, None, '{"a": 1}'),
    ],
    ids=[
        "only-file-matching", "only-yaml-matching", "both-equal-as-values",
        "neither-unresolved", "wants-unresolved", "wants-unresolved-with-a-file",
        "numbers-by-value",
    ],
)
def test_tree_comparison_passes(
    tmp_path: Path,
    _expected_dir: Path,
    hocon_text: str,
    json_text: str | None,
    is_resolved: bool | None,
    lightbend: str | None,
) -> None:
    _run_tree_case(
        tmp_path, _expected_dir, hocon_text,
        json_text=json_text, is_resolved=is_resolved, lightbend=lightbend,
    )


@pytest.mark.parametrize(
    ("hocon_text", "json_text", "is_resolved", "lightbend", "match"),
    [
        (_RESOLVED, None, None, '{"a": "2.0"}', "JSON tree mismatch"),
        (_RESOLVED, '{"a": "2.0"}', None, None, "JSON tree mismatch"),
        (_UNRESOLVED, None, None, '{"a": "x"}', "a tree is expected, but the result is unresolved"),
        (_UNRESOLVED, '{"a": "x"}', None, None, "a tree is expected, but the result is unresolved"),
        # The comparison keeps JSON types and key presence.
        ('a = "1.5"', None, None, '{"a": 1.5}', "JSON tree mismatch"),
        ("a = 1", None, None, '{"a": true}', "JSON tree mismatch"),
        (_RESOLVED, None, None, '{"a": "1.0", "b": null}', "JSON tree mismatch"),
    ],
    ids=[
        "only-file-differing", "only-yaml-differing", "unresolved-with-a-file",
        "unresolved-with-a-yaml-json", "number-for-a-number-string", "bool-for-a-number",
        "null-for-a-missing-key",
    ],
)
def test_tree_comparison_mismatch(
    tmp_path: Path,
    _expected_dir: Path,
    hocon_text: str,
    json_text: str | None,
    is_resolved: bool | None,
    lightbend: str | None,
    match: str,
) -> None:
    # A mismatch is _TreeMismatch, the failure a _KNOWN_GAPS entry accepts.
    with pytest.raises(_TreeMismatch, match=match):
        _run_tree_case(
            tmp_path, _expected_dir, hocon_text,
            json_text=json_text, is_resolved=is_resolved, lightbend=lightbend,
        )


def test_tree_expected_and_isresolved_true_on_an_unresolved_result(
    tmp_path: Path, _expected_dir: Path
) -> None:
    with pytest.raises(AssertionError, match="is_resolved\\(\\) = False, want True"):
        _run_tree_case(
            tmp_path, _expected_dir, _UNRESOLVED, is_resolved=True, lightbend='{"a": "x"}'
        )


@pytest.mark.parametrize(
    ("hocon_text", "json_text", "lightbend", "match"),
    [
        (_RESOLVED, None, None, "nothing checks its tree"),
        (_RESOLVED, '{"a": "1.0"}', '{"a": "1"}', "the fixture disagrees with itself"),
        ('a = "1"', '{"a": "1"}', '{"a": 1}', "the fixture disagrees with itself"),
    ],
    ids=["neither-resolved", "both-differing", "both-a-string-and-a-number"],
)
@pytest.mark.parametrize("listed", ["none", "pending-alignment"])
def test_tree_fixture_fault_is_no_gap(
    tmp_path: Path,
    _expected_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    hocon_text: str,
    json_text: str | None,
    lightbend: str | None,
    match: str,
    listed: str,
) -> None:
    # A fixture fault is not an AssertionError: no _KNOWN_GAPS or _GETTER_GAPS
    # xfail (which accept only their own classes) and no _PENDING_ALIGNMENT
    # entry (which wraps AssertionErrors) can accept it.
    assert not issubclass(_FixtureFault, AssertionError)
    if listed == "pending-alignment":
        monkeypatch.setitem(_PENDING_ALIGNMENT, "dr99-tree", "a stand-in")
    with pytest.raises(_FixtureFault, match=match):
        _run_tree_case(
            tmp_path, _expected_dir, hocon_text, json_text=json_text, lightbend=lightbend
        )


# ─── programmatic companions the YAML schema cannot express (fixture README) ───


def test_dr19_resolve_idempotent_programmatic() -> None:
    """dr19 README note: ``c.resolve().resolve()`` yields a tree equivalent to
    ``c.resolve()`` (E12 §Idempotency) — not expressible in scenario YAML v1."""
    cfg = hocon.parse("a = ${b}\nb = 7\n", resolve_substitutions=False)
    once = cfg.resolve(use_system_environment=False)
    twice = once.resolve(use_system_environment=False)
    assert once.is_resolved() and twice.is_resolved()
    assert json.loads(once._render_json_for_test()) == json.loads(twice._render_json_for_test())


def test_dr29_empty_config_edges_programmatic() -> None:
    """dr29 README note: edges (a) ``empty().resolve()`` → ``{}`` and
    (b) ``empty().with_fallback(c)`` equivalent to ``c`` — YAML covers only
    ``c.with_fallback(empty())``."""
    assert hocon.empty().resolve(use_system_environment=False)._render_json_for_test() == "{}"
    cfg = hocon.parse("a = 1\n", resolve_substitutions=False)
    merged = hocon.empty().with_fallback(cfg).resolve(use_system_environment=False)
    assert json.loads(merged._render_json_for_test()) == {"a": 1}
