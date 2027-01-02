"""The resolver's interface to the rest of the library.

Phase 1, :func:`build_tree`, turns an AST into a model tree that keeps every
assignment (includes expanded). Phase 2, :func:`resolve_tree`, resolves it and
returns public values. Between the two, a tree is opaque to callers: ``Config``
combines trees with :func:`with_fallback_tree` and looks into one only through
:func:`pending_view`, where every value that is not resolved yet is a
:class:`Placeholder`.

The algorithm is xx.hocon ``docs/resolution-model.md``; see the module
docstrings for which section lives where.
"""

from __future__ import annotations

import dataclasses

from ...value import HoconObject, HoconValue
from ..parser.ast import AstNode
from .convert import (
    Placeholder,
    pending_view,
    probe_scalar,
    same_marks,
    to_hocon,
    tree_from_hocon,
    val_contains_placeholders,
)
from .include_loader import IncludeLoader
from .merge import fallback
from .replace import replace
from .structure_builder import StructureBuilder
from .substitution_resolver import SubstitutionResolver
from .types import ResolveOptions
from .values import Obj, freeze, is_resolved

__all__ = [
    "Placeholder",
    "Tree",
    "build_tree",
    "contains_placeholders",
    "partial_root",
    "pending_view",
    "probe_scalar",
    "resolve",
    "resolve_tree",
    "resolve_with_tree",
    "strip_placeholders",
    "tree_from_value",
    "val_contains_placeholders",
    "with_fallback_tree",
]

# An unresolved document, opaque outside this package.
Tree = Obj


def build_tree(ast: AstNode, opts: ResolveOptions) -> Tree:
    """Phase 1: the document's tree, substitutions unresolved, includes
    expanded (each included file is built with its own options)."""
    loader = IncludeLoader(opts)
    loader.on_build = build_tree
    tree = StructureBuilder(loader).build(ast)
    freeze(tree)  # the tree never changes again (§10.2)
    return tree


def resolve_tree(tree: Tree, opts: ResolveOptions) -> HoconValue:
    """Phase 2: the resolved document. Under ``allow_unresolved`` the result
    may hold :class:`Placeholder` values."""
    return to_hocon(SubstitutionResolver(tree, opts).resolve())


def resolve_with_tree(
    receiver: Tree, source: HoconObject, opts: ResolveOptions
) -> tuple[HoconValue, Tree | None]:
    """Phase 2 for ``resolve_with``: the receiver resolved with each
    substitution looked up in ``source`` instead of the receiver. If something
    is left unresolved (``allow_unresolved``), also the tree of the result, in
    which what was found is in place."""
    src = tree_from_hocon(source, copied=True)
    env = opts.env if opts.use_system_environment is not False else None
    replaced = replace(receiver, src, env, for_later=False)
    resolver = SubstitutionResolver(replaced, opts, written=(receiver, src))
    result = to_hocon(resolver.resolve())
    if not val_contains_placeholders(result):
        return result, None
    return result, replace(receiver, src, env, for_later=True)


def resolve(ast: AstNode, opts: ResolveOptions) -> HoconValue:
    """Both phases, as the default ``parse`` does."""
    tree = build_tree(ast, opts)
    return resolve_tree(
        tree, dataclasses.replace(opts, use_system_environment=True, allow_unresolved=False)
    )


def contains_placeholders(tree: Tree) -> bool:
    """Whether the tree still needs resolving."""
    return not is_resolved(tree)


def with_fallback_tree(receiver: Tree, fallback_tree: Tree) -> Tree:
    """§8.3 ``withFallback``: the receiver's root on top of the fallback's, by
    the §2.1 rules, with the receiver's keys first at every merged level."""
    merged = fallback([receiver], [fallback_tree], synth=False, receiver_first=True)
    top = merged[0]
    assert len(merged) == 1 and isinstance(top, Obj)
    freeze(top)
    return top


def tree_from_value(value: HoconObject) -> Tree:
    """A resolved object as a tree (for ``with_fallback``)."""
    return tree_from_hocon(value)


def partial_root(tree: Tree) -> HoconObject:
    """The resolved part of an unresolved tree: :func:`pending_view` without
    its placeholders (an object keeps its resolved fields)."""
    return strip_placeholders(pending_view(tree))[0]


def strip_placeholders(v: HoconObject) -> tuple[HoconObject, bool]:
    """``v`` without its unresolved values, and whether it had any. An object
    keeps its resolved fields; any other value holding a placeholder anywhere
    is dropped whole."""
    fields: dict[str, HoconValue] = {}
    had = False
    for k, val in v.fields.items():
        if isinstance(val, HoconObject):
            inner, inner_had = strip_placeholders(val)
            had = had or inner_had
            fields[k] = inner
        elif val_contains_placeholders(val):
            had = True
        else:
            fields[k] = val
    return same_marks(v, HoconObject(fields)), had
