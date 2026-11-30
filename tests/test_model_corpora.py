"""xx.hocon's model corpora (``testdata/model-corpora/``, fetched by ``make
testdata`` into ``tests/conformance/testdata/model-corpora/``): every record of
every shard of both sets, in strict and allow_unresolved mode, compared with
the reference model's outcome as each set's README says.

A record is one JSON line: a HOCON document and the model's outcome per mode
(``outcome``; an error's ``category``; the strict ``value``, keys in order;
under allowUnresolved ``isResolved``, ``getters``, ``keptForm`` and
``keptWeight``). ``lbStatus`` (sibling set only) is metadata, never compared.
A field the runner does not know, or a category outside the corpora's list,
fails the record. py.hocon's vocabulary (its error classes, its model values)
is mapped to the corpora's here, at the boundary.

Known gaps (``_KNOWN_GAPS``, by record name) are strict xfails limited to
:class:`_CorpusGap`: a listed record must fail with exactly the checks its
entry lists, each with its kind. Any other failure, fewer failures, or a pass
fails the run. None are open: py.hocon gives the model's outcome on every
record.

xx.hocon#188 (window step (b), E23 rule 1) changes the expected outcome of
496 sibling-set records. py.hocon implements rule 1 before #188 merges, so
each of them is pinned in both forms, by a digest of its compared fields
(``model_corpora_step_b.json``): in its #188 form it must pass; in its
pre-#188 form it is a typed gap, "pre-step-(b) record (xx#188 not merged)",
that must fail with exactly the listed checks (a pass fails the run); any
other digest fails the run. The pins go once #188 merges.
"""

from __future__ import annotations

import faulthandler
import hashlib
import json
import re
import signal
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import fetched
import pytest

import hocon
from hocon import Config
from hocon._internal.resolver.limits import Limits
from hocon._internal.resolver.substitution_resolver import SubstitutionResolver
from hocon._internal.resolver.values import (
    Concat,
    Lst,
    Obj,
    Partial,
    Scalar,
    Subst,
    Unresolved,
    Val,
)
from hocon.errors import (
    ConfigError,
    NotResolvedError,
    ParseError,
    ResolutionLimitError,
    ResolveError,
)
from hocon.value import HoconArray, HoconObject, HoconScalar, HoconValue

_ROOT = Path(__file__).parent / "conformance" / "testdata" / "model-corpora"

# A set's record fields: ``lbStatus`` (sibling set only) is metadata.
_RECORD_FIELDS: dict[str, tuple[str, ...]] = {
    "sibling-set": ("name", "family", "document", "lbStatus", "strict", "allowUnresolved"),
    "concat-join-set": ("name", "family", "document", "strict", "allowUnresolved"),
}

# The corpora's error categories (resolution-model §0). Any other fails.
_CATEGORIES = frozenset(
    {"parse", "ResolveError", "CycleError", "NotResolved", "TypeError", "ResolutionLimit"}
)

_MODES = ("strict", "allowUnresolved")

# Per record and mode: a resolve that runs longer is stopped (where the OS
# has an interval timer) and fails the record.
_BUDGET_S = 5.0

# ── known gaps ────────────────────────────────────────────────────────────────
# record name -> (the failed checks, each "<check>: <kind>", and the reason).
# A check is "<mode> outcome" / "<mode> category" / "strict value" /
# "allowUnresolved isResolved" / "allowUnresolved getter <path>" /
# "allowUnresolved keptForm" / "allowUnresolved keptWeight" / "<mode> time";
# a kind is threw / no-error / wrong-error / wrong-value / timed-out.
_KNOWN_GAPS: dict[str, tuple[tuple[str, ...], str]] = {}


class _CorpusGap(Exception):
    """A listed record failed with exactly its listed checks: the only failure
    its strict xfail accepts."""


