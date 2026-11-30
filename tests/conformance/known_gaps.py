"""Success-side known gaps: corpus fixtures whose Lightbend ``-expected.json``
py.hocon does not produce yet.

Shared by the two harnesses that tree-compare the success corpus
(``test_conformance.py`` and ``test_hocon_json_adapter.py``) so a gap is
declared once. Each entry is a strict xfail: when the gap closes, the XPASS
fails the run and the entry must be removed. An entry whose fixture is not on
disk (an older corpus) has no effect. Must-error gaps live in
``test_error_fixtures.py`` (``_KNOWN_GAPS``). None are open: the #67 window's
resolution layer (xx.hocon docs/resolution-model.md) closed #115, #123, #125
and the resolution-model/ fixtures of #139.

``PENDING_STEP_B`` holds the resolution-model/ cases whose sidecar has
``kind: pending-step-b`` on xx.hocon main before xx.hocon#188 (window step
(b)) merges: the xx.hocon runner contract (docs/fixture-conventions.md
"resolution-model/" → Runner contract) has runners skip them, so both
harnesses skip these. py.hocon implements E23 rule 1 (resolution-model §6.3),
and #188 publishes the case as ``resolution-model/rv121-e23-x5``, an ordinary
case py passes. The entry goes once #188 merges
(``test_conformance.py::test_rv121_before_and_after_xx188`` pins both states).
"""

from __future__ import annotations

SUCCESS_KNOWN_GAPS: dict[str, str] = {}

PENDING_STEP_B: dict[str, str] = {
    "resolution-model/rv121-e23-x5-pending-step-b": (
        "pending E23 window step (b) on xx.hocon main before #188 — see xx.hocon "
        "docs/resolution-model.md §6.3; published as rv121-e23-x5 by #188"
    ),
}
