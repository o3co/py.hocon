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
"""

from __future__ import annotations

SUCCESS_KNOWN_GAPS: dict[str, str] = {}