# ── window step (b): xx.hocon#188 not merged yet ─────────────────────────────
# record name -> its digest before #188 ("pre"), its digest on #188 ("post"),
# and the checks the pre-#188 form fails ("preFails", as _KNOWN_GAPS lists
# them). Removed, with the file, once xx.hocon#188 merges.
_STEP_B_FILE = Path(__file__).parent / "model_corpora_step_b.json"
_STEP_B: dict[str, dict[str, Any]] = json.loads(_STEP_B_FILE.read_text(encoding="utf-8"))[
    "records"
]
_PRE_STEP_B = "pre-step-(b) record (xx#188 not merged)"


class _PreStepBRecord(Exception):
    """A record in its pre-#188 form failed with exactly its listed checks:
    the only failure its strict xfail accepts."""


def _digest(r: dict[str, Any]) -> str:
    """A record's compared fields (every field but ``lbStatus``), keys in
    their order, as a sha256."""
    fields = [r[k] for k in ("name", "family", "document", "strict", "allowUnresolved")]
    text = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _step_b_form(r: dict[str, Any]) -> str | None:
    """``"pre"`` or ``"post"`` for a record xx.hocon#188 changes, by its
    digest; ``"other"`` when the digest is neither; None for any other record."""
    pin = _STEP_B.get(r["name"])
    if pin is None:
        return None
    d = _digest(r)
    return "pre" if d == pin["pre"] else "post" if d == pin["post"] else "other"


# ── reading the sets ──────────────────────────────────────────────────────────


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def _show(v: Any) -> str:
    """JSON text, keys in their order: two values are equal when this is."""
    return json.dumps(v, ensure_ascii=False)


def _clip(s: str, n: int = 400) -> str:
    return s if len(s) <= n else s[:n] + "…"


def _mode_problems(mode: str, o: Any) -> list[str]:
    if not isinstance(o, dict):
        return [f"{mode} is not an object"]
    if o.get("outcome") == "error":
        if set(o) != {"outcome", "category"}:
            return [f"{mode}: an error has fields {list(o)}, not outcome and category"]
        c = o["category"]
        return (
            [] if isinstance(c, str) and c in _CATEGORIES else [f"{mode}: unknown category {c!r}"]
        )
    if o.get("outcome") != "value":
        return [f"{mode}: unknown outcome {o.get('outcome')!r}"]
    if mode == "strict":
        if set(o) != {"outcome", "value"}:
            return [f"strict: a value has fields {list(o)}, not outcome and value"]
        return []
    want = {"outcome", "isResolved", "getters", "keptForm", "keptWeight"}
    if set(o) != want:
        return [f"allowUnresolved: a value has fields {list(o)}, not {sorted(want)}"]
    problems = []
    if not isinstance(o["isResolved"], bool):
        problems.append("allowUnresolved: isResolved is not a boolean")
    if type(o["keptWeight"]) is not int:
        problems.append("allowUnresolved: keptWeight is not an integer")
    if not isinstance(o["getters"], dict):
        return [*problems, "allowUnresolved: getters is not an object"]
    for p, g in o["getters"].items():
        ok = (
            isinstance(g, dict)
            and len(g) == 1
            and (
                "value" in g
                or g.get("error") in ("TypeError", "NotResolved")
                or g.get("missing") is True
            )
        )
        if not ok:
            problems.append(
                f"allowUnresolved: getter {p} is {_show(g)}, not {{value}}, "
                "{error: TypeError | NotResolved} or {missing: true}"
            )
    return problems


def _record_problems(set_name: str, family: str, r: Any) -> list[str]:
    if not isinstance(r, dict):
        return ["not a JSON object"]
    fields = _RECORD_FIELDS[set_name]
    problems = [f"unknown field {k!r}" for k in r if k not in fields]
    problems += [f"missing field {k!r}" for k in fields if k not in r]
    if not isinstance(r.get("name"), str):
        problems.append("name is not a string")
    if not isinstance(r.get("document"), str):
        problems.append("document is not a string")
    if r.get("family") != family:
        problems.append(f"family {r.get('family')!r} is not its shard's ({family})")
    for mode in _MODES:
        if mode in r:
            problems += _mode_problems(mode, r[mode])
    return problems


