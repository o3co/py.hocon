"""tests/fetched.py: a fetched testdata directory that is missing or empty fails
the suite reading it, and never shows up as a skip."""

from __future__ import annotations

import re
from pathlib import Path

import fetched
import pytest

pytest_plugins = ["pytester"]


def test_absence_names_a_missing_or_empty_directory(tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    assert fetched.absence(gone) == f"{gone} is missing: run `make testdata`"

    empty = tmp_path / "empty"
    (empty / "group").mkdir(parents=True)  # a subdirectory is not a fixture
    assert fetched.absence(empty) == f"{empty} is empty: run `make testdata`"

    (empty / "group" / "README.md").write_text("x")
    assert fetched.absence(empty) is None
    assert fetched.absence(empty, pattern="*.conf") == (
        f"{empty} holds no *.conf file: run `make testdata`"
    )
    (empty / "group" / "a.conf").write_text("a = 1")
    assert fetched.absence(empty, pattern="*.conf") is None

    # Every directory is checked; the first that cannot be read is named.
    assert fetched.absence(empty, gone) == f"{gone} is missing: run `make testdata`"


def test_absence_shows_a_path_inside_the_repo_relative_to_it() -> None:
    d = Path(fetched.__file__).parent / "conformance" / "testdata" / "no-such-group"
    shown = "tests/conformance/testdata/no-such-group"
    assert fetched.absence(d) == f"{shown} is missing: run `make testdata`"


def test_require_fails_only_on_an_absence() -> None:
    fetched.require(None)
    with pytest.raises(pytest.fail.Exception, match="x is missing"):
        fetched.require("x is missing: run `make testdata`")


def test_parametrize_with_cases_is_pytest_parametrize() -> None:
    mark = fetched.parametrize("n", [1, 2], None, ids=["one", "two"])
    assert isinstance(mark, pytest.MarkDecorator)
    assert mark.name == "parametrize"
    assert mark.args == ("n", [1, 2])
    assert mark.kwargs == {"ids": ["one", "two"]}


@pytest.mark.parametrize(
    ("cases", "why", "message"),
    [
        ([1], "d is missing: run `make testdata`", "d is missing: run `make testdata`"),
        ([], "d is empty: run `make testdata`", "d is empty: run `make testdata`"),
        ([], None, fetched.NO_CASES),
    ],
    ids=["absent", "absent-and-no-cases", "no-cases"],
)
def test_parametrize_without_cases_fails_the_test(
    cases: list[int], why: str | None, message: str
) -> None:
    @pytest.mark.filterwarnings("ignore")
    def test_x(n: int) -> None:
        """doc"""

    collapsed = fetched.parametrize("n", cases, why)(test_x)
    assert collapsed.__name__ == "test_x"
    assert collapsed.__doc__ == "doc"
    assert [m.name for m in collapsed.pytestmark] == ["filterwarnings"]
    with pytest.raises(pytest.fail.Exception, match=re.escape(message)):
        collapsed()


def test_a_suite_on_an_absent_directory_fails_and_does_not_skip(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        """
        from pathlib import Path

        import fetched

        _ABSENT = fetched.absence(Path("not-fetched"))

        @fetched.parametrize("n", [], _ABSENT)
        def test_fixture(n):
            pass

        class TestGroup:
            @fetched.parametrize("n", [], _ABSENT)
            def test_member(self, n):
                pass
        """
    )
    result = pytester.runpytest("-p", "no:cacheprovider")
    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines(["*not-fetched is missing: run `make testdata`*"])
    result.stdout.no_fnmatch_line("*empty parameter set*")
