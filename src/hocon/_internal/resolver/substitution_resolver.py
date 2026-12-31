"""Pass 2: replaces substitution and concat placeholders with resolved values.

Mirrors ts.hocon ``src/internal/resolver/substitution-resolver.ts``. The
self-reference detection (owner gate + path walk), delayed object merge, S14c.2
original-path fallback, and S13c env-var-list expansion are ported line-for-line;
see the inline S-references for the governing spec items.
"""

from __future__ import annotations

import weakref
from collections.abc import Iterator
from typing import cast

from ...errors import ResolveError
from ...numeric_array import numeric_object_to_array
from ...value import HoconArray, HoconObject, HoconScalar, HoconValue
from .fold_self_ref import contains_subst_by_path, string_segments_to_key
from .types import (
    ConcatPlaceholder,
    ResObj,
    ResolveOptions,
    ResolverValue,
    SubstPlaceholder,
    is_concat,
    is_res_obj,
    is_subst,
    separator_values,
)
from .utils import (
    deep_merge_hocon_values,
    lookup_path,
    lookup_res_obj,
    segments_to_key,
)

__all__ = ["SubstitutionResolver"]

# (in-progress set, S13a.12 prefix-prior guard set, truncated field path,
# concatenations mid-iteration by identity, scope by identity); see the prior
# re-entry guard in SubstitutionResolver._resolve_subst.
_PriorState = tuple[frozenset[str], frozenset[str], tuple[str, ...], frozenset[int], int]

# Substitutions the resolver may still resolve once the prior re-entry guard
# has cut a cycle. A cut stops one lap of a cycle, but a cycle that branches
# can be cut over and over while its laps multiply: inputs that failed in
# milliseconds before the guard (the recursion limit) ran for minutes after
# it. Only inputs that have been cut are counted, so an acyclic config, however
# large, is never limited. Interim, like the guard (o3co/xx.hocon#67 / #125).
_SUBST_CALLS_AFTER_CUT = 100_000


# Value nodes the resolver may cache per node of the document, once the prior
# re-entry guard has cut a cycle (rs.hocon#199 counterpart). The guard stops
# every cycle, but a cycle through nested objects can still nest its value
# exponentially before it does, and every resolved field is cached with each
# of its object descendants: a 7-line input spent 16 s in that walk and built a
# 1.8 MB value. The budget applies only after a cut, so an acyclic config
# (`a2 = {x = ${a1}, y = ${a1}}`, …, or a deeply nested one) is never charged.
# A cut can also happen on a config that loads (a re-entry the guard refuses
# whose result is then not used), so the budget is sized far above anything
# such a config was measured to reach. The charge matches rs (each cache entry
# costs the nodes of its value). Interim, like the guard (o3co/xx.hocon#67 /
# #125).
_VALUE_NODES_PER_SOURCE_NODE = 10_000
# Upper bound on that budget, whatever the document's size: a 10,000-element
# array or many saved priors inflated the node count until a 20 KB input could
# spend 1–3 GB before failing. Matches rs and go.
_VALUE_BUDGET_CAP = 2_000_000


# Work that resolving saved previous values may take in one resolution. An
# object merged over another one, where either holds a substitution, keeps the
# lower one as a saved value, which holds saved values of its own, so the ways
# to reach them can double with every level of nesting. Each field and each
# list element counts one, a field once more for every 16 levels it is deep; a
# concatenation and a cached object count one for every four parts. A 1.14.x
# limit only: later versions keep every assignment instead of saved values.
_SAVED_WORK_CAP = 5_000_000


def _node_weight(v: HoconValue) -> int:
    """Weight of one resolved node for the value budget: 1, plus one per 16
    bytes of scalar text or of object key text (a string or key that doubles on
    every lap grows without adding nodes). Matches rs."""
    if isinstance(v, HoconScalar):
        return 1 + len(v.raw) // 16
    if isinstance(v, HoconObject):
        return 1 + sum(len(k) for k in v.fields) // 16
    return 1