def _set_shards(d: Path) -> list[Path]:
    """A set's shards, sorted: a missing or empty set, or a set short of the
    families its README names, raises."""
    why = fetched.absence(d, pattern="*.jsonl")
    if why is not None:
        raise FileNotFoundError(why)
    shards = sorted(d.glob("*.jsonl"))
    m = re.search(r"\((\d+) families:", (d / "README.md").read_text(encoding="utf-8"))
    if m is None:
        raise ValueError(f"{d}/README.md does not say how many families the set has")
    if int(m[1]) != len(shards):
        raise ValueError(
            f"{d}: its README says {m[1]} families, the directory has {len(shards)} shards "
            f"({', '.join(s.name for s in shards)})"
        )
    return shards


def _shard_records(set_name: str, shard: Path) -> list[dict[str, Any]]:
    """A shard's records: an empty shard or a record with any problem raises,
    naming the record."""
    family = shard.name[: -len(".jsonl")]
    lines = shard.read_text(encoding="utf-8").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise ValueError(f"{set_name}/{shard.name} is empty")
    out = []
    for i, line in enumerate(lines, 1):
        at = f"{set_name}/{shard.name} line {i}"
        try:
            r = json.loads(line, object_pairs_hook=_no_duplicates)
        except ValueError as e:
            raise ValueError(f"{at}: not JSON: {e}") from None
        if isinstance(r, dict) and isinstance(r.get("name"), str):
            at += f" ({r['name']})"
        problems = _record_problems(set_name, family, r)
        if problems:
            raise ValueError(f"{at}: {'; '.join(problems)}")
        out.append(r)
    return out


def _corpus() -> Iterator[tuple[str, dict[str, Any]]]:
    why = fetched.absence(_ROOT)
    if why is not None:
        raise FileNotFoundError(why)
    dirs = sorted(p.name for p in _ROOT.iterdir() if p.is_dir())
    if dirs != sorted(_RECORD_FIELDS):
        raise ValueError(f"{_ROOT} holds {dirs}, not the sets {sorted(_RECORD_FIELDS)}")
    for set_name in _RECORD_FIELDS:
        for shard in _set_shards(_ROOT / set_name):
            for r in _shard_records(set_name, shard):
                yield f"{set_name}/{shard.name}", r


# ── py.hocon at the boundary ─────────────────────────────────────────────────


def _scalar(raw: str, value_type: str) -> Any:
    """A scalar as the corpora write it: a number, a boolean, null or a string."""
    if value_type == "number":
        return int(raw) if re.fullmatch(r"-?\d+", raw) else float(raw)
    if value_type == "boolean":
        return raw == "true"
    if value_type == "null":
        return None
    return raw


def _public(v: HoconValue) -> Any:
    """A public value as JSON, keys in order (the strict ``value``)."""
    if isinstance(v, HoconScalar):
        return _scalar(v.raw, v.value_type)
    if isinstance(v, HoconArray):
        return [_public(x) for x in v.items]
    assert isinstance(v, HoconObject)
    return {k: _public(x) for k, x in v.fields.items()}


def _kept_form(v: Val) -> Any:
    """py.hocon's kept form of a model value in the corpora's encoding (README
    "keptForm"; the model's ``canonical()``): a field keeping several entries
    is ``$stack``, a merge stack kept as a value of its own ``$merge``, a
    substitution kept unresolved ``$subst``, a kept concatenation (its pieces,
    not joined) ``$concat``; a key starting with ``$`` gets one more."""
    if isinstance(v, Scalar):
        return _scalar(v.raw, v.value_type)
    if isinstance(v, Lst):
        return [_kept_form(x) for x in v.items]
    if isinstance(v, Obj):
        return {
            ("$" + k if k.startswith("$") else k): _kept_form(s.stack[0])
            if len(s.stack) == 1
            else {"$stack": [_kept_form(x) for x in s.stack]}
            for k, s in v.fields.items()
        }
    if isinstance(v, Partial):
        return {"$merge": [_kept_form(x) for x in v.stack]}
    if isinstance(v, Subst):
        return {"$subst": "${" + ("?" if v.optional else "") + ".".join(v.path) + "}"}
    if isinstance(v, Unresolved):
        if v.stack is not None:
            return {"$merge": [_kept_form(x) for x in v.stack]}
        if v.pieces is not None:
            return {"$concat": [_kept_form(x) for x in v.pieces]}
        if v.value is not None:
            return _kept_form(v.value)
    if isinstance(v, Concat):
        return {"$concat": [_kept_form(x) for x in v.pieces]}
    return {"$other": type(v).__name__}


