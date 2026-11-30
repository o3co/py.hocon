r"""A stray top-level ``}`` is a parse error
([py.hocon#83](https://github.com/o3co/py.hocon/issues/83)).

An unbraced root ends at EOF (S3.4). The root's field loop also stops at a
``}``, which has no open brace to match there, and nothing checked that it had
stopped at EOF, so everything after the ``}`` was silently dropped
(``a = 1`` / ``}`` / ``b = 2`` loaded as ``{"a": 1}``). Lightbend rejects the
document: ``unbalanced close brace '}' with no open brace``. A braced root was
already checked for trailing tokens; it stays valid.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import hocon
from hocon import ParseError

MESSAGE = "unbalanced close brace '}' with no open brace"


@pytest.mark.parametrize(
    ("src", "line", "col"),
    [
        ("a = 1\n}\nb = 2\n", 2, 1),
        ("a = [1]}[2]\n", 1, 8),
        ("a = 1}\nb = 2\n", 1, 6),
        ("}\na = 1\n", 1, 1),
        ("}", 1, 1),
        ("a = 1\n}\n", 2, 1),
        ("a { b = 1 }\n}\n", 2, 1),
        ("a = 1, }, b = 2", 1, 8),
        ("# comment\na = 1 // c\n\n  }  \nb = 2", 4, 3),
        ("a = foo}bar\n", 1, 8),
        ("a = ${?x}}\nb = 2\n", 1, 10),
    ],
)
def test_unbraced_root_with_a_stray_close_brace_fails(src: str, line: int, col: int) -> None:
    with pytest.raises(ParseError) as excinfo:
        hocon.parse(src)
    assert str(excinfo.value) == MESSAGE
    assert (excinfo.value.line, excinfo.value.col) == (line, col)


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("{ a = 1 }", {"a": 1}),
        ("{ a = 1 }\n", {"a": 1}),
        ("{\n  a = 1\n  b { c = 2 }\n}\n", {"a": 1, "b": {"c": 2}}),
        ("{}", {}),
        ("{ a = 1 }\n{ b = 2 }", {"a": 1, "b": 2}),
        ("{ a = 1 }\nb = 2", {"a": 1, "b": 2}),
        ("a { b = 1 }\nc = { d = [1, { e = 2 }] }", {"a": {"b": 1}, "c": {"d": [1, {"e": 2}]}}),
        ("a = 1\nb = 2", {"a": 1, "b": 2}),
        ("a = \"}\"\nb = 2", {"a": "}", "b": 2}),
        ('a = """x } y"""\nb = 2', {"a": "x } y", "b": 2}),
        ("x = 1\na = ${x}\n# }\n// }\n", {"x": 1, "a": 1}),
        ("", {}),
    ],
)
def test_balanced_documents_still_load(src: str, expected: dict[str, object]) -> None:
    assert hocon.parse(src).to_object() == expected


def test_braced_root_with_a_stray_close_brace_still_fails() -> None:
    # Already an error before this fix (a different check, a different message).
    with pytest.raises(ParseError, match="after closing brace"):
        hocon.parse("{ a = 1 }\n}\nb = 2")


def test_an_included_file_with_a_stray_close_brace_fails(tmp_path: Path) -> None:
    (tmp_path / "inc.conf").write_text("x = 1\n}\ny = 2\n")
    (tmp_path / "main.conf").write_text('include "inc.conf"\nz = 3\n')
    with pytest.raises(ParseError) as excinfo:
        hocon.parse_file(str(tmp_path / "main.conf"))
    assert str(excinfo.value) == MESSAGE
    assert (excinfo.value.line, excinfo.value.col) == (2, 1)
