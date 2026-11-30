"""Tests for the differential-harness adapter ``tools/hocon_json.py``.

The adapter is what registers py.hocon in xx.hocon's cross-impl differential
driver (``generate/DifferentialDriver.java``, ``IMPLS``). Two things are checked:

1. **Oracle differential** — for every spec-corpus fixture the adapter's success
   output, normalized, equals the Lightbend-generated expected JSON. Because the
   expected files ARE the Lightbend oracle, this is an in-repo differential check
   against the reference implementation for the whole success corpus (run
   in-process for speed; a full ``make differential`` under xx.hocon additionally
   compares error records and env-substitution cases against a live oracle).
2. **CLI contract** — exit 0 + JSON on success, exit 3 + ``__error__`` record on
   parse/resolve error, exit 2 on usage error, and env substitutions resolving
   against the *process* environment (the driver's hermeticity lever).
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import fetched
import pytest

_HERE = Path(__file__).parent
_ADAPTER = _HERE.parent / "tools" / "hocon_json.py"
_TESTDATA = _HERE / "conformance" / "testdata"
_EXPECTED = _TESTDATA / "expected"
_CONF = _TESTDATA / "hocon"

# JVM system-property fixtures (${?java.version} / ${?user.home}) — non-JVM
# parsers cap here exactly as in the conformance harness.
_JVM_SKIP = {"test01", "test03"}


def _load_known_gaps() -> dict[str, str]:
    """Success-side known gaps, declared once in ``known_gaps.py``."""
    path = _HERE / "conformance" / "known_gaps.py"
    spec = importlib.util.spec_from_file_location("known_gaps", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    gaps: dict[str, str] = mod.SUCCESS_KNOWN_GAPS
    return gaps


# Known gaps shared with the conformance harness (strict xfail).
_KNOWN_GAPS = _load_known_gaps()

_ABSENT = fetched.absence(_EXPECTED, _CONF)


def _load_adapter() -> Any:
    spec = importlib.util.spec_from_file_location("hocon_json_adapter", _ADAPTER)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_adapter = _load_adapter()


def _norm(v: Any) -> Any:
    """Canonicalize a JSON value (same rules as the conformance harness:
    key order ignored, numbers by value, null-valued keys dropped)."""
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_norm(x) for x in v]
    if isinstance(v, bool):
        return ("bool", v)
    if isinstance(v, (int, float)):
        return ("num", float(v))
    if v is None:
        return ("null",)
    return ("str", v)


def _spec_fixtures() -> list[tuple[str, Path, Any]]:
    out: list[tuple[str, Path, Any]] = []
    if not _EXPECTED.is_dir():
        return out
    for root, _dirs, files in os.walk(_EXPECTED):
        for f in files:
            if not f.endswith("-expected.json") or f.endswith("-expected-error.json"):
                continue
            rel = Path(root, f).relative_to(_EXPECTED).as_posix()
            base = rel[: -len("-expected.json")]
            # empty-file group stays in: an empty document parses to {} per the
            # corrected S3.1 (xx.hocon E10) and the {} sidecars are normative.
            if base in _JVM_SKIP:
                continue
            conf = _CONF / (base + ".conf")
            if not conf.exists():
                continue
            try:
                exp = json.loads((_EXPECTED / rel).read_text(encoding="utf-8"))
            except Exception:
                continue
            out.append((base, conf, exp))
    out.sort(key=lambda t: t[0])
    return out


_SPEC = _spec_fixtures()


def _spec_params() -> list:
    return [
        pytest.param(
            b,
            c,
            e,
            id=b,
            marks=(
                [pytest.mark.xfail(strict=True, reason=_KNOWN_GAPS[b])]
                if b in _KNOWN_GAPS
                else []
            ),
        )
        for b, c, e in _SPEC
    ]


@fetched.parametrize("base,conf,expected", _spec_params(), _ABSENT)
def test_adapter_matches_oracle(base: str, conf: Path, expected: Any, capsys: Any) -> None:
    """Adapter success output equals the Lightbend expected tree (in-process)."""
    sidecar = conf.with_suffix(".env")
    env_backup = dict(os.environ)
    # Clear ambient env first so the adapter (which reads os.environ by default)
    # sees ONLY the sidecar vars — matching the conformance harness, which passes
    # a fresh sidecar-only dict. Overlaying on top of the ambient env would let a
    # CI-set variable leak into an optional-substitution fixture's resolved tree.
    os.environ.clear()
    if sidecar.exists():
        for line in sidecar.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and "=" in line and not line.startswith("#"):
                k, val = line.split("=", 1)
                os.environ[k] = val
    try:
        code = _adapter.main(["hocon-json", str(conf)])
        out = capsys.readouterr().out
    finally:
        os.environ.clear()
        os.environ.update(env_backup)
    assert code == 0, f"{base}: adapter exited {code} (out={out!r})"
    assert _norm(json.loads(out)) == _norm(expected), base


def test_adapter_corpus_non_empty() -> None:
    assert len(_SPEC) > 100, "spec corpus looks too small — run `make testdata`"


def _run(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_ADAPTER), *args],
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    )


def test_cli_usage_error() -> None:
    r = _run([])
    assert r.returncode == 2
    assert "usage:" in r.stderr


def test_cli_success_exit_zero(tmp_path: Path) -> None:
    # Hermetic .conf (no corpus / env coupling) so this asserts only the
    # exit-0 + valid-JSON CLI contract.
    conf = tmp_path / "ok.conf"
    conf.write_text('a = 1\nb = "two"\n', encoding="utf-8")
    r = _run([str(conf)])
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"a": 1, "b": "two"}


def test_cli_parse_error_record(tmp_path: Path) -> None:
    # A genuinely malformed document (block comments are not HOCON syntax).
    # Note: an *empty* file is NOT an error — it parses to {} per corrected
    # S3.1 (xx.hocon E10) — so the error-record probe needs real bad input.
    err_conf = tmp_path / "malformed.conf"
    err_conf.write_text("/* block comments are not HOCON */\n", encoding="utf-8")
    r = _run([str(err_conf)])
    assert r.returncode == 3
    rec = json.loads(r.stdout)
    assert "__error__" in rec
    assert set(rec["__error__"]) >= {"type", "message", "category"}
    assert rec["__error__"]["category"] == "ParseError"


@pytest.mark.parametrize(
    "text,category",
    [
        ("a = ${b}\nb = ${a}\n", "CycleError"),
        ("a = ${missing}\n", "ResolveError"),
        ("a = [1]\nb = ${a} x\n", "TypeError"),
        ("[1, 2]\n", "TypeError"),
    ],
)
def test_cli_error_record_category(tmp_path: Path, text: str, category: str) -> None:
    # The record carries the error category (xx.hocon resolution-model §0)
    # from tools/error_category.py, which the differential driver compares.
    conf = tmp_path / "err.conf"
    conf.write_text(text, encoding="utf-8")
    r = _run([str(conf)])
    assert r.returncode == 3, r.stdout
    assert json.loads(r.stdout)["__error__"]["category"] == category


def test_cli_error_record_no_category(tmp_path: Path) -> None:
    # An error no category covers (here a missing file) is recorded as null,
    # which agrees with no other engine.
    r = _run([str(tmp_path / "absent.conf")])
    assert r.returncode == 3
    assert json.loads(r.stdout)["__error__"]["category"] is None


def test_cli_empty_file_emits_empty_object(tmp_path: Path) -> None:
    # Corrected S3.1: the adapter emits {} for an empty document, matching the
    # normative ef01-ef06 sidecars in the differential/bench harnesses.
    empty_conf = tmp_path / "empty.conf"
    empty_conf.write_text("", encoding="utf-8")
    r = _run([str(empty_conf)])
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {}


def test_cli_env_resolves_against_process_env(tmp_path: Path) -> None:
    """Adapter reads the process environment (the driver's hermeticity lever) —
    it must NOT hard-code env={}, or the driver's env-substitution cases break."""
    conf = tmp_path / "e.conf"
    conf.write_text('x = ${HOCON_ADAPTER_PROBE}\n', encoding="utf-8")
    r = _run([str(conf)], env={"HOCON_ADAPTER_PROBE": "sentinel"})
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"x": "sentinel"}