def _category(e: BaseException) -> str | None:
    """A py.hocon error as a corpora category, or None when it is none of them.
    py raises an undefined substitution, a cycle and a concatenation of
    mismatched kinds (Lightbend's WrongType) all as a ResolveError."""
    msg = str(e)
    if isinstance(e, ParseError):
        return "parse"
    if isinstance(e, ResolutionLimitError):
        return "ResolutionLimit"
    if isinstance(e, NotResolvedError):
        return "NotResolved"
    # Matched from the start: the rest of the message holds the document's
    # own keys (the documents are resolved with no origin description).
    if isinstance(e, ResolveError):
        if msg.startswith("circular substitution: ${"):
            return "CycleError"
        if msg.startswith("could not resolve substitution: ${"):
            return "ResolveError"
        if msg.startswith("cannot concatenate "):
            return "TypeError"
    return None


def _getter(cfg: Config, path: str) -> Any:
    """The getter probe (docs/fixture-conventions.md "Getter assertions"),
    string getter first."""
    try:
        s = cfg.get_string(path)
    except NotResolvedError:
        return {"error": "NotResolved"}
    except ConfigError as e:
        if str(e).startswith("path not found"):
            return {"missing": True}
        if str(e).startswith("expected scalar at "):  # Lightbend's WrongType
            return {"error": "TypeError"}
        raise
    # The scalar get_string read, with its type, read the way it reads it
    # (on an unresolved result, through the getters' probe).
    node = cfg._require_scalar(path)
    assert node.raw == s, f"get_string read {s!r}, the scalar there is {node.raw!r}"
    return {"value": _scalar(node.raw, node.value_type)}


def _resolve(document: str, allow_unresolved: bool) -> tuple[Config, Any, int | None]:
    """The document resolved in one mode, the system environment off: the
    public result and, under allowUnresolved, the kept form and weight of the
    resolver's own result (before conversion to public values), from the same
    frozen tree with the options Config.resolve uses."""
    parsed = hocon.parse(document, resolve_substitutions=False)
    cfg = parsed.resolve(allow_unresolved=allow_unresolved, use_system_environment=False)
    if not allow_unresolved:
        return cfg, None, None
    tree = parsed._res_obj_root
    assert tree is not None, "a document parsed unresolved has no tree"
    resolver = SubstitutionResolver(tree, parsed._effective_resolve_opts(True, False))
    root = resolver.resolve()
    limits: Limits = resolver.limits
    return cfg, _kept_form(root), limits._written_weight(root)  # the §10.3 weigher


def _mode_failures(mode: str, want: dict[str, Any], document: str) -> list[tuple[str, str]]:
    """The failed checks of one mode, each (check: kind, detail)."""
    failures: list[tuple[str, str]] = []

    def fail(check: str, kind: str, detail: str) -> None:
        failures.append((f"{mode} {check}: {kind}", detail))

    try:
        cfg, kept, weight = _resolve(document, mode == "allowUnresolved")
    except (ParseError, ResolveError, ConfigError) as e:
        got = _category(e)
        if want["outcome"] == "value":
            fail("outcome", "threw", f"want a value, got {got} ({_clip(repr(e))})")
        elif got != want["category"]:
            fail(
                "category", "wrong-error", f"want {want['category']}, got {got} ({_clip(repr(e))})"
            )
        return failures
    if want["outcome"] == "error":
        fail("outcome", "no-error", f"want {want['category']}, got a value")
        return failures

    def compare(check: str, w: Any, read: Any) -> None:
        try:
            g = read()
        except Exception as e:
            fail(check, "threw", f"want {_clip(_show(w))}, got {_clip(repr(e))}")
            return
        if _show(g) != _show(w):
            fail(check, "wrong-value", f"want {_clip(_show(w))}, got {_clip(_show(g))}")

    if mode == "strict":
        compare("value", want["value"], lambda: _public(cfg.get_value("")))  # type: ignore[arg-type]
        return failures
    compare("isResolved", want["isResolved"], cfg.is_resolved)
    for p, g in want["getters"].items():
        compare(f"getter {p}", g, lambda p=p: _getter(cfg, p))
    compare("keptForm", want["keptForm"], lambda: kept)
    compare("keptWeight", want["keptWeight"], lambda: weight)
    return failures


