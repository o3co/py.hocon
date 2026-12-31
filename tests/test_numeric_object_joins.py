"""resolution-model §1.3 rule 0: an object next to a list is converted at that
join, also when it holds a substitution, so the next object does not merge into
it. Every value is Lightbend 1.4.10's."""

from __future__ import annotations

import pytest

import hocon


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("[0] {0 = ${v}} {0 = 2}", [0, 1, 2]),
        ("[0] {0 = ${v}} {1 = 2} {0 = 3}", [0, 1, 2, 3]),
        ("[0] {0 = ${?no}} {0 = 2}", [0, 2]),
        ("[0] {0 = {k = ${v}}} {0 = {j = 2}}", [0, {"k": 1}, {"j": 2}]),
        ("{0 = ${v}} [0] {0 = 2}", [1, 0, 2]),
        ("{0 = ${v}} {0 = 2} [0]", [2, 0]),  # two objects side by side merge first
        ("${l} {0 = ${v}} {0 = 2}", [7, 2]),
        # an index key assigned twice: its value is known only when it is resolved
        ("[0] {0 = 1, 0 = ${?no}} {0 = 2}", [0, 1, 2]),
        ("[0] {0 = 1, 0 = ${?no}} {0 = 2} {0 = 3}", [0, 1, 2, 3]),
        ("[0] {0 = 1, 0 = ${?no}} {0 = ${?no}}", [0, 1]),
        ("[0] {0 = 1, 0 = ${?no}} {0 = 2, 0 = ${?no}} {0 = 3} {0 = 4}", [0, 1, 2, 3, 4]),
        ("{0 = 1, 0 = ${?no}} [0] {0 = 2}", [1, 0, 2]),
        ("[0] {0 = 1, 0 = ${?no}} [5] {0 = 2}", [0, 1, 5, 2]),
    ],
)
def test_each_object_is_converted_where_it_meets_the_list(text: str, want: object) -> None:
    assert hocon.parse(f"v = 1\nl = [7]\na = {text}\n").to_object()["a"] == want


@pytest.mark.parametrize(
    "text", ["[0] {k = ${v}} {0 = 2}", "{k = ${v}} [0]", "[0] {0 = 1, 0 = ${?no}} {k = 1}"]
)
def test_without_an_index_key_it_is_a_type_error(text: str) -> None:
    with pytest.raises(hocon.ResolveError):
        hocon.parse(f"v = 1\na = {text}\n")