def _source_nodes(root: ResObj) -> int:
    """Nodes in the unresolved document, saved priors included.

    Iterative, and each container is visited once (see _walk_once)."""
    return sum(1 for _ in _walk_once(root))


def _walk_once(root: ResObj) -> Iterator[object]:
    """Every node under *root*, saved priors included, each container once.

    Current values and saved priors share children: overriding nested
    prefixes from the deepest to the shallowest and then replacing the outer
    object gives a document whose tree, unshared, is exponential in its depth.
    Tracking visited containers by identity keeps a walk linear in the
    document."""
    seen: set[int] = set()
    stack: list[object] = [root]
    while stack:
        v = stack.pop()
        if isinstance(v, ResObj | ConcatPlaceholder | HoconArray | HoconObject):
            if id(v) in seen:
                continue
            seen.add(id(v))
        yield v
        if isinstance(v, ResObj):
            stack.extend(v.fields.values())
            stack.extend(v.prior_values.values())
        elif isinstance(v, ConcatPlaceholder):
            stack.extend(v.nodes)
        elif isinstance(v, HoconArray):
            stack.extend(v.items)
        elif isinstance(v, HoconObject):
            stack.extend(v.fields.values())


def _max_subst_len(root: ResObj) -> int:
    """Longest substitution path (in segments) anywhere under *root*, priors
    included. Iterative, and each container is visited once (see _walk_once)."""
    return max(
        (len(v.segments) for v in _walk_once(root) if isinstance(v, SubstPlaceholder)),
        default=0,
    )