class _Timeout(BaseException):
    """Raised by the interval timer into a mode that runs past its budget (a
    BaseException, so no ``except Exception`` in the library swallows it)."""


def _on_alarm(signum: int, frame: Any) -> None:
    raise _Timeout


_CAN_STOP = hasattr(signal, "setitimer")


def _record_failures(record: dict[str, Any], budget: float = _BUDGET_S) -> list[tuple[str, str]]:
    """The failed checks of a record, both modes. A mode past ``budget`` fails:
    where the OS has an interval timer (not Windows) it is stopped and the
    record fails; elsewhere a mode that ends late fails, and one still running
    at 4 × ``budget`` ends the whole run (faulthandler, with its traceback),
    so it never hangs."""
    out: list[tuple[str, str]] = []
    for mode in _MODES:
        stop = _CAN_STOP and threading.current_thread() is threading.main_thread()
        if stop:
            old = signal.signal(signal.SIGALRM, _on_alarm)
        start = time.monotonic()
        try:
            # Armed inside the try: an expiry at any point is a timed-out
            # failure, and the handler is always restored.
            if stop:
                signal.setitimer(signal.ITIMER_REAL, budget)
            else:
                faulthandler.dump_traceback_later(4 * budget, exit=True)
            failures = _mode_failures(mode, record[mode], record["document"])
        except _Timeout:
            failures = [(f"{mode} time: timed-out", f"stopped after {budget} s")]
        finally:
            if stop:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, old)
            else:
                faulthandler.cancel_dump_traceback_later()
        if time.monotonic() - start > budget and not any(
            f.endswith("timed-out") for f, _ in failures
        ):
            failures = [(f"{mode} time: timed-out", f"took over {budget} s")]
        out += failures
    return out


def _verdict(name: str, failures: list[tuple[str, str]], form: str | None = None) -> None:
    """Pass, raise _CorpusGap (a listed record failing exactly as listed) or
    _PreStepBRecord (a record in its pre-#188 form failing exactly as its
    pin lists), or fail with what differs. ``form`` is the record's
    :func:`_step_b_form`."""
    got = [f"{c} ({d})" for c, d in failures]
    if form == "other":
        pytest.fail(f"{name}: its digest is neither its pre-#188 nor its xx.hocon#188 form")
    exc: type[Exception] = _CorpusGap
    gap = _KNOWN_GAPS.get(name)
    if form == "pre":
        gap, exc = (tuple(_STEP_B[name]["preFails"]), _PRE_STEP_B), _PreStepBRecord
    if gap is None:
        assert not failures, f"{name}: failed checks:\n  " + "\n  ".join(got)
        return
    want, reason = gap
    have = Counter(c for c, _ in failures)
    listed = Counter(want)
    assert failures, f"{name}: listed as a known gap but passes — remove the entry ({reason})"
    assert have == listed, (
        f"{name}: known gap differs from its entry ({reason})\n"
        + "".join(f"  not listed: {c}\n" for c in sorted((have - listed).elements()))
        + "".join(
            f"  listed but no longer fails — remove it: {c}\n"
            for c in sorted((listed - have).elements())
        )
    )
    raise exc(f"{name}: " + "; ".join(got))


