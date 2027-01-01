"""The environment lookup of xx.hocon ``docs/resolution-model.md`` §7.2 step 3."""

from __future__ import annotations

from collections.abc import Mapping

from .values import Lst, Scalar, Subst, Val

__all__ = ["from_env"]


def from_env(env: Mapping[str, str], s: Subst) -> Val | None:
    """What ``env`` holds for ``s`` (E17): the full dotted path first, then the
    path as written in an included file."""
    names = [".".join(s.path)]
    if s.prefix_len > 0:
        names.append(".".join(s.path[s.prefix_len :]))
    if s.list_suffix:
        # S13c: NAME_0, NAME_1, … as a list; the first name whose _0 is
        # set wins entirely.
        for base in names:
            if f"{base}_0" not in env:
                continue
            items: list[Val] = []
            i = 0
            while f"{base}_{i}" in env:
                items.append(Scalar(env[f"{base}_{i}"], "string", True))
                i += 1
            return Lst(items, built=True)
        return None
    for name in names:
        value = env.get(name)
        if value is not None:
            return Scalar(value, "string", True)
    return None