class SubstitutionResolver:
    def __init__(self, root: ResObj, opts: ResolveOptions) -> None:
        self.root = root
        self.opts = opts
        self.resolving: set[str] = set()
        self.cache: dict[str, HoconValue] = {}
        # ConcatPlaceholder nodes currently mid-iteration (identity membership).
        self.resolving_concats: weakref.WeakSet[ConcatPlaceholder] = weakref.WeakSet()
        # Full dotted path of the field currently being assigned (owner gate).
        self.resolving_field_path: list[str] = []
        # S13a.12 recursion guard: field keys whose prior is currently being
        # resolved through the prefix-self-ref branch. Saved priors are
        # prefix-self-ref-free by the fold invariant; re-entry only happens on
        # a shape the fold could not see through — report it as unresolvable
        # instead of recursing forever.
        self.resolving_prefix_priors: set[str] = set()
        # Resolver states seen when a key's saved prior started resolving in
        # the in-progress branch of _resolve_subst, one per enclosing
        # resolution of that prior. See the guard there.
        self.prior_reentry: dict[str, list[_PriorState]] = {}
        # Longest substitution path (segments) in the document, priors
        # included. Only that many leading elements of resolving_field_path can
        # steer a resolution (the S13a.12 prefix branch needs len(rfp) <
        # len(segments); the owner check compares the first len(segments)
        # elements), so the guard records only those.
        self.max_subst_len = _max_subst_len(root)
        # Value nodes resolution may still cache before it fails; see
        # _VALUE_NODES_PER_SOURCE_NODE.
        self.value_budget = min(
            _source_nodes(root) * _VALUE_NODES_PER_SOURCE_NODE, _VALUE_BUDGET_CAP
        )
        # Times the prior re-entry guard refused a re-entry. The value budget
        # applies only once this is non-zero.
        self.cuts = 0
        # Substitutions left to resolve after the first cut; see
        # _SUBST_CALLS_AFTER_CUT.
        self.subst_calls_left = _SUBST_CALLS_AFTER_CUT
        # How many saved previous values are being resolved, one inside
        # another. Counted in place: a helper's frame would reach Python's
        # recursion limit sooner. An error ends the resolution, so nothing has
        # to restore the count.
        self.saved_depth = 0
        # Fields of such values still allowed to be resolved.
        self.saved_work_left = _SAVED_WORK_CAP

    def _origin_prefix(self) -> str:
        return f"{self.opts.origin_description}: " if self.opts.origin_description else ""

    def resolve(self) -> HoconValue:
        return self._resolve_res_obj(self.root)

    def _resolve_res_obj(self, obj: ResObj) -> HoconValue:
        result: dict[str, HoconValue] = {}
        for key, val in obj.fields.items():
            if self.saved_depth > 0:
                # Every field builds its full key, so a deep one costs more.
                self._count_saved_work(1 + len(self.resolving_field_path) // 16)
            # The push/pop span covers BOTH the value resolution and the
            # prior-chain resolution: a prior belongs to this field's value
            # stack, so a substitution inside it must see the full field path.
            # With the field popped, a prior's reference into a sibling of
            # this field would satisfy the S13a.12 prefix-self-ref test
            # against the truncated path and mis-route to the parent's prior
            # instead of the final tree.
            self.resolving_field_path.append(key)
            full_cache_key = string_segments_to_key(self.resolving_field_path)
            self.cache.pop(full_cache_key, None)
            try:
                resolved = self._resolve_val(val, obj)
                if resolved is not None:
                    # Delayed merge: if both current and prior resolve to objects, deep merge.
                    if isinstance(resolved, HoconObject):
                        prior = obj.prior_values.get(key)
                        if prior is not None:
                            self.saved_depth += 1
                            prior_resolved = self._resolve_val(prior, obj)
                            self.saved_depth -= 1
                            if isinstance(prior_resolved, HoconObject):
                                final_value = deep_merge_hocon_values(prior_resolved, resolved)
                                result[key] = final_value
                                self._cache_value(full_cache_key, final_value)
                                continue
                    result[key] = resolved
                    self._cache_value(full_cache_key, resolved)
                else:
                    # Unresolved optional substitution: fall back to prior value.
                    prior = obj.prior_values.get(key)
                    if prior is not None:
                        self.saved_depth += 1
                        prior_resolved = self._resolve_val(prior, obj)
                        self.saved_depth -= 1
                        if prior_resolved is not None:
                            result[key] = prior_resolved
                            self._cache_value(full_cache_key, prior_resolved)
            finally:
                # `continue` routes through here too — every exit pops.
                self.resolving_field_path.pop()
        return HoconObject(result)

    def _navigate_resolved(self, v: HoconValue, remainder: list[str]) -> HoconValue | None:
        """S13a.12: walk resolved-object fields by segment text. A missing
        segment or a walk into a scalar/array is path-absent → None."""
        cur: HoconValue = v
        for seg in remainder:
            if not isinstance(cur, HoconObject):
                return None
            nxt = cur.fields.get(seg)
            if nxt is None:
                return None
            cur = nxt
        return cur

    def _cache_value(self, key: str, value: HoconValue) -> None:
        """Cache a resolved field value under *key*, and every object descendant
        under its dotted path, charging the value budget (see
        ``_VALUE_NODES_PER_SOURCE_NODE``).

        The charge is the one rs makes: each cache entry costs the nodes of the
        value it holds. Summed, that is each node times the entries on its path,
        so one walk charges it; the walk never visits more nodes than it charges.
        This is where a value that a cycle through nested objects keeps nesting
        costs its time (building ever longer dotted keys). Iterative, so a deep
        value cannot exhaust the stack.
        """
        # (cache key, or None inside an array; value; entries on the path above;
        # the nearest cache key, named by the budget error)
        stack: list[tuple[str | None, HoconValue, int, str]] = [(key, value, 0, key)]
        # Charging starts only after the guard has cut a cycle (see
        # _VALUE_NODES_PER_SOURCE_NODE); until then this only fills the cache.
        charge = self.cuts > 0
        while stack:
            k, v, entries, at = stack.pop()
            if k is not None:
                entries += 1
                at = k
                self.cache[k] = v
            if charge:
                # The node, once per entry on its path, plus the cache-key
                # string this entry builds.
                self._spend(at, entries * _node_weight(v) + (len(k) // 16 if k else 0))
            if isinstance(v, HoconObject):
                if self.saved_depth > 0:
                    self._count_saved_work(len(v.fields) // 4)
                for child_key, child in v.fields.items():
                    ck = f"{k}.{string_segments_to_key([child_key])}" if k is not None else None
                    stack.append((ck, child, entries, at))
            elif charge and isinstance(v, HoconArray):
                # Array elements are not cached, only charged.
                stack.extend((None, item, entries, at) for item in v.items)

    def _spend(self, key: str, n: int) -> None:
        """Deduct *n* from the value budget, failing once it is exhausted."""
        if n > self.value_budget:
            raise ResolveError(
                self._origin_prefix() + f"resolved value too large: {key} keeps growing "
                "(a cycle through nested objects?)",
                key,
                0,
                0,
            )
        self.value_budget -= n

    def _charge_produced(self, key: str, value: HoconValue) -> None:
        """After a cut, charge a substitution result as it is produced, so an
        array or string that doubles on every lap of a cycle is stopped while
        it is being built, not after its field is complete (a 16-key ring of
        doubling strings took 4 GB). Iterative, and stops counting once the
        budget is exceeded."""
        n = 0
        stack: list[HoconValue] = [value]
        while stack:
            v = stack.pop()
            n += _node_weight(v)
            if n > self.value_budget:
                break
            if isinstance(v, HoconObject):
                stack.extend(v.fields.values())
            elif isinstance(v, HoconArray):
                stack.extend(v.items)
        self._spend(key, n)

    def _count_saved_work(self, units: int) -> None:
        self.saved_work_left -= units
        if self.saved_work_left < 0:
            key = string_segments_to_key(self.resolving_field_path)
            raise ResolveError(
                self._origin_prefix() + "too many overridden values to resolve: "
                f"objects nested under {key} are merged over each other too many times",
                key,
                0,
                0,
            )

    def _names_a_document_key(self, s: SubstPlaceholder) -> bool:
        """Whether the document has the first key of *s*'s path, so that *s* is
        not just an environment variable. An included file's path is tried with
        and without the prefix it was included under."""
        first = s.prefix_len
        return first < len(s.segments) and (
            s.segments[first].text in self.root.fields
            or lookup_path(self.root, s.segments[: first + 1]) is not None
        )

    def _resolve_val(self, v: ResolverValue, scope: ResObj) -> HoconValue | None:
        if is_subst(v):
            resolved = self._resolve_subst(v, scope)
            if (
                resolved is None
                and v.default is not None
                and not self._names_a_document_key(v)
            ):
                resolved = self._resolve_val(v.default, scope)
            if resolved is not None and self.cuts > 0:
                self._charge_produced(segments_to_key(v.segments), resolved)
            return resolved
        if is_concat(v):
            if self.saved_depth > 0:
                self._count_saved_work(len(v.nodes) // 4)
            # Mark mid-iteration so _resolve_subst can detect a true self-ref.
            self.resolving_concats.add(v)
            try:
                return self._resolve_concat(v.nodes, scope, v.line, v.col)
            finally:
                self.resolving_concats.discard(v)
        if is_res_obj(v):
            return self._resolve_res_obj(v)
        if isinstance(v, HoconArray):
            # S13.12 (HOCON.md L635): an element that resolves to nothing (an
            # undefined optional substitution) is NOT added — Lightbend yields
            # [1, 3] for `[1, ${?missing}, 3]`, never [1, null, 3]. A literal
            # `null` element resolves to a null scalar (not None) and is kept.
            if self.saved_depth > 0:
                self._count_saved_work(len(v.items))
            items: list[HoconValue] = []
            for item in v.items:
                resolved = self._resolve_val(item, scope)
                if resolved is None:
                    continue
                items.append(resolved)
            return HoconArray(items)
        # Exhausted every placeholder/container variant above; v is a resolved
        # HoconValue (scalar or object). TypeGuards don't narrow the negative
        # branch in mypy, so cast to the resolved contract.
        return cast("HoconValue", v)

    def _resolve_subst(self, s: SubstPlaceholder, scope: ResObj) -> HoconValue | None:
        if self.cuts > 0:
            self.subst_calls_left -= 1
            if self.subst_calls_left < 0:
                k = segments_to_key(s.segments)
                raise ResolveError(
                    self._origin_prefix() + f"substitution cycle too complex to resolve: ${{{k}}}",
                    k,
                    s.line,
                    s.col,
                )
        if s.known_absent:
            # A required substitution folded to known_absent (S13a.12 prefix
            # fold with no below value at the navigated path) is the spec's
            # "undefined" classification — an error, not a silent
            # disappearance. The `+=` chain-bottom sentinel is always `${?…}`
            # and keeps the silent path. allow_unresolved leaves the
            # placeholder in place; the key keeps the `[]` suffix so `${X[]}`
            # reports its own path.
            if not s.optional:
                if self.opts.allow_unresolved:
                    return cast(HoconValue, s)
                k = segments_to_key(s.segments)
                if s.list_suffix:
                    k = f"{k}[]"
                raise ResolveError(
                    self._origin_prefix() + f"could not resolve substitution: ${{{k}}}",
                    k,
                    s.line,
                    s.col,
                )
            return None

        # S13a.12 (HOCON.md L791): a substitution whose target lies INSIDE the
        # field currently being resolved (the field path is a proper prefix of
        # the target path, e.g. `foo : ${foo.a}` while resolving `foo`) is
        # self-referential and resolves against the field's "below" value —
        # its saved prior — never the final tree.
        rfp = self.resolving_field_path
        s_texts = [seg.text for seg in s.segments]
        if (
            0 < len(rfp) < len(s_texts)
            and string_segments_to_key(s_texts[: len(rfp)]) == string_segments_to_key(rfp)
        ):
            guard_key = string_segments_to_key(rfp)
            prior = scope.prior_values.get(rfp[-1])
            if prior is not None and guard_key not in self.resolving_prefix_priors:
                self.resolving_prefix_priors.add(guard_key)
                try:
                    self.saved_depth += 1
                    prior_resolved = self._resolve_val(prior, scope)
                    self.saved_depth -= 1
                    if prior_resolved is not None:
                        navigated = self._navigate_resolved(
                            prior_resolved, s_texts[len(rfp):]
                        )
                        if navigated is not None:
                            return navigated
                finally:
                    self.resolving_prefix_priors.discard(guard_key)
            if s.optional:
                return None
            if self.opts.allow_unresolved:
                return cast(HoconValue, s)
            k = segments_to_key(s.segments)
            if s.list_suffix:
                k = f"{k}[]"
            raise ResolveError(
                self._origin_prefix() + f"could not resolve substitution: ${{{k}}}",
                k,
                s.line,
                s.col,
            )

        # Cache key includes listSuffix so ${X} and ${X[]} never collide.
        key = f"{segments_to_key(s.segments)}[]" if s.list_suffix else segments_to_key(s.segments)

        if key in self.cache:
            return self.cache[key]

        if key in self.resolving:
            # Cycle detected: try prior value for self-referential substitutions.
            prior = self._lookup_prior(s, scope)
            # A prior can reach another in-progress key and resolve that key's
            # prior, which can come back here. Re-entering is legal and usually
            # terminates, because something that steers the branches has changed
            # the second time. But `a = ${?b}` / `b = ${?a}` written twice
            # re-entered in the same state forever, until the recursion limit
            # turned it into a ParseError. A re-entry whose state equals an
            # enclosing one is treated as a cycle that cannot be broken: the
            # optional form is nonexistent and the required form an error, as in
            # Lightbend. py counterpart of go.hocon#218 / rs.hocon#199; interim
            # guard, the full fix is the resolver redesign in o3co/xx.hocon#67 /
            # #125.
            #
            # The state is what was found to steer the branches a substitution
            # takes here: the in-progress set, the S13a.12 prefix-prior guard set,
            # the field path up to the longest substitution path (the prefix
            # branch and the owner check never compare deeper elements), the
            # concatenations mid-iteration (the self-ref check), and the scope
            # (which picks the prior). Each was added because leaving it out
            # changed a config that loads. Other state is left out: the cache,
            # which a cycle through nested objects grows by a deeper key every
            # lap (a state including it would never repeat). So an equal state is
            # not a proof of an equal computation; that no config that loads
            # changes rests on differential runs, not on a proof. There are
            # finitely many such states, so the nesting is finite.
            if prior is not None:
                outer = self.prior_reentry.setdefault(key, [])
                state: _PriorState = (
                    frozenset(self.resolving),
                    frozenset(self.resolving_prefix_priors),
                    tuple(self.resolving_field_path[: self.max_subst_len]),
                    frozenset(id(c) for c in self.resolving_concats),
                    id(scope),
                )
                if state in outer:
                    self.cuts += 1
                else:
                    outer.append(state)
                    saved = self.resolving
                    self.resolving = set(saved)
                    try:
                        self.saved_depth += 1
                        result = self._resolve_val(prior, scope)
                        self.saved_depth -= 1
                        return result
                    finally:
                        self.resolving = saved
                        outer.pop()
            if s.optional:
                return None
            raise ResolveError(
                self._origin_prefix() + f"circular substitution: {key}", key, s.line, s.col
            )

        self.resolving.add(key)
        try:
            found = lookup_path(self.root, s.segments)
            if found is not None:
                # S13a.13 / spec L841: self-ref detection (owner gate + path walk).
                rfp = self.resolving_field_path
                is_owner = len(rfp) >= len(s.segments) and all(
                    rfp[i] == s.segments[i].text for i in range(len(s.segments))
                )
                is_self_ref = (
                    is_concat(found) and found in self.resolving_concats
                ) or (is_owner and contains_subst_by_path(found, s.segments))
                if is_self_ref:
                    prior = self._lookup_prior(s, scope)
                    if prior is not None:
                        self.saved_depth += 1
                        result = self._resolve_val(prior, scope)
                        self.saved_depth -= 1
                        if result is not None:
                            self.cache[key] = result
                        return result
                    if s.optional:
                        return None
                    raise ResolveError(
                        f"{self._origin_prefix()}could not resolve substitution: ${{{key}}}",
                        key,
                        s.line,
                        s.col,
                    )
                result = self._resolve_val(found, scope)
                # Delayed merge in substitution context.
                effective_len = len(s.segments) - s.prefix_len
                if effective_len == 1 and isinstance(result, HoconObject):
                    leaf_seg = s.segments[-1].text if s.segments else ""
                    if s.prefix_len > 0:
                        parent_scope = lookup_res_obj(self.root, s.segments[:-1])
                        prior = parent_scope.prior_values.get(leaf_seg) if parent_scope else None
                    else:
                        prior = scope.prior_values.get(leaf_seg) or self.root.prior_values.get(
                            leaf_seg
                        )
                    if prior is not None:
                        self.saved_depth += 1
                        prior_resolved = self._resolve_val(prior, scope)
                        self.saved_depth -= 1
                        if isinstance(prior_resolved, HoconObject):
                            result = deep_merge_hocon_values(prior_resolved, result)
                if result is not None:
                    self.cache[key] = result
                return result

            # S14c.2 (xx.hocon#22 C4): original-path config fallback for
            # relativized substitutions. Tried after the relativized lookup
            # misses, before env-var fallback.
            if s.prefix_len > 0 and len(s.segments) > s.prefix_len:
                original_segments = s.segments[s.prefix_len :]
                fallback_found = lookup_path(self.root, original_segments)
                if fallback_found is not None:
                    result = self._resolve_val(fallback_found, scope)
                    if len(original_segments) == 1 and isinstance(result, HoconObject):
                        root_seg = original_segments[0].text if original_segments else ""
                        prior = self.root.prior_values.get(root_seg)
                        if prior is not None:
                            self.saved_depth += 1
                            prior_resolved = self._resolve_val(prior, scope)
                            self.saved_depth -= 1
                            if isinstance(prior_resolved, HoconObject):
                                result = deep_merge_hocon_values(prior_resolved, result)
                    if result is not None:
                        self.cache[key] = result
                    return result

            # S13c: env-var list expansion — gated on useSystemEnvironment.
            if s.list_suffix and self.opts.use_system_environment is not False:
                env_result = self._resolve_env_list(s)
                if env_result is not None:
                    self.cache[key] = env_result
                    return env_result
                if s.optional:
                    return None
                env_base = ".".join(seg.text for seg in s.segments)
                raise ResolveError(
                    f"{self._origin_prefix()}could not resolve substitution: ${{{key}}} "
                    f"(no environment variables {env_base}_0, {env_base}_1, … set)",
                    key,
                    s.line,
                    s.col,
                )
            elif s.list_suffix:
                if s.optional:
                    return None
                if self.opts.allow_unresolved:
                    return cast(HoconValue, s)
                raise ResolveError(
                    f"{self._origin_prefix()}could not resolve substitution: ${{{key}}}",
                    key,
                    s.line,
                    s.col,
                )

            # Env var fallback — raw dot-join (no quoting), Lightbend-aligned.
            if self.opts.use_system_environment is not False:
                env_key = ".".join(seg.text for seg in s.segments)
                env_val = self.opts.env.get(env_key)
                if env_val is None and s.prefix_len > 0:
                    env_val = self.opts.env.get(
                        ".".join(seg.text for seg in s.segments[s.prefix_len :])
                    )
                if env_val is not None:
                    result_scalar = HoconScalar(env_val, "string")
                    self.cache[key] = result_scalar
                    return result_scalar

            if s.optional:
                return None
            if self.opts.allow_unresolved:
                return cast(HoconValue, s)
            raise ResolveError(
                f"{self._origin_prefix()}could not resolve substitution: ${{{key}}}",
                key,
                s.line,
                s.col,
            )
        finally:
            self.resolving.discard(key)

    def _lookup_prior(self, s: SubstPlaceholder, scope: ResObj) -> ResolverValue | None:
        """Prior lookup shared by the cycle-guard and self-ref short-circuit
        branches (dotted-path-at-root uses ``len(segments) > 1``)."""
        if len(s.segments) > 1:
            leaf_seg = s.segments[-1].text
            parent_scope = lookup_res_obj(self.root, s.segments[:-1])
            return parent_scope.prior_values.get(leaf_seg) if parent_scope else None
        root_seg = s.segments[0].text if s.segments else ""
        return scope.prior_values.get(root_seg) or self.root.prior_values.get(root_seg)

    def _resolve_env_list(self, s: SubstPlaceholder) -> HoconValue | None:
        """S13c: scan environment for NAME_0, NAME_1, … → Array<Scalar(String)>.
        First candidate base whose _0 is present wins entirely."""
        for base in self._candidate_bases(s):
            key0 = base + "_0"
            if key0 not in self.opts.env:
                continue
            items: list[HoconValue] = []
            i = 0
            while True:
                k = f"{base}_{i}"
                if k not in self.opts.env:
                    break
                items.append(HoconScalar(self.opts.env[k], "string"))
                i += 1
            return HoconArray(items)
        return None

    def _candidate_bases(self, s: SubstPlaceholder) -> list[str]:
        full = ".".join(seg.text for seg in s.segments)
        if s.prefix_len == 0:
            return [full]
        bare = ".".join(seg.text for seg in s.segments[s.prefix_len :])
        return [full, bare]

    def _resolve_concat(
        self, nodes: list[ResolverValue], scope: ResObj, line: int = 0, col: int = 0
    ) -> HoconValue | None:
        raw_resolved = [self._resolve_val(n, scope) for n in nodes]

        if self.opts.allow_unresolved:
            for v in raw_resolved:
                if v is not None and is_subst(cast(ResolverValue, v)):
                    return v

        resolved = [v for v in raw_resolved if v is not None]

        if len(resolved) == 0:
            return None
        if len(resolved) == 1:
            return resolved[0]

        # Filter parser-inserted separator whitespace (tracked via WeakSet), NOT
        # user-authored '' / ' ' which should prevent object merging.
        non_sep = [
            v
            for v in resolved
            if not (isinstance(v, HoconScalar) and v in separator_values)
        ]

        if len(non_sep) == 0:
            s = "".join(
                v.raw if isinstance(v, HoconScalar) else _json_dumps(v) for v in resolved
            )
            return HoconScalar(s, "string")

        # True left-to-right pairwise fold (S10.4 / S10.13 / S10.19).
        def join_pair(left: HoconValue, right: HoconValue) -> HoconValue:
            if isinstance(left, HoconObject) and isinstance(right, HoconObject):
                return deep_merge_hocon_values(left, right)
            if isinstance(left, HoconArray) and isinstance(right, HoconObject):
                converted = numeric_object_to_array(right)
                if converted is not None:
                    return HoconArray([*left.items, *converted])
                raise ResolveError(
                    "cannot concatenate array with object: value concatenation requires "
                    "same-kind operands (S10.4)",
                    "",
                    line,
                    col,
                )
            if isinstance(left, HoconObject) and isinstance(right, HoconArray):
                converted = numeric_object_to_array(left)
                if converted is not None:
                    return HoconArray([*converted, *right.items])
                raise ResolveError(
                    "cannot concatenate object with array: value concatenation requires "
                    "same-kind operands (S10.4)",
                    "",
                    line,
                    col,
                )
            if isinstance(left, HoconArray) and isinstance(right, HoconArray):
                return HoconArray([*left.items, *right.items])
            if isinstance(left, HoconArray) or isinstance(right, HoconArray):
                raise ResolveError(
                    f"cannot concatenate {left.kind} with {right.kind}: arrays and objects "
                    f"may not appear in string value concatenation (S10.13)",
                    "",
                    line,
                    col,
                )
            if isinstance(left, HoconObject) or isinstance(right, HoconObject):
                raise ResolveError(
                    f"cannot concatenate {left.kind} with {right.kind}: arrays and objects "
                    f"may not appear in string value concatenation (S10.13)",
                    "",
                    line,
                    col,
                )
            # Scalar + Scalar — string concat (S10).
            return HoconScalar(left.raw + right.raw, "string")

        folded = non_sep[0]
        for nxt in non_sep[1:]:
            folded = join_pair(folded, nxt)

        # If scalar and there were separator tokens, re-run as plain string concat
        # over ALL resolved values so whitespace is preserved.
        if isinstance(folded, HoconScalar):
            s = "".join(
                v.raw if isinstance(v, HoconScalar) else _json_dumps(v) for v in resolved
            )
            return HoconScalar(s, "string")

        return folded


def _json_dumps(v: HoconValue) -> str:
    """Defensive-only stringification for a non-scalar value inside string
    concat. Both call sites already special-case scalars, and ``join_pair``
    rejects arrays/objects in string concatenation before this fold path is
    taken (S10.13), so this is unreachable for valid input."""
    return ""