# ── the corpus ────────────────────────────────────────────────────────────────

# Read once, at collection. A missing or empty set, or a malformed record, is
# not a collection error (a leg that deselects the corpus still collects this
# module): test_model_corpus_record is then collected once, without records,
# and fails naming what is wrong. A missing fetch never passes and never skips.
_CORPUS_ERROR: str | None = None
try:
    _RECORDS = list(_corpus())
except (OSError, ValueError) as e:
    _RECORDS, _CORPUS_ERROR = [], str(e)

# The marker the CI legs that do not run the corpus deselect (`-m "not
# model_corpora"`): .github/workflows/test.yml runs it in one leg.
_CORPUS = pytest.mark.model_corpora


def _params() -> Iterator[Any]:
    for where, r in _RECORDS:
        marks = []
        if r["name"] in _KNOWN_GAPS:
            marks.append(
                pytest.mark.xfail(strict=True, raises=_CorpusGap, reason=_KNOWN_GAPS[r["name"]][1])
            )
        if _step_b_form(r) == "pre":
            marks.append(pytest.mark.xfail(strict=True, raises=_PreStepBRecord, reason=_PRE_STEP_B))
        yield pytest.param(r, id=f"{where}:{r['name']}", marks=marks)


@_CORPUS
def test_record_names_are_unique_and_every_gap_names_one() -> None:
    names = Counter(r["name"] for _, r in _RECORDS)
    assert [n for n, c in names.items() if c > 1] == []
    assert sorted(set(_KNOWN_GAPS) - set(names)) == [], "known gaps naming no published record"


@_CORPUS
def test_step_b_pins_name_published_records_all_in_one_form() -> None:
    # Every pinned record is published, and all are in the same form: the
    # fetched corpus is xx.hocon main either before #188 or after it.
    fetched.require(_CORPUS_ERROR)
    forms = Counter(_step_b_form(r) for _, r in _RECORDS)
    del forms[None]
    assert sum(forms.values()) == len(_STEP_B), "pinned records missing from the corpus"
    assert list(forms) in (["pre"], ["post"]), f"step-(b) records by form: {dict(forms)}"


@_CORPUS
@fetched.parametrize("record", list(_params()), _CORPUS_ERROR)
def test_model_corpus_record(record: dict[str, Any]) -> None:
    _verdict(record["name"], _record_failures(record), _step_b_form(record))


# ── the runner's guards, on synthetic sets ────────────────────────────────────


def _rec(**fields: Any) -> dict[str, Any]:
    r: dict[str, Any] = {
        "name": "f_0001",
        "family": "f",
        "document": "a = 1\n",
        "strict": {"outcome": "value", "value": {"a": 1}},
        "allowUnresolved": {
            "outcome": "value",
            "isResolved": True,
            "getters": {"a": {"value": 1}},
            "keptForm": {"a": 1},
            "keptWeight": 2,
        },
    }
    r.update(fields)
    return r


def test_guard_missing_empty_or_short_set(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="is missing"):
        _set_shards(tmp_path / "absent")
    (tmp_path / "README.md").write_text("(2 families: f, g)\n")
    with pytest.raises(FileNotFoundError, match=r"holds no \*\.jsonl file"):
        _set_shards(tmp_path)
    (tmp_path / "f.jsonl").write_text(json.dumps(_rec()) + "\n")
    with pytest.raises(ValueError, match="README says 2 families, the directory has 1 shards"):
        _set_shards(tmp_path)
    (tmp_path / "README.md").write_text("(1 families: f)\n")
    assert _set_shards(tmp_path) == [tmp_path / "f.jsonl"]
    (tmp_path / "f.jsonl").write_text("")
    with pytest.raises(ValueError, match="is empty"):
        _shard_records("concat-join-set", tmp_path / "f.jsonl")


def test_guard_unknown_field_category_or_family(tmp_path: Path) -> None:
    assert _record_problems("concat-join-set", "f", _rec()) == []
    assert _record_problems("concat-join-set", "f", _rec(extra=1)) == ["unknown field 'extra'"]
    assert _record_problems("concat-join-set", "f", _rec(lbStatus={})) == [
        "unknown field 'lbStatus'"
    ]
    assert _record_problems(
        "concat-join-set", "f", _rec(strict={"outcome": "error", "category": "Other"})
    ) == ["strict: unknown category 'Other'"]
    assert _record_problems("concat-join-set", "g", _rec()) == ["family 'f' is not its shard's (g)"]
    (tmp_path / "f.jsonl").write_text(
        json.dumps(_rec()) + "\n" + json.dumps(_rec(name="f_0002", extra=1)) + "\n"
    )
    with pytest.raises(ValueError, match=r"f.jsonl line 2 \(f_0002\): unknown field 'extra'"):
        _shard_records("concat-join-set", tmp_path / "f.jsonl")


def test_guard_typed_checks_key_order_and_gaps() -> None:
    assert _record_failures(_rec()) == []
    off = _rec(document="b = 2\na = 1\n", strict={"outcome": "value", "value": {"a": 1, "b": 2}})
    assert [c for c, _ in _record_failures(off)] == [
        "strict value: wrong-value",  # key order is compared
        "allowUnresolved keptForm: wrong-value",
        "allowUnresolved keptWeight: wrong-value",
    ]
    keys = _rec(document='b = 1\n"1" = 2\n"0" = 3\n')
    assert 'got {"b": 1, "1": 2, "0": 3}' in _record_failures(keys)[0][1]
    err = _rec(document="a = ${b}\n")
    assert [c for c, _ in _record_failures(err)] == [
        "strict outcome: threw",
        "allowUnresolved isResolved: wrong-value",
        "allowUnresolved getter a: wrong-value",
        "allowUnresolved keptForm: wrong-value",
    ]
    _KNOWN_GAPS["f_0001"] = (("strict value: wrong-value",), "synthetic")
    try:
        with pytest.raises(AssertionError, match="listed as a known gap but passes"):
            _verdict("f_0001", _record_failures(_rec()))
        with pytest.raises(_CorpusGap):
            _verdict("f_0001", _record_failures(off)[:1])
        with pytest.raises(AssertionError, match="not listed: allowUnresolved keptForm"):
            _verdict("f_0001", _record_failures(off))
    finally:
        del _KNOWN_GAPS["f_0001"]


def test_guard_step_b_forms() -> None:
    # A pinned record passes in its #188 form, is a typed gap in its pre-#188
    # form only when it fails exactly as pinned, and fails on any other digest.
    post = _rec()
    pre = _rec(strict={"outcome": "value", "value": {"a": 2}})
    _STEP_B["f_0001"] = {
        "pre": _digest(pre),
        "post": _digest(post),
        "preFails": ["strict value: wrong-value"],
    }
    try:
        assert (_step_b_form(post), _step_b_form(pre)) == ("post", "pre")
        _verdict("f_0001", _record_failures(post), "post")
        with pytest.raises(_PreStepBRecord):
            _verdict("f_0001", _record_failures(pre), "pre")
        with pytest.raises(AssertionError, match="listed as a known gap but passes"):
            _verdict("f_0001", _record_failures(post), "pre")
        other = _rec(document="a = 1\n\n")
        assert _step_b_form(other) == "other"
        with pytest.raises(pytest.fail.Exception, match="neither its pre-#188 nor"):
            _verdict("f_0001", _record_failures(other), "other")
        assert _step_b_form(_rec(lbStatus={"strict": "x"})) == "post"  # lbStatus is not compared
    finally:
        del _STEP_B["f_0001"]


@pytest.mark.skipif(not _CAN_STOP or sys.platform == "win32", reason="no interval timer")
def test_guard_time_budget() -> None:
    long = "\n".join(f"k{i} = ${{?k{i + 1}}} [{i}]" for i in range(20_000))
    assert [c for c, _ in _record_failures(_rec(document=long), budget=0.001)] == [
        "strict time: timed-out",
        "allowUnresolved time: timed-out",
    ]
