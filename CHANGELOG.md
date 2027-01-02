# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **BREAKING: a config whose substitutions build a very large value is now an
  error** ([xx.hocon#156](https://github.com/o3co/xx.hocon/issues/156)).
  References that copy a value many times (`b = [${a}, ${a}]`, `c = [${b},
  ${b}]`, …) could turn a few lines into gigabytes. Substitutions may now add
  at most 5,000,000 units to what the document itself holds: each value is one
  unit, and a string or a key adds one unit per 16 bytes. Past that, resolving
  raises `ResolutionLimitError`. An ordinary config stays far below the limit,
  and what the document and its includes write out themselves does not count.
  If a config is affected, write the repeated value out, or load its parts as
  separate configs.

## [1.15.0] - 2027-01-01

**Minor, with breaking changes.** py.hocon now reads substitutions,
self-references and merges as Lightbend 1.4.10 does, through a new resolution
layer that the four o3co implementations (go, rs, ts and py) share. Most
configs read the same; some that loaded before are now an error, and a few give
another value. Start with "Upgrading from 1.14", just below. "Before" means
1.14.6, the last 1.14 release.

Parsing takes about as long as in 1.14, and up to about 1.4 times as long for a
large config with many substitutions.

### Upgrading from 1.14

**Values that change without an error.** Look for these first, or load your
configs with both versions and compare the results.

| In a config | 1.14 | 1.15.0 | To keep the old value |
| --- | --- | --- | --- |
| `a = -.5` | the number -0.5 | the text `"-.5"` | `a = -0.5` |
| `c = ${d}`, then `c.x += 1` and `c.x += 2` on two lines (with `d { x = [] }`) | `[1, 2]` | `[2]`: the first append is lost | `c { x += 1, x += 2 }` |
| `a = [init]`, `a = [${?a}, x]` | `[[init], x]` | `[x]` | `a0 = [init]`, `a = [${a0}, x]`; to extend the list, `a = ${?a} [x]` |
| `c { x = 1 }`, `c.all = ${?c}` | `c.all` is `{ x = 1 }` | `c.all` is left out | Copy from a key outside `c` |
| `a = { x = 1 }`, `a = ${?UNSET}`, `a = { y = 2 }` | `{ y = 2 }` | `{ x = 1, y = 2 }` | To drop `x`, `a = null` before the last line |
| `a = 1`, `a = ${?UNSET1}`, `a = ${?UNSET2}` | `a` is missing | `1` | Remove `a = 1` |
| `${?a . b}` | finds what `a.b = 1` sets | finds what `a . b = 1` sets, or nothing | `${?a.b}` |

**Configs that no longer load:**

| In a config | Write instead |
| --- | --- |
| `path = ${p}:/extra`, `addr = host:80`, `a = x=y` | Quote the `:` or `=`: `${p}":/extra"`, `"host:80"`, `"x=y"` |
| A tab or another control character inside `"…"` | An escape, `"a\tb"` |
| `a = -.5e+3` | `a = -0.5e+3` |
| `b = ${a}`, where `a = ${?UNSET}` has no value | `b = ${?a}`, or a default for `a` |
| `a = ${?UNSET} ${x}`, where `x` is a list or an object | No space: `a = ${?UNSET}${x}` |
| `o = { old = ${o}, v = 2 }` or `a = [${a}, x]`: a required reference to the key it is written in | Give the earlier value its own key: `o0 { v = 1 }`, `o = { old = ${o0}, v = 2 }` |
| `a = ${b.k}` on a line before `b = 5` and `b = { k = ${c} }`: an object with a substitution, over a value that is not an object | Move `a` below `b`, or remove `b = 5` |
| `a = [1] text` or `a = [1] { x = 1 }`, even if a later line sets `a` again | Remove the line |
| `+=` inside a list: `l = [{ k += 1 }]` | `l = [{ k = [1] }]` |
| `include "x.conf" b = 2` on one line | A newline or a comma before `b` |
| `${x//y}`, `${?x//y}` | `${"x//y"}`, `${?"x//y"}` |
| `${a . b}` | `${a.b}` |

**Code that calls the library:**

- `resolve_with` looks substitutions up in the source only, no longer in the
  receiver first.
- Under `allow_unresolved`, `resolve()` itself can raise `NotResolvedError`,
  which is a `ConfigError` and not a `ResolveError`; the scalar getters raise
  `ConfigError` for a wrong type before they look at whether a value is
  resolved.
- Number text past the float range, such as `"1e999"`, raises `ConfigError`;
  `get_number`, `get_float` and `decode` to `float` used to return `inf`.
- `decode` to `int` no longer takes underscores, non-ASCII digits or
  non-ASCII whitespace.
- `"\uD83D\uDE00"` is one character, no longer two lone code units.
- `ResolutionLimitError` is a new subclass of `ResolveError`, for a config
  with a large web of optional cycles.

Rarer cases, and the reasons, are in the entries below.

### Changed

- **BREAKING: `//` outside quotes inside `${…}` is a parse error
  ([xx.hocon#200](https://github.com/o3co/xx.hocon/issues/200)),** as in
  Lightbend: it starts a comment, so nothing closes the substitution. It used
  to be read as part of the path, so `${?x//y}` was silently undefined.
  **Workaround**: quote the path element, `${?"x//y"}`.
- **BREAKING: whitespace next to a dot inside `${…}` is part of the path
  ([xx.hocon#199](https://github.com/o3co/xx.hocon/issues/199)),** as in
  Lightbend and as in a key: `${a . b}` is `"a "." b"`, which finds what
  `a . b = 1` sets. It used to be dropped, so the reference read `a.b`. What
  follows the `${` and precedes the `}` is still dropped. **Workaround**: write
  `${a.b}`.
- **BREAKING: `"""…"""` inside `${…}` is a triple-quoted string
  ([xx.hocon#204](https://github.com/o3co/xx.hocon/issues/204)),** as in
  Lightbend and as anywhere else. It used to be read as the empty string `""`
  followed by another quoted string, so `${"""a\nb"""}` named the key with a
  newline; now it names the one with a backslash and an `n`. A newline and a
  `"` may now be written in it, and `${"""a"}`, which used to be `${a}`, is a
  parse error. `${"""a"""}` is still `${a}`. **Workaround**: write one pair of
  quotes, `${"a\nb"}`.
- **An unquoted path element inside `${…}` may start with `-`
  ([xx.hocon#204](https://github.com/o3co/xx.hocon/issues/204)),** as in
  Lightbend and as in a key: `${-b}` finds what `-b = 1` sets. It used to be a
  parse error unless a digit followed the `-`.
- **A triple-quoted string may be a key and an `include` path
  ([xx.hocon#207](https://github.com/o3co/xx.hocon/issues/207)),** as in
  Lightbend and go.hocon: `"""a""" = 1` is `a = 1`, and `include """x.conf"""`
  includes `x.conf`. Both used to be a parse error.
- **BREAKING: `resolve_with` looks substitutions up in the source only
  ([xx.hocon#202](https://github.com/o3co/xx.hocon/issues/202)),** as
  Lightbend does. It used to look in the receiver first: with the receiver
  `x = ${a}`, `a = 1`, a source `a = 2` gave `x = 1`, and a source without `a`
  too. Now `x` is 2, and without `a` in the source it is a `ResolveError`
  (for `${?a}`, `x` is left out).
  - The source's own value at a key of the receiver is never merged in:
    `a.x = ${?m}` with a source `a.x = 2` and no `m` gives `a = {}`.
  - A look-back still reads the receiver's own earlier value: `a = [1]`,
    `a += 2` is `[1, 2]` whatever the source holds.
  - After a partial `resolve_with` (`allow_unresolved=True`) the values found are
    in place, and optional substitutions not found are left out. A later
    resolve looks up what is left in the result and its fallbacks.

  **Workaround**: to look up in the receiver too, pass both as the source:
  `cfg.resolve_with(cfg.with_fallback(source).resolve())`.
- **BREAKING: an include that is not closed, or that is followed by
  something else on its line, is a `ParseError`
  ([xx.hocon#129](https://github.com/o3co/xx.hocon/issues/129)).** Most of
  these used to load; Lightbend rejects them.
  - Each `(` needs its `)`, and no more: `include required("x.conf"` and
    `include required("x.conf"))` are errors.
  - A newline, a `,`, a `}` or the end of the document must follow:
    `include "x.conf" b = 2` is an error. **Workaround**: a comma or a newline
    before `b`.
- **BREAKING: E23 rule 1 decides which optional substitution breaks a cycle**
  (resolution-model §6.3,
  [xx.hocon#188](https://github.com/o3co/xx.hocon/pull/188)). A cycle used to
  be broken by the innermost substitution only, as in Lightbend. Now the
  re-entry passes out through the cycle's substitutions, and the first
  optional one is dropped (missing). An optional self-reference that reads
  its field's earlier assignments (`c.y : ${?c}` below an earlier `c.y`) is
  never the one dropped: it passes the re-entry further out. A substitution
  that meets only itself (`x = ${?x}`) is dropped where it is written, as
  before. With no optional to drop, the cycle is an error. A break further
  out arms the §10.3 resolution limits, as any break other than a self
  re-entry does. Outcomes change in four directions:
  - **Errors become values.** A cycle whose innermost substitution is
    required, with an optional further out, used to fail with "part of a
    cycle". `a = ${?b} {y = 1}` / `b = ${a.y}` now gives
    `{a: {y: 1}, b: 1}`, and `d = yes${?c}` / `c = ${d}` gives
    `{d: "yes", c: "yes"}`.
  - **Values become errors.** A cycle whose innermost substitution is an
    optional self-reference reading its field's earlier assignments used to
    drop it and resolve. That substitution now passes the re-entry outward,
    and with no other optional on the cycle it is a "part of a cycle" error,
    also under `allow_unresolved`. `a = ${c.y}`, `m.y = []`,
    `c.y {x : [${m}]}`, `c : ${?c}`, `c.y : ${?c}`, `c.y = ${c.y}` used to
    resolve and is now an error.
  - **The error changes.** Where the dropped optional leaves a required
    substitution with nothing to read, the error is now "could not resolve
    substitution" instead of "part of a cycle" (`a = ${?b}` / `b = ${a}`,
    written twice). A document that failed one way can fail the other.
  - **A value changes.** Dropping a different optional gives a different
    value: `c.y.x = [${?a.x}]`, `a = ${c.y}`, `a.x += {y = 1}` now gives
    `c.y.x = []` (it was `[[{y: 1}]]`); `a` is unchanged.
  
  **Workaround**: to keep the old outcome, make the self-reference or the
  optional further out required, or move the reference that closes the cycle
  out of it (read the value from a field that is not on the cycle).
- **BREAKING: the C2 consolidation of the resolution model**
  ([xx.hocon#167](https://github.com/o3co/xx.hocon/pull/167)). With the
  window above, these move py's results onto Lightbend 1.4.10's in these cases:
  - **A look-back's raw leaf** (§3.4) resolves later as the look-back saw it:
    slots below it that the look-back view maps carry their mapped stacks, as
    in Lightbend's replaced tree.
  - **A restricted result** drops a key other than the restriction's that
    the view maps to EMPTY (§4.3), as an unrestricted one does.
  - **Under `allow_unresolved`, a substitution of a pending merge** (§8.2):
    a kept stack that carries ignored fallbacks stays the reference itself;
    one with an object on top that does not carry them is substituted, and
    in a concatenation it joins like an object that stays pending: an object
    after it merges into it, whitespace after it is dropped, and next to a
    list it raises `NotResolvedError` (it used to load, or raise a type
    error). **Workaround**: give the substitution a value, or keep the merge
    and the list in separate fields.
  - **The shadow skip of a stack walk** (§3.2 W2) also applies over a kept
    stack whose top object already has the keys.
  - **§11 J1:** a lookup through a merge stack whose key's collected stack
    holds a non-object entry and does not ignore fallbacks is not found
    (Lightbend's peek gives up), and stays not found for that path and view.
    `b = ${?a.x}` over `a = ${U}`, `a = [${V}]`, `a = {x = ${?unset}}` now
    reads the environment, and the rv117 / rv118 shapes are errors.
    **Workaround**: read the key from a field whose assignments are all
    objects, or write the key's value without the non-object assignment.
  - **§11 J5, under `allow_unresolved`:** a lookup that reaches an emptied
    field and finds nothing keeps a required substitution unresolved,
    instead of a cycle error. Strict mode is unchanged.
- **BREAKING (S8.1): a `:` or `=` after a value is a parse error**
  ([py.hocon#84](https://github.com/o3co/py.hocon/issues/84)), as in
  Lightbend 1.4.10: `a = x:y`, `a = x = y`, `a = 1:2`, `a = [x:y]`,
  `a { b = x=y }` and `b = ${a}:x` are rejected. py read them as text.
  **Workaround**: quote the value (`a = "x:y"`, or `a = x":"y`).
- **BREAKING: `decode` to `int` reads number text as Lightbend does**
  ([py.hocon#86](https://github.com/o3co/py.hocon/issues/86)): leading and
  trailing code points up to U+0020 are still trimmed, so `"1.0 "`, `" 1.0"`
  and `"1.0\t"` still give 1. Other whitespace is no longer trimmed, and
  underscores or non-ASCII digits are not a number (Lightbend's
  `Double.parseDouble`): `"1.0\u0085"` (NEL), `"1.0\u00a0"` (NBSP) and
  `"1_0.0"` are now a `ConfigError` (they gave 1, 1 and 10). Control
  characters at either end that py did not trim before (U+0000–U+0008,
  U+000E–U+001B, for example `"\u00001.0"`) are now trimmed, as Java's
  `trim()` does: they gave a `ConfigError` and now give 1.
  **Workaround**: write the number without the extra character.

- **BREAKING: a new resolution layer — keep every assignment, and resolve
  `${}` only when a value is taken out** (the #67 window:
  [xx.hocon#67](https://github.com/o3co/xx.hocon/issues/67) /
  [#115](https://github.com/o3co/xx.hocon/issues/115) /
  [#123](https://github.com/o3co/xx.hocon/issues/123) /
  [#125](https://github.com/o3co/xx.hocon/issues/125)–[#128](https://github.com/o3co/xx.hocon/issues/128);
  contract: xx.hocon `docs/resolution-model.md`). Each key now keeps an
  ordered stack of all its assignments (built at parse time with Lightbend's
  fallback rules), and a substitution looks back at the part of its own
  field's stack below it, instead of the single saved "prior" value the
  resolver kept before.

  **Inputs that now error** (as in Lightbend 1.4.10, the oracle since
  xx.hocon#141), with workarounds:
  - A required `${a}` whose target was removed by an undefined optional
    (`a = ${?unset}`, `b = ${a}`), including through an include and
    through a path (`${x.y}`), and an included object over
    `a = ${missing}` in the including file (#123, #115). Before, the
    reference was dropped silently. **Workaround**: `${?a}`, or give the
    optional a default.
  - A required self-reference with nothing below it inside a concatenation
    entry (`foo : "x "${foo.a}`, then `foo : { a : 1 }`). **Workaround**:
    `${?foo.a}`.
  - A list entry or a field of an object that reads the key it is written in:
    it gets no look-back, so it reads the final value, which is a cycle
    (#127). `a = [init]`, `a = [${a}, x]` was `[[init], x]`; `a = { b = 1 }`,
    `a = [${a.b}]` was `[1]`; `o = { v = 1 }`, `o = { old = ${o}, v = 2 }`
    kept the old `o` in `old`. With `${?a}` the entry is left out.
    **Workaround**: give the earlier value its own key; to extend a list,
    `a = ${a} [x]`.
  - A reference to a key of an object that holds a substitution and is written
    over a value that is not an object, if the reference is resolved first:
    `a = ${b.k}`, `b = 5`, `b = { k = ${c} }`, `c = 2` was `a = 2`.
    **Workaround**: move `a` below `b`, or remove `b = 5`.
  - A list or an object written next to text, or next to the other kind, is an
    error when the document is parsed, also if a later line replaces the value
    (`a = [1] x`, `a = 2`) — E5, as in Lightbend 1.4.10. Before, only the
    value that was kept was checked. **Workaround**: remove the line.
  - A cycle that only an optional substitution closes, where the
    substitution that re-enters it is required (`d = yes${?c}`,
    `c = ${d}`; `e += ${?c}`, `c = ${e}`; zig-hocon rows 024, 025, 039,
    045, 046, 065, 066): these now resolve, by E23 rule 1 (see its entry
    above): the optional further out is dropped (#128).
  - `+=` inside a list value (also inside an object that is a list element,
    and inside the value of another `+=`), and an `include` of a file with
    substitutions inside a list or a `+=` value: a `ParseError`
    (Lightbend's parser limitation). **Workaround**: write the list out, or
    move the `+=` / include out of the list.
  - An undefined optional followed by whitespace and a list or an object
    (`a = ${?absent} ${x}` with `x = [1]`): the whitespace is a string, so
    this is a concatenation type error. **Workaround**: drop the space
    (`${?absent}${x}`).

  **Values that change** (now Lightbend's):
  - A stack of three or more assignments no longer loses its bottom layer,
    and an included file keeps the including file's earlier values
    (#125, #115).
  - A value hidden by a later one that ignores fallbacks is never evaluated,
    so an error in it no longer surfaces (#126).
  - Look-back and aliases: an alias read inside a look-back sees the field's
    lower layers; an object below a substitution looks forward; a path into
    a self-referential field looks back (#127).
  - A self-reference that goes through a substitution of an object and meets
    another assignment of its key that is not resolved yet finds nothing, as
    in Lightbend: `x = { l = [1] }`, `b = ${x}`, `b.l += 2`, `b.l += 3` was
    `[2, 3]` and gives `b.l = [3]`. The result can depend on which key is
    resolved first (`z = ${b.l}` on the first line gives `[1, 2, 3]`).
    **Workaround**: write the appends in one object, `b { l += 2, l += 3 }`,
    which gives `[1, 2, 3]`.
  - A path that exists in the document is found, whatever was resolved
    first: `a.x.y = ${?unset}`, `b = ${?a.x.y}` omits `b` in both line
    orders, and never reads an environment variable `a.x.y`.
  - An undefined optional that a cycle runs through resolves to nothing
    exactly once (`oc01`, `oc03`; #128).
  - `with_fallback` keeps the receiver's keys first at every merged level
    (E12, `dr31` / `dr32`).
  - A resolved Config merged again (`with_fallback`, `resolve_with`) behaves
    as one resolve of the same text: an object that replaced a non-object in
    its field's history (`a = null`, `a = { x = 1 }`) still ignores a
    fallback's `a`, also through `get_config` (`cfg.get_config("a")
    .with_fallback(defaults)` keeps only `x`, as in Lightbend), and a value
    that resolved to unquoted whitespace is still dropped after a list.

  Under `allow_unresolved`, a field whose stack walk reaches an undefined
  required substitution is unresolved as a whole (`a = ${nope}`,
  `a = { x = 1 }`: `a` is unresolved; before, `a = { x: 1 }`), and so is a
  concatenation of a list with an object that is not resolved yet (before, a
  type error). A type mismatch that is already certain still raises. The
  entries under an unresolved one are still resolved, as Lightbend 1.4.10
  resolves the rest of a delayed merge (and at the same cost):
  - a type error among them raises (`a = ${l} ${o}` with `l` a list and `o`
    an object, then `a = ${U}`);
  - so does a cycle among them (`a = ${b}`, `a = ${U}`, `b = ${a}`), as a
    cycle under a resolved entry already did; Lightbend leaves it unresolved;
  - a lookup into an object above an unresolved entry finds its key
    (`a = ${U}`, `a = { x = 1 }`, `b = ${a.x}`: `b = 1`, and `${?a.x}` is
    present; before, `b` stayed unresolved or was absent);
  - **BREAKING:** a lookup that the object above the unresolved entry cannot
    answer raises `NotResolvedError` from `resolve()` itself, for `${?…}` as
    for `${…}`, in every line order (as Lightbend 1.4.10's `NotResolved`;
    xx.hocon resolution-model §8.2 / J7,
    [xx.hocon#146](https://github.com/o3co/xx.hocon/issues/146)). That is
    when the key is missing from the object (`a = ${U}`, `a = { y = 1 }`,
    `b = ${?a.x}`) or its own value does not already ignore fallbacks:
    `x = ${?unset}`, `x = { m = 1 }`, or `x = ${r}` even with `r = 5` (the
    key is judged as written, not on what was resolved first, also when the
    object comes from a substitution, `a = ${t}`, or the field is read
    through a copy, `d = { c = ${a} }`, `${?d.c.x}`). This includes the
    look-back of `+=` (`a = ${U}`, `a.l += 1`). The kept
    `${U}` may still hold or hide the key. Through a copy
    (`c = ${a}`, `b = ${?c.x}`) py used to read an environment variable
    `c.x` or omit `b`, depending on line order. A key whose value ignores
    fallbacks (`x = 1`) is still found, and a field whose top assignment is
    the unresolved one (`a = { x = 1 }`, `a = ${U}`) is not an object, so
    `${?a.x}` still reads the environment, and so does a longer path whose
    middle key resolves to a non-object (`${?c.x.m}` with `x = ${r}`,
    `r = 5`). `NotResolvedError` is a `ConfigError`, not a `ResolveError`:
    code that catches only `ResolveError` around `resolve()` does not catch
    it. **Workaround**: give the undefined substitution a value, or make it
    optional (`${?U}`);
  - **BREAKING:** the scalar getters (`get_string`, `get_number`, …) on a
    Config that is not resolved follow Lightbend's string getter
    (xx.hocon#150, E12 decision 12): a value that is an object, a list or a
    kept stack whose top entry is an object raises `ConfigError` (a type
    error) rather than `NotResolvedError`; any other value kept unresolved
    raises `NotResolvedError`. A path passes through the top object of a kept
    stack where that key ignores fallbacks (`b = {y = ${a.y}} ${U}` /
    `b.y = 1`: `get_int("b.y")` is 1) and raises `NotResolvedError` where it
    does not; a path below a scalar or a list is a type error. Only the
    scalar getters follow this: `get`, `[]`, `in`, `get_value`, `get_config`
    and `has` still treat any path into a value kept unresolved as not
    resolved, and a resolved Config still reports a path below a scalar as
    not found;
  - a concatenation with a field that keeps a list over an unresolved entry
    stays unresolved (`a = [1]`, `a = [${U}]`, `b = ${a} [2]`; before, a
    "cannot concatenate scalar with array" error);
  - **BREAKING:** a concatenation stays unresolved only when one of its
    pieces is an unresolved substitution, a field kept unresolved or another
    such concatenation (resolution-model §8.2, round 3,
    [xx.hocon#150](https://github.com/o3co/xx.hocon/pull/150)). An object or
    a list that merely holds an unresolved value is joined as usual, so
    `x = { k = ${missing} }`, `y = ${x} [1, 2, 3]` is now a "cannot
    concatenate object with array" `ResolveError`, as Lightbend 1.4.10's
    `WrongType` (dr49; before, `y` stayed unresolved). An object with
    numeric keys still converts to a list first (`x = { 0 = ${missing} }`,
    `y = ${x} [1]` stays unresolved). A concatenation that stays unresolved
    and is used inside another one is flattened into it, as Lightbend
    flattens nested concatenations: `a = ${missing} [1]`, `b = ${a} { x = 2 }`
    is the same type error. **Workaround**: give the substitution a value, or
    do not concatenate an object with a list.

- **BREAKING: limits after a cycle break, `ResolutionLimitError`**
  (xx.hocon resolution-model §10.3, E24; with the window above). A cycle
  break, an optional substitution catching a re-entry other than meeting only
  itself (`x = ${?x}` does not count), opens a region that lasts until the
  outermost substitution being resolved finishes. Inside regions a resolve
  may start at most 100,000 lookups and build at most 10,000 weight units per
  value of the document (a value weighs 1, plus 1 per 16 UTF-8 bytes of scalar
  text; keys weigh nothing; under `allow_unresolved` an unresolved value
  weighs 1 plus what it keeps: a concatenation each resolved piece, a field
  every entry of its stack). Past either limit it fails with the new
  `hocon.ResolutionLimitError` (its message contains "resolution limit
  exceeded after a cycle break", after the origin description when one is
  given), a subclass of `ResolveError`; no optional substitution catches
  it. This stops a dense web of optional cycles or a ring of them that
  doubles its value on every lap, where Lightbend runs for minutes or out of
  memory. It replaces the interim bounds of py.hocon#68 (`substitution cycle
  too complex to resolve`, `resolved value too large`), which armed for the
  whole resolve on the first break, even `x = ${?x}`, and capped the value
  budget at 2,000,000: a config with a large shared object after a real
  cycle no longer fails, and a cyclic optional chain is no longer stopped by
  its output size (it is bounded only by the interpreter's recursion limit:
  about 250 levels at the default, 2,000 and more with a raised one).
  **Workaround** if a tangled optional cycle is rejected: break the cycle
  (most such webs resolve to nothing anyway).

- **BREAKING (spec fix): a surrogate-pair escape in a quoted string is one
  character** ([xx.hocon#134](https://github.com/o3co/xx.hocon/issues/134)).
  `a = "\uD83D\uDE00"` now gives the one character U+1F600, as in Lightbend.
  It gave two lone UTF-16 code units, which UTF-8 cannot encode, and which did
  not match the same character written raw (`${x."\uD83D\uDE00"}` failed to
  resolve against the key `"😀"`). This applies wherever a quoted
  string can appear: values, keys, `${"..."}` paths and `include "..."`. An
  unpaired surrogate is still kept as a lone code unit (S1.2.6).
  **Workaround**: none is needed to read the character; code that compared a
  value with the two code units compares it with the character instead.

### Fixed

- **BREAKING: number text past the range is a `ConfigError`, never `inf` or a
  bare Python error** ([#72](https://github.com/o3co/py.hocon/issues/72),
  [#108](https://github.com/o3co/py.hocon/issues/108)). HOCON has no Infinity
  (S1.4, E19). This is about text that `parse` accepts as a string, such as
  the quoted `"1e999"` or the unquoted `-.5e999`.
  - **`inf` becomes an error.** `get_number`, `get_float` and `decode` to
    `float` returned `inf` for `"1e999"`; they now raise `ConfigError`, like
    `get_duration` and `get_bytes` already did. `decode` to an `Enum` no
    longer matches a member valued `inf`, and `as_number` returns `None`.
    To keep reading such text, use `float(config.get_string(path))`.
  - **Bare Python errors become `ConfigError`.** `get_int` on `"1e999"`, and
    `get_float` or `decode` to `float` on an integer past the float range
    (400 digits), raised `OverflowError`. Any numeric read of an integer past
    Python's limit on integer digits (4300 by default) raised `ValueError`.
  - **Zero padding no longer counts toward that limit.** An integer written
    with thousands of leading zeros raised `ValueError`, also from `get` when
    unquoted; it now reads as its value.

- **`decode` below a kept stack reads what the getters read**
  ([py.hocon#89](https://github.com/o3co/py.hocon/issues/89)): on a Config
  resolved with `allow_unresolved`, `decode(int, "b.x")` raised
  `NotResolvedError` for a scalar that `get_int("b.x")` reads through a kept
  stack's top object (Lightbend's getter reads it too). It now decodes that
  scalar. A path the getters report as not resolved is still
  `NotResolvedError`.

- **A look-back that rebuilds an object resolves instead of recursing without
  bound** (resolution-model §6.1 / §11 J8 [o3co], round 3,
  [xx.hocon#150](https://github.com/o3co/xx.hocon/pull/150)). A reference
  that the resolver creates in place of a child of a substituted object is
  now one cycle marker however often it is created, so `x = ${?d.k}`,
  `d = {k = ${?d.k} [1]} ${?a}`, `d.k = [${?c}]`, `d = ${?d}` gives
  `{"d": {"k": []}, "x": []}`, as Lightbend 1.4.10 (before, a `ParseError`
  from the nesting guard). **BREAKING** on J8's cost
  ([xx.hocon#149](https://github.com/o3co/xx.hocon/issues/149) tracks
  Lightbend parity): `p = ${?d.k}`, `d = {k = [1]} ${?p}`,
  `d.k = ${?zz}`, `d = ${d}` is a cycle error, and with `d = ${?d}` it
  leaves `p` out, where Lightbend gives `p = [1]`. py 1.14.x gave
  `{"d": {}}` on both, dropping the values silently. **Workaround**: write
  the value without reading it back through `d`.
- **Resolution cost bounds** (resolution-model §10.2 items 6–10, round 3):
  writing one key N times or adding N keys to one object no longer copies on
  every write (28,000 writes: 2.8 s → 1.0 s; 16,000 keys: 25 s → 0.7 s);
  aliases written twice (`t_i = ${t_(i-1)}`, twice per level) of an *inert*
  value (a scalar, a document list, a resolved list, an object holding only
  such values) no longer double the work per level (n = 100 never finished;
  now 0.02 s): an inert entry already folded is skipped, while any other
  entry, and every entry once a kept value is met, is folded again, so no
  value changes (resolution-model §10.2 item 9, xx.hocon#150). A chain of
  aliases of an object holding a substitution, a look-back or a concatenation
  stays exponential (an accepted cost, xx.hocon#156). One reader of an n-level
  path looks each level up once (n = 1,600: 29 s → 0.1 s); and overlays and
  restricted objects answer their key list and "carries ignored fallbacks"
  without building a field map.
- **A document list met twice in one fold is folded once** (resolution-model
  §11 J10 [o3co]). `d = ${a.x}` / `c.y.x = [${?a.x}]` / `a = ${c.y}` /
  `c = ${?c}` / `a.x = {y = 1}` gives `c.y.x = [{y: 1}]` (Lightbend `[]`);
  the same with `d = ${a}` gives `[]`, as Lightbend.
- **`Config` methods raise a typed error, not a bare `RecursionError`, past
  the interpreter's stack.** `resolve()` and `resolve_with()` raise
  `ResolveError` (a substitution chain of thousands of links read from its far
  end, or a receiver or source thousands of levels deep, whose conversion
  before the resolve was not guarded); `with_fallback`, the getters, `[]`,
  `in`, `==`, `to_object`, `decode` and `render_hocon` raise `ConfigError`.
  Each method is guarded as a whole. `parse()` already raised `ParseError`
  there, and `from_map` `ConfigError`. The format adapters raise
  `AdapterError` at every depth: the TOML adapter let `tomllib`'s
  `RecursionError` escape (from about 330 levels of inline tables), the JSONC,
  TOML and YAML adapters raised `ConfigError` instead of `AdapterError` where
  only the conversion to a Config overflowed (deeply nested objects, from
  about 500 levels), and the YAML adapter reported its parser's own
  "maximum recursion depth" text.
- **BREAKING (extra-spec E8, xx.hocon#140): an unquoted run that starts with
  `-.` is text, not a number**, as in Lightbend 1.4.10 (lightbend/config#861)
  — the same as a run that starts with `.`. Lightbend 1.4.9 and earlier, and
  py releases before this one, read `-.5` as `-0.5`. This applies wherever a
  run starts with `-.`: values, keys, concatenations, arrays and unit values.
  `a = -.5` is now the string `"-.5"` (was the number -0.5); so are `-.5e3`
  (was -500.0) and `-.5e999` (was an overflow error). `a = -.5e+3` is now a
  parse error (was -500.0): the run is not a number and contains `+` (E8 step
  4). So are `a = x -.5e+3` (was the string `"x -.5e+3"`), `a = -.5e+3ms` and
  the key `-.5e+3 = 1`. `get_float` still reads the string `"-.5"` as -0.5.
  Every other number reads as before (`-0.5`, `-5.`, `-1.5e+3`). Workaround:
  write the leading zero, `a = -0.5`.
- **BREAKING (spec fix, S1.2.4): a raw control character inside a quoted
  string is a parse error ([xx.hocon#130](https://github.com/o3co/xx.hocon/issues/130)).**
  A raw C0 control character (U+0000–U+001F) inside a double-quoted string is
  now a `ParseError`, as JSON and Lightbend reject it. Only a raw newline was
  rejected before; a tab, CR, U+0001, U+001F or NUL was accepted. This applies
  wherever a quoted string can appear: values, keys, `${"..."}` paths and
  `include "..."`. The error names the character and points at it:
  `unescaped control character U+0009 in quoted string; use a backslash
  escape (\u0009)`.
  **Workaround**: write the character as an escape (`\t`, `\r`, `\b`, `\f`
  or `\u0001`). For a value, a triple-quoted string (`"""..."""`) also
  works, since it keeps control characters verbatim. Unquoted strings,
  DEL (U+007F) and C1 (U+0080–U+009F) are unchanged and still accepted.
- **`render_hocon` escapes every C0 control** (xx.hocon E18 decision 5), in
  values and keys, using the five short forms `\b \f \n \r \t` and lowercase
  `\u00xx` for every other U+0000–U+001F. LF, CR and TAB were already written
  as `\n \r \t`; the other C0 controls were written raw, which the parser now
  rejects. A multi-line value is triple-quoted only when its only C0 characters are LF
  and TAB. A key is never triple-quoted (an LF in a key is written as `\n`):
  before, a key holding LF was triple-quoted, which no release up to 1.14.x
  reads back.
  DEL and C1 are still written verbatim.
- **The error for a reserved `+` points at the number run's first `+`**, as in
  go and rs ([ts.hocon#244](https://github.com/o3co/ts.hocon/issues/244)):
  for `a = 1e+5.5` or `a = 1e+5-` the `ParseError` gave the column where the
  run starts, and for `a = 1e+5+5` the second `+`. The message and what is
  rejected are unchanged. An unexpected substitution after a root array is now
  named as it is written (`'${?a.b}'`, was `'a.b'`).

## [1.14.6] - 2027-01-01

**Patch.** Overriding several keys of one object from the environment no
longer loses the defaults of the variables that are not set. A config that had
lost a default this way gets it back, so its values can change. Not all such
cases are fixed: the entry below lists those that can still lose the default.
No API is added.

### Fixed

- **Overriding several keys of one object from the environment lost the
  defaults of the variables that are not set
  ([#64](https://github.com/o3co/py.hocon/issues/64)).**

  ```hocon
  db { host = localhost, port = 5432 }
  db.host = ${?DB_HOST}   # unset
  db.port = ${?DB_PORT}   # unset
  url = "jdbc://"${db.host}":"${db.port}
  ```

  gave `jdbc://:5432`, and `db.host` was gone; it is now
  `jdbc://localhost:5432`, as in Lightbend and go.hocon. A value that is lost
  no more can also show where the config had come to rely on its absence.
  These cases can still lose the default, until the resolution model of
  [xx.hocon#67](https://github.com/o3co/xx.hocon/issues/67) replaces this one:
  - the same key is overridden twice (`db.host = ${?A}`, `db.host = ${?B}`);
  - the default is an object or itself built from a substitution;
  - the override's path starts with a root key of the config
    (`db.host = ${?env.host}` in a config with an `env`);
  - the override comes after an `include` in the same file.

## [1.14.5] - 2027-01-01

**Patch.** Some configs silently got a wrong value: most notably, what `b =
${x}` gives was lost when two or more later lines such as `b.c = 1` added to
`b`. If that `${x}` has no value, such a config now fails, as in Lightbend,
instead of loading without it. Not all such cases are fixed: other merges of
three or more values can still lose the lowest
([xx.hocon#125](https://github.com/o3co/xx.hocon/issues/125)). Nested
objects merged over each other no longer take time and memory that double
with every level of nesting, which let a small file exhaust the memory.
Where the objects hold substitutions, a document that needs too much of this
work now fails with a `ResolveError`. No API is added.

### Fixed

- **Nested objects merged over each other could take time and memory that
  doubled with every level of nesting.** Each merge kept a full copy of the
  lower object, with the copies already inside it. A file of 20 lines such as
  `a.b.….k1 = 1`, 20 levels deep, took minutes and gigabytes. Previous values
  are now shared, and an object that holds no substitution (and no
  concatenation of objects or lists) keeps none, so such files load at once.
  Other objects still need their previous values. A document that needs too
  many of them now fails with a `ResolveError` (`too many overridden values to
  resolve`), normally within seconds, instead of running on. At ten levels of
  nesting, 60 lines that each hold a substitution load faster than before.
- **`b = ${x}` was lost when two or more later lines added to `b`.** With
  `x = { k = 1 }`, the lines `b = ${x}`, `b.c = 1` and `b.d = 2` gave
  `{ c = 1, d = 2 }`; `k` is now there too. If `${x}` has no value, resolving
  now fails, as it already did with one such line. This covers later lines
  without substitutions; other merges of three or more values can still lose the
  lowest ([xx.hocon#125](https://github.com/o3co/xx.hocon/issues/125)).
- **A value had a wrong reference path when its file was included under a
  key.** With `b = 1`, `a = [${?b}]`, `a = ${a}${a}`, `a = ${a} [2]` in the
  included file, `a` was `[2]`; it is now `[1, 1, 2]`, as without the include.
  A previous value used twice had the include's key put before its paths
  twice, so a reference was missing, failed, or read another file's key.
- **An overridden value could still be read after the object around it was
  replaced.** `out = ${?p.q.r}` still read `p.q.r = 1` after `p.w = 5` and
  `p.q = v`; a required `${p.q.r}` is now an error there. If the object
  around it (`p`) holds a substitution, the old value is still read.
- **An object written in several lines** no longer leaves its first lines
  behind as a saved value, which corrects two more cases:
  - `log.copy = ${log}` after `log.log.level = 1` and `log.log.file = 2` read
    the old value of the inner `log` (`{ level = 1 }`); it now reads the outer
    one.
  - An unresolved receiver with `a.x = 1` and `a.y = 2` lost what `a = ${d}`
    below another `a` object in the fallback gives. If that `${d}` has no
    value, resolving now fails, as it already did for `a.x = 1` alone.

## [1.14.4] - 2026-11-30

**Patch.** A stray `}` at the top level of a document without root braces is
now a `ParseError`, as in Lightbend, instead of silently dropping the rest of
the document (#83). Only malformed input changes: every valid config reads
the same.

### Fixed

- **A stray `}` at the top level of a document without root braces
  silently dropped the rest of the document
  ([#83](https://github.com/o3co/py.hocon/issues/83)).** `a = 1` / `}` /
  `b = 2` loaded as `{"a":1}` with no error; `a = [1]}[2]`, `a = 1}`,
  `a = foo}bar` and a leading `}` also loaded with everything after the `}`
  dropped. ts.hocon and go.hocon already rejected these. The root's field
  loop stopped at the `}`, and nothing checked that it had reached the end of
  the document. Such a document is now a `ParseError` `unbalanced close
  brace '}' with no open brace`, as in Lightbend, at the position of the `}`.
  This applies to included files too. Documents with root braces were
  already checked and are unchanged. Only malformed input changes: every
  valid config reads the same.

## [1.14.3] - 2026-11-28

**Patch.** A substitution cycle written twice (`a = ${?b}` / `b = ${?a}`,
twice) no longer fails with a recursion-limit `ParseError`; it resolves as
Lightbend does (`{}` for the optional form, a `ResolveError` for the
required one), and resolution after a cut cycle is bounded in work and
value size (the counterpart of go.hocon#218 / rs.hocon#199). Every config
that loaded before reads the same.

### Fixed

- **A substitution cycle written twice raised a `ParseError`** instead of
  resolving (py counterpart of go.hocon#218 / rs.hocon#199, where it crashed
  the process). For `a = ${?b}` / `b = ${?a}` written twice, the resolver
  re-entered a key's saved prior forever until the recursion limit turned it
  into "input is nested too deeply … or contains a cycle". A re-entry in an
  unchanged resolver state is now treated as a cycle that cannot be broken:
  an optional substitution is nonexistent and a required one is a
  `ResolveError`, as in Lightbend (`{}` and `UnresolvedSubstitution` for the
  input above). The state is the in-progress keys, the S13a.12 prefix-prior
  guard, the relevant part of the field path, the concatenations being
  resolved and the scope.
- **Two new errors bound what such a cycle may still cost** once the guard
  has cut it, where a cycle through nested objects can otherwise nest its
  value exponentially or keep branching: `resolved value too large: <path>
  keeps growing (a cycle through nested objects?)` and `substitution cycle
  too complex to resolve: ${<path>}`. Neither applies before a cut, so an
  acyclic config, however large or deeply nested, is never limited.
- No config that loaded before was found to read differently, over ~160,000
  generated and corpus inputs compared against the previous release; this is
  measured, not proven. Some inputs that hit the recursion limit (a cycle
  through string concatenation, for example) now return a value that still
  differs from Lightbend's. Getting those right is the resolver redesign in
  o3co/xx.hocon#67 / #125, which replaces this interim guard.

## [1.14.2] - 2026-10-17

**Patch.** An opt-in `require_unit` option on the `Duration` / `Bytes` markers,
and a new `PeriodUnit` marker, refuse a value that does not name its unit
(xx.hocon E22). Without the option nothing decodes differently.

### Added

- **`require_unit=True` on the unit markers (ts.hocon#233 parity).** A bare
  number or a string of the number alone reads in the default unit (ms, bytes,
  days), so a key migrated from `ttl-seconds = 30` to `ttl = 30` silently
  becomes 30 ms. `Annotated[int, hocon.Duration("s", require_unit=True)]`
  (and `hocon.Bytes(..., require_unit=True)`) makes the unit part of the
  field's contract: a number (`ttl = 30`, `1e3`) or a string without a unit
  (`"30"`, as an environment variable gives it) is a `ConfigError` at the key,
  or a Pydantic validation error at the field — `duration must name its unit
  at ttl`, without the value. `30s`, `"30 s"`, `"1e3ms"`, `64KiB` read as
  before, and a value that does not read keeps its own error (the reader runs
  first). Whether a unit is named is decided by the readers' own split. The
  option is keyword-only and off by default; the getters have none.
- **`hocon.PeriodUnit` marker.** `Annotated[hocon.Period, hocon.PeriodUnit()]`
  reads a period with `get_period`'s rules in both decode paths — the first
  way to read a HOCON period in a Pydantic model — and
  `PeriodUnit(require_unit=True)` refuses a bare integer (`7`, `"7"`), which
  would otherwise be days. A plain `Period` field in a dataclass reads as
  before.

## [1.14.1] - 2026-10-16

**Patch.** `Config.decode` reads an `Enum` field the way the getters do (an
env-var `"8080"` for an `IntEnum`), and the README states that a Pydantic
model does not read a numeric-keyed object as a list (#56). No value that
decoded on 1.14.0 changes.

### Fixed

- **`Config.decode`: an `Enum` field reads a value the way the getters do.**
  An `IntEnum` field given a string, such as an env var (`port = ${PORT}` with
  `PORT=8080`) or a quoted `"8080"`, failed with `invalid Port`, though
  `get_int` and Pydantic read it; and a literal `5` did not match a member
  valued `"5"`. A member is now looked up by value as written, then by name
  (both as before), then by value through the scalar's number, boolean, and
  text readings. A coerced reading is tried only when some member's value is
  of its kind, and never crosses between booleans and numbers (`"yes"` does
  not match a member valued `1`), so an Enum whose values are all strings (and
  its `_missing_` hook) is only asked about strings. Values that decoded
  before decode to the same member.

### Documented

- **`Config.decode`: a numeric-keyed object is not a list in a Pydantic
  model.** The README now states that a Pydantic `list[...]` field refuses a
  numeric-keyed object (`xs { "0" = 5 }`), which the dataclass path and
  `get_list` read as a list (S15), and gives the workarounds. A fix is tracked
  in [#56](https://github.com/o3co/py.hocon/issues/56).

## [1.14.0] - 2026-10-16

A minor release that contains breaking spec fixes (marked **BREAKING**
below): `+` is reserved outside quotes; non-ASCII digits are text; fractional
byte sizes truncate toward zero and read as `int` in bytes; unresolved values
raise `NotResolvedError` from `get` / `[]` / `to_object` and the Mapping view;
overflowing byte sizes and `timedelta`s raise `ConfigError` instead of
`OverflowError`; a literal past the double range is a parse error.

### Added

- **Exponent forms in unit values (extra-spec E20, xx.hocon#111).** The
  number part of a duration or byte size may carry an exponent, as in
  Lightbend: `"1e+5ms"` is 100000 ms, `"1.5e2s"` 150000 ms, `t = 1e3` 1000 ms,
  `"2E2KiB"` 204800 bytes, `"1e-3kB"` 1 byte (exact product, then E20's
  truncation / single rounding). These used to be invalid. A value far past
  any range (`"1e400s"`, `"1e400B"`) is an overflow error and one that
  certainly rounds to nothing (`"1e-400s"`) is 0, decided from the exponent
  without big-number work. A malformed number part (`"1e3.5ms"`) stays
  invalid, and periods stay integer-only (`"1e2d"` is an error).

- **Unit markers for typed decoding (xx.hocon#102): `hocon.Bytes(unit="B")`
  and `hocon.Duration(unit="ms")`.** `Annotated[int, hocon.Bytes()]` reads a
  byte size (`64KiB`) and `Annotated[timedelta, hocon.Duration()]` /
  `Annotated[float, hocon.Duration("s")]` a duration (`30m`) with the getters'
  rules, in `Config.decode` dataclasses and in Pydantic v2 models (through
  `__get_pydantic_core_schema__`; pydantic is still never imported unless
  Pydantic asks for the schema). Errors carry the key path; constraints stay
  in the annotated type. A marker acts only on the values `Config.decode`
  reads from a config: constructing a model or validating its own dump leaves
  values as they are. In Pydantic models a number reads through its value
  rather than its source text, which differs only for an unquoted number with
  more significant digits than a float holds, and for an unquoted `-0`.
  The readers behind the markers live in `hocon.coerce`, an internal module:
  they are not public API and may change in any release.

### Fixed

- **BREAKING (spec fix, S8.1 / E8): `+` is reserved outside quotes.** An
  unquoted value or key that contains `+` is now a `ParseError`
  ("reserved character '+' outside quotes"), as in Lightbend and go.hocon,
  instead of being read as text: `a = 1e+x` (fixture us15, E8 step 4),
  `a = 1+2`, `a = 1.2.3+build`, `a = abc+`, `a = foo+bar`, `a = +1`,
  `a+b = 1`, a number run that is not a number (`1e+5.5`), and `a = .5e+3`
  (a number cannot start with `.`, so that `+` is not an exponent sign). The only `+`
  left outside quotes is the sign of a number's exponent (`1e+5`,
  `-1.5E+3`; `1e+5ms` stays the string "1e+5ms"), and `+=` is unchanged.
  A numeric key written directly before `+=` (`1+= 2`) is an error for the
  same reason (the number run takes the `+`, as in Lightbend).
  **Workaround:** quote a value that needs a literal `+` (`a = "foo+bar"`,
  `"a+b" = 1`), and put a space before `+=` after a numeric key (`1 += 2`).

- **BREAKING (spec fix): numbers use ASCII digits only.** An unquoted value with a non-ASCII
  digit (`a = 1٥`) is now the string it reads as, as in Lightbend, instead of
  a number (`15`); `get_number` on such text raises `ConfigError` as for any
  string. Workaround: write numbers with ASCII digits.

- **Resolved paths read and unresolved values raise `NotResolvedError` (E12
  decision 12).**
  - After `resolve(allow_unresolved=True)`, a subtree that did resolve now
    reads normally: `get_config` / `get_value` used the pre-resolve tree and
    raised for it while another part stayed unresolved.
  - A substitution left inside an array (`a = [1, ${y}]`) is now seen:
    `is_resolved()` was `True` after a partial resolve and the getters
    crashed with `AttributeError`.
  - **BREAKING:** on an unresolved config, `get(path)`, `config[path]` and
    `to_object()` raise `NotResolvedError` for an unresolved path instead of
    treating it as absent (`get` returned the default, `to_object()` dropped
    the key). Absent paths still return the default / raise `KeyError`.
  - **BREAKING:** the Mapping view of an unresolved config lists every key:
    iteration, `len`, `keys()` and `in` include unresolved keys (they used to
    vanish, so `cfg == {...}` could compare equal without them), and reading
    their values — `items()`, `values()`, `dict(cfg)`, `==` — raises
    `NotResolvedError`. `has(path)` is `True` for a path whose value is
    unresolved and never raises (the cross-implementation rule; Lightbend's
    `hasPath` throws); `in` raises for a path below an unresolved value.

- **A duration past the float range is an error (extra-spec E21).**
  `get_duration` (and decoding into `int` / `float` with `Duration`) raises
  `ConfigError("duration overflows the representable range …")` (a
  `ValidationError` with that message in Pydantic models) instead of
  returning `inf` / `-inf` — for `10^400` days and `"1<400 zeros>.5d"` alike
  (fixtures ud12 / ud13). Decoding into `timedelta` already raised past its
  own range.

- **Duration and byte-size conversions are exact in decimal (extra-spec
  E20).** `get_duration` / `get_bytes` (and decoding) compute the unit
  conversion in `Decimal` and round to `float` once, so `1.001s` is `1001.0`
  ms rather than `1000.9999999999999`, and `1.1MB` read in `KB` is `1100.0`.

- **BREAKING (E20): a fractional byte size truncates toward zero after the
  exact product**, like Lightbend's `BigDecimal.toBigInteger`, instead of
  rounding half-even: `1.0009kB` is `1000` bytes (was `1001`), and
  `0.001EiB` is `1152921504606846` (was `…847`). The truncation now also
  applies before converting to a requested output unit (`get_bytes(p, "KB")`
  reads `1.0009kB` as `1.0`, was `1.0009`). A byte size read in bytes (the
  default unit) is now always an `int`; a value without a unit used to come
  back as a `float` (`1024.0`, now `1024`). The product stays exact for any
  number of digits, and a count of `1e16` or more is rejected as overflow
  before any big-number arithmetic. Fixtures ub07 / ub08.

- **BREAKING: `get_bytes` reports an overflowing byte size (`10PB`) as a `ConfigError`
  carrying the key path**, like its other failures, instead of leaking a bare
  `OverflowError`. Code that caught `OverflowError` should catch
  `ConfigError`.

- **BREAKING: decoding a `timedelta` past its range (`1000000000000 days`)
  raises a `ConfigError` carrying the key path** instead of a bare
  `OverflowError`; code that caught `OverflowError` should catch `ConfigError`.
  A boolean decoded into `timedelta` / `Period` now reports `expected
  duration at <path>, got boolean` (the getters' wording) instead of
  `invalid duration at <path>: 'true'`.

- **BREAKING (extra-spec E19, xx.hocon#97): a numeric literal whose magnitude
  overflows the double range (`1e999`) is now a parse error** instead of
  silently becoming `inf` — a value HOCON cannot render or re-parse as a
  number (Lightbend's own render → re-parse turns it into the string
  `"Infinity"`). This aligns py with go, which has always errored here; a
  deliberate, documented divergence from Lightbend. Underflow (`1e-400`) still
  reads as `0`. Workaround for configs that carried such a literal as data:
  quote it (`a = "1e999"` stays a string).

## [1.13.0] - 2026-08-19

### Fixed

- **`parse_file` no longer folds CR/CRLF to LF.** Python's default
  universal-newline text mode translated every lone CR and CRLF to LF before
  the lexer ran, silently corrupting triple-quoted string content read from
  files (S9.2 requires it verbatim; the sibling implementations read bytes
  and never had this hazard). The reader now opens with `newline=""`.
  Surfaced by the shared tq04 fixture.

- **BREAKING (spec fix, S21.2–S21.4): byte-unit case now matches the
  Lightbend reference exactly.** The kilo-decimal spelling is `kB` — `KB`,
  `kb` and every other case variant the old case-insensitive fallback and
  lowercase alias rows accepted (`Megabytes`, `mB`, `kiB`, …) are now
  errors, matching typesafe-config's case-sensitive table (probe
  2026-08-18). The bare byte unit (`B`/`b`) and single-letter `-Xmx` forms
  keep both cases, as Lightbend does. Part of the four-impl units audit.

- **BREAKING (spec fix, S9.2): a triple-quoted string whose content starts
  with a newline now preserves it** (`"""<LF>hello"""` → `"\nhello"`, was
  `"hello"`). The ported lexer stripped the leading newline; the Lightbend
  reference preserves every character between the quotes (probe 2026-08-18).
- **BREAKING (spec fix, S13.12): an undefined optional substitution in array
  element position is now omitted** (`[1, ${?missing}, 3]` → `[1, 3]`, was
  `[1, None, 3]`). Spec HOCON.md L635 and the Lightbend reference both drop
  the element. A literal `null` element is unaffected.
- `get_duration` now accepts the bare `nano`/`nanos`, `micro`/`micros`, and
  `milli`/`millis` unit aliases (S19.1–S19.3) — part of the spec's unit lists
  and accepted by Lightbend, previously missing from the table.
- `get_bytes` now accepts the full spec unit set (S21.2–S21.4): decimal
  `PB`/`EB`/`ZB`/`YB` with their long forms, binary `PiB`–`YiB` with long
  forms, two-letter `Ki`–`Yi`, and single-letter `Z`/`z`/`Y`/`y`. Magnitudes
  at or above 2^53 bytes still raise the documented overflow guard — note the
  exception-type shift for those spellings: values like `"1EB"` previously
  raised `ConfigError` (unknown unit) and now raise `OverflowError` (the
  guard), which is not a `ConfigError` subclass.

- **BREAKING (spec fix, S13a.12): a substitution whose target lies inside the
  field being defined (`foo : ${foo.a}`) now resolves against the field's
  "below" value — the merge of the stack beneath the substitution — instead of
  the final tree.** The spec example `foo:{a:{c:1}}; foo:${foo.a}; foo:{a:2}`
  now yields `{a:2, c:1}` (was `{a:2}`, dropping `c`), and the two-layer form
  now resolves instead of erroring. A required prefix self-ref with nothing
  below errors with the undefined classification; an optional one vanishes
  transparently. Found by a cross-impl probe — all four siblings shared the
  gap and the fixes land in lockstep with ts.hocon.

### Added

- `hocon.adapters.json5` — JSON5 ingestion (spec F3.3). The accepted grammar is
  JSON5 1.0.0 as defined by the reference implementation (the `json5` npm
  package, the dialect owner), read by a hand-rolled scanner and
  recursive-descent parser — zero new dependencies, so the base install stays
  pure stdlib. Where the mapping spec is stricter than JSON5, the spec wins:
  hex and decimal integers must fit in int64 (F0.5), `Infinity`/`NaN` in every
  spelling are errors (F0.6), an unpaired `\uXXXX` surrogate is an error and a
  valid pair combines (F3.5), and duplicate keys follow HOCON semantics —
  objects merge, otherwise last-wins (F0.7). U+2028/U+2029 terminate `//`
  comments (deliberately unlike jsonc, whose dialect owner ends comments at
  LF/CR only). Ported in lockstep with go.hocon#193 and the ts/rs siblings.
- `Config.render_hocon()` — renders a resolved Config back as HOCON text
  (E18). The correctness contract is the round trip, not the byte format:
  `parse(render_hocon())` yields the same value tree, with a scalar quoted
  whenever leaving it bare would re-parse as a different type (a string
  `"8080"` stays a string, `${…}` look-alikes stay literal). Root fields are
  emitted braceless, nested objects as `key { … }`, arrays newline-separated,
  two-space indent; multiline strings are triple-quoted when lossless. An
  unresolved Config raises `NotResolvedError`. Lockstep with go.hocon v1.11.0
  `RenderHOCON` (the reference implementation) and the ts.hocon / rs.hocon
  ports; verified against the shared xx.hocon `emitter-roundtrip` corpus
  (rt01–rt10, synced by `make testdata`).
- `Config` now implements `collections.abc.Mapping` over its top-level keys:
  `cfg[path]` (`KeyError` when missing), `path in cfg`, iteration, `len(cfg)`,
  `dict(cfg)`, `**cfg`, and the `items()` / `values()` views. `cfg[path]` and
  `path in cfg` accept dotted path expressions in addition to literal top-level
  keys; a literal key containing a dot wins over path traversal so iteration →
  indexing always round-trips.
- `Config.get(path, default=None)` — the `default` is returned when the path is
  absent. An explicit HOCON `null` is a present value and decodes to `None`
  (it does not fall back to the default), matching `dict.get`.
- `Config.decode(cls, path=None)` — typed decoding into user-defined types,
  mirroring go.hocon `Unmarshal` / `UnmarshalPath`. Dataclasses are built
  recursively from type hints with per-field key matching (an exclusive
  `field(metadata={"hocon": key})` alias, otherwise exact → kebab-case →
  camelCase; `"-"` skips), dataclass defaults for absent keys, an error for an absent
  key without a default, and extra keys ignored. Classes exposing
  `model_validate` (Pydantic v2) receive the decoded plain object wholesale.
  Supported hints: nested dataclasses, `list[T]` (S15 numeric-keyed objects
  included), `dict[str, T]`, `Optional[T]`, `Any`, `str` / `bool` / `int` /
  `float`, `Enum`, `datetime.timedelta` (HOCON durations), `Period`, and
  `Config`. `int` fields accept whole-number floats with wholeness derived
  from the decimal text (xx.hocon#56); HOCON `null` only decodes into
  optional fields (S17.6). Decoding an unresolved subtree raises
  `NotResolvedError`.

### Changed

- As a consequence of the `Mapping` base, `Config` equality is now value-based
  (two configs with equal decoded content compare equal, as does an equivalent
  plain `dict`) instead of identity-based, an empty config is now falsy, and
  `Config` is now unhashable — all matching `dict` semantics.
- `Config.has(path)` (and the new membership/indexing operations) now check the
  literal top-level key before path traversal. This changes behaviour for
  documents with a quoted top-level key containing a dot: given `"a.b" = 1`,
  `has("a.b")` was previously `False` (the argument was interpreted purely as
  a path) and is now `True`; when both the literal key and the equivalent
  nested path are defined, the literal key wins.

## [1.12.0] - 2026-07-31

Cross-impl release, coordinated to land at v1.12.0 across go.hocon / ts.hocon /
rs.hocon / py.hocon so the ecosystem stays on one version line.

**Minor, not patch, and the `.env` changes are BREAKING in both directions**:
the prefix filter now runs before validation (a file that used to fail may now
load), a variable name containing whitespace or `#` is refused (a file that used
to load may now fail), and "whitespace" is now the Unicode `White_Space`
property rather than `str.isspace()` — so a name containing one of
U+001C–U+001F is accepted where it used to raise.

The rest: a lone surrogate in JSONC is refused at parse time instead of failing
later at encode time, deeply nested input raises this library's own error rather
than `RecursionError`, coinciding sibling keys in YAML are an error rather than
last-wins, and `load()` no longer trusts caller-supplied value types.

The F-item spec these errors cite is now public at
[`xx.hocon/docs/format-ingestion-mapping.md`](https://github.com/o3co/xx.hocon/blob/main/docs/format-ingestion-mapping.md);
it previously lived in a private working scope.

The published version comes from the tag; `pyproject.toml` stays at `0.0.0`.

### Changed — `.env`: the prefix filter runs first, and names are validated (F1.7)

**BREAKING both ways**: a line the prefix discards is no longer validated (so a
`.env` that used to fail may now load), and a name containing whitespace or `#`
is now refused (so one that used to load may now fail).

Three things, all pinned by an amended spec F1.7 after cross-checking found all
four implementations behaving identically by accident
([xx.hocon#78](https://github.com/o3co/xx.hocon/issues/78)):

- **The prefix filter moves ahead of validation.** The value was parsed before
  the filter and the path mapped after it, so one check landed on each side —
  `BAD=x # y` failed even when the caller only wanted `APP_*`, while
  `OTHER__=x` was never checked at all. `load`'s contract already said which
  way this goes ("entries outside the prefix are never inspected", the F1.1
  principle); the two functions disagreeing was the actual inconsistency.
- **`export` may be followed by spaces or tabs.** Matching the literal
  `export ` missed a tab, so `export<TAB>FOO=bar` became the variable
  `export<TAB>foo` — a key nothing would ever look up, produced silently. Space
  and tab specifically, matching what this dialect already trims on the value
  side; anything else leaves `export` part of the name, where the rule below
  refuses it. A name that merely begins with `export` is still a name.
- **A name containing whitespace or `#` is an error.** F1.7's rule for values —
  an error naming the fix rather than a guess about the author's intent —
  applies to names too; both characters mean the line was mis-parsed.
  `FOO BAR=baz` and `FOO#x=1` used to become the keys `foo bar` and `foo#x`.
  Deliberately narrower than a POSIX name grammar, which would reject
  `APP_FOO.BAR` — a name F1.2 documents as valid.

### Fixed — `adapters.jsonc`: an unpaired surrogate loaded, then failed later

**BREAKING** (input previously accepted is now refused).

`jsonc.parse(r'{"a":"\\ud800"}')` returned a config holding a lone surrogate. A
Python `str` can hold one, which is why the stdlib decoder handed it back
without complaint — but it cannot be encoded as UTF-8, so the failure arrived
only when something wrote the value out, arbitrarily far from the parse that
admitted it ([xx.hocon#75](https://github.com/o3co/xx.hocon/issues/75)).

Now an `AdapterError` citing spec F3.5, which mirrors F2.8 — the rule the
`.properties` parser has enforced for exactly this reason since S23.6. Valid
surrogate **pairs** still combine into the astral codepoint, and keys are checked
as well as values: a key no lookup can match is worse than a value, not better.

The check runs on the decoded tree rather than on the source escapes, because a
surrogate arrives as a code point whatever spelled it, so one pass catches every
route in.

For the record on the other three: rs.hocon already refused, go.hocon was
silently substituting U+FFFD and now refuses, and **ts.hocon deliberately
accepts** — a JavaScript string is UTF-16 like Java's, the same S1.2.6-class
divergence F2.8 records.

### Changed — `adapters.env`: two small corrections to how a path is rendered in an error

Rendering is pinned as spec F0.10 so go.hocon, rs.hocon and py.hocon produce the
same text for the same key — the cross-language fixtures compare it
([xx.hocon#76](https://github.com/o3co/xx.hocon/issues/76)). This module was
already closest to the pinned rule, `json.dumps(..., ensure_ascii=False)` being
JSON string syntax; two things changed:

- **U+2028 / U+2029 are escaped.** JSON permits them raw and `json.dumps` left
  them raw, but they are line separators to enough log viewers and editors that
  a variable name holding one could break the very message reporting it — which
  is the reason the other control characters are escaped.
- **The bare-segment rule admits `A`–`Z`.** HOCON's own grammar accepts an
  uppercase key unquoted, and the same renderer serves adapters that do not
  case-fold, so quoting `A` was noise. Environment segments are folded before
  they reach here, so nothing changes for `env.load` itself.

The docstring's paste-into-a-getter framing is corrected too: measured, no
implementation's path parser decodes escapes inside a quoted segment, so
`"a\nb"` never addressed the key `a<LF>b`. The guarantee that matters for a
collision message — two different paths never render alike — is now pinned by a
test.

### Fixed — `adapters.yaml`: coinciding sibling keys were last-wins, not an error

**BREAKING** (input previously accepted is now refused; rename one of the two
keys — quoting only helps where it changes the key text, as `0x10` → `'0x10'`
does and `1` → `'1'` does not).

`yaml.parse("1: a\n'1': b\n")` returned `{'1': 'b'}`. The integer key and the
string key are distinct in the decoded dict but `_key_string` maps both to
`'1'`, so writing the second dropped the first's value with nothing to show for
it — the silent loss F5.3 exists to prevent. The same held for `1.0`/`'1.0'`,
`~`/`'null'` and `0x10`/`'16'`, at any nesting depth
([#24](https://github.com/o3co/py.hocon/issues/24)).

The collision is now an `AdapterError` naming both source keys and the path.
The check lives in the converter the nested formats share, but only YAML can
reach it: JSON and TOML keys are strings by construction. Merge keys are
unaffected — `<<: *defaults` bringing in a key the mapping then overrides is
resolved by ruamel before the adapter sees the tree.

Which forms coincide follows from ruamel's scalar resolution and is not aligned
across implementations (F5.1) — `1.0` gives `'1.0'` here and in rs.hocon, `"1"`
in go.hocon and ts.hocon. What is common is that a coincidence errors.

### Fixed — deeply nested input raised `RecursionError`, outside the documented error contract

**BREAKING** for one of the two halves (a mapped path over 64 segments is now
refused; nothing else changes about what is accepted).

`RecursionError` is not a type this library documents, so a caller writing
`except ConfigError` or `except AdapterError` did not catch it and the failure
escaped as an interpreter-level error from the middle of a parse
([#18](https://github.com/o3co/py.hocon/issues/18)). Four entry points reached
it, the cheapest from a **1493-byte variable name**.

Two mechanisms, because two different things can be too deep:

- **A name that maps to a path is capped at 64 segments** — an environment
  variable's `__` segments, a Properties file's dotted key. One name produces
  one arbitrarily deep chain, which is what made the input so small. rs.hocon
  caps the same mapping at the same number, so a name that mounts in one
  implementation mounts in the other. Over the limit is now an `AdapterError`
  (env) or `ParseError` (Properties) naming the depth and the limit.
- **A deeply nested document is not capped** — refusing a 65-level JSON file
  would be a claim about the format rather than about a mapping we invented.
  Instead `RecursionError` is turned into the error type the entry point's
  contract names: `AdapterError` from the adapters (including the `from_value`
  tree entry points, which skip the decoder), `ConfigError` from `from_map`, and
  `ParseError` from `parse`. That matters beyond tidiness, because the depth at
  which CPython gives out depends on how deep the *caller* already is: the same
  document could load from one call site and fail from another. The same guard
  covers a *cyclic* input structure — a dict that contains itself, handed to
  `from_map` — which from inside the handler is indistinguishable from depth, so
  the message names both shapes rather than asserting one.

### Fixed — `adapters.env`: `load()` trusted caller-supplied value types

`env.load("APP_", {"APP_N": 5})` reached the UTF-8 check with an `int` and left
as a bare `TypeError: 'int' object is not iterable`. `os.environ` cannot hold a
non-string, but the `env=` seam is public, and a value that got through would
give the config a type no real mount can produce — passing here and failing
against the real environment. Now an `AdapterError` citing F1.4.
([#19](https://github.com/o3co/py.hocon/issues/19), part 3.)

The other two parts of that issue are unchanged: cross-checking found go.hocon,
ts.hocon and rs.hocon behave identically, so they are a four-way question about
F1.7 rather than a defect here — see the issue for the measurements.

### Fixed — the F-item spec citations pointed at a document readers cannot open

The `hocon.adapters` package doc cited
`docs/specs/format-ingestion-mapping.md`, which is not in this repository — it
lived in a private working scope. The adapters raise errors that name items from
it (`(spec F0.5)`, `(spec F1.6)`), so anyone following a citation reached
nothing. The spec is now published at
[`xx.hocon/docs/format-ingestion-mapping.md`](https://github.com/o3co/xx.hocon/blob/main/docs/format-ingestion-mapping.md) and every citation points
there ([xx.hocon#81](https://github.com/o3co/xx.hocon/issues/81)). Error text is
unchanged; only the pointers move.

### Fixed — `.env`: "whitespace" in a name is the Unicode `White_Space` property (F1.7)

`_check_name` used `str.isspace()`, which is **not** the `White_Space`
property: enumerated over the whole codepoint space, it is `White_Space` plus
U+001C–U+001F (the C0 file / group / record / unit separators). A name
containing one of those four raised here and was an ordinary name elsewhere —
Go's `unicode.IsSpace` and Rust's `char::is_whitespace` are the property
exactly.

Whether a name is refused must not depend on which stdlib helper an
implementation reached for; this is the same argument F1.3 makes for ASCII-only
case folding. The spec now pins the property
([xx.hocon#81](https://github.com/o3co/xx.hocon/issues/81)) and this refuses
strictly less than before: `FOO<US>BAR=baz` now yields the key `foo<US>bar`
instead of raising. Everything `White_Space` covers — including U+0085 (NEL),
where JavaScript is the outlier in the other direction — is unchanged.

The behaviour being corrected has not been released; the name rule itself
arrived in this same unreleased window.

## [1.11.0] - 2026-07-26

### Fixed

- **Environment entries that are not valid UTF-8 leaked into config values
  (F1.9).** Python decodes `os.environ` with `surrogateescape` instead of
  failing, so undecodable bytes survived as lone surrogates: `${?VAR}` returned
  text like `'\udcff\udcfe'` rather than falling through to its default, and
  `env.load(prefix=...)` mounted such entries — undecodable *names* included,
  producing keys no lookup could match. Encoding any of it raises
  `UnicodeEncodeError`, always far from the parse that admitted it. Now, per
  F1.9: a substitution lookup treats an undecodable entry as **absent**
  (`${?VAR}` takes its default, `${VAR}` raises the ordinary unresolved error),
  and a **bulk mount errors** when the entry falls under the mounted prefix.
  The check runs after the prefix filter, so an undecodable variable elsewhere
  in the environment can never break an unrelated mount, and an entry the
  config never mentions is still never fatal. An explicitly supplied `env=`
  mapping is the caller's own data and is passed through untouched.
- **Integers outside the int64 range were accepted (F0.5).** HOCON integers are
  int64, but Python's `int` is unbounded and both `json` and `tomllib` decode
  arbitrary precision, so `jsonc.parse('{"a":9223372036854775808}')` and
  `hocon.from_map({"a": 2**63})` produced a config no sibling implementation
  can hold. `from_map` and the shared adapter leaf rule now raise
  (`ConfigError` / `AdapterError`) outside `[-2^63, 2^63-1]`. The bound itself
  is internal, as it is in ts.hocon — no new public API. **HOCON source text is
  deliberately different and stays as it is**: `a = 9223372036854775808` in a
  `.conf` file remains a double, following Lightbend's `Long`-then-`Double`
  fallback. A foreign format declares its integer type, so a value that cannot
  survive as an int64 is a defect in the mapping; HOCON text carries no such
  declaration (F0.5).
- **A leading UTF-8 BOM became part of the first key (F0.9).** A file saved by
  a Windows editor starts with U+FEFF, and `properties.parse_file` /
  `env.parse_dotenv_file` admitted it into the key: `a = 1` produced `"﻿a"`, so
  `get_string("a")` missed and the value was silently unreachable — plausible
  but wrong output, which this spec ranks as the worst failure mode. New F0.9
  requires the BOM stripped at every file-reading entry point, so all of
  `hocon.parse_file`, `include`'s default reader and the five adapter
  `parse_file` helpers now read as `utf-8-sig`. (The core parser already
  ignored U+FEFF mid-document, and `jsonc.parse_file` used to raise.)
  **The text entry points needed the same treatment**, which the first fix
  missed: `utf-8-sig` only covers reading a file, so a caller who decoded the
  bytes themselves still handed the BOM to `properties.parse` /
  `env.parse_dotenv` and got the unreachable key back. All five adapters now
  route their `parse` through one `strip_bom`, matching go.hocon, ts.hocon and
  rs.hocon; only a *leading* BOM is removed, and U+FEFF elsewhere stays data.
  Caught by the new cross-implementation fixtures
  ([xx.hocon#77](https://github.com/o3co/xx.hocon/pull/77)), where py.hocon was
  the only one of four failing `fi17-bom` and `fi51-bom`.
- **A literal `.` in an environment variable name became a path boundary
  (F1.2).** The env adapter joined the `__`-split segments with `.` and
  re-split on `.` while nesting, so `APP_FOO.BAR=v` produced
  `{"foo": {"bar": "v"}}` — the same shape as `APP_FOO__BAR` — and the pair was
  even reported as an F1.6 collision. Amended F1.2 pins the rule: only `__`
  creates hierarchy, so the mapped path is carried as a segment list end-to-end
  (collision detection keys on the segments themselves). `APP_FOO.BAR` now
  yields the single top-level key `"foo.bar"`, quoted-path addressable and
  coexisting with `APP_FOO__BAR`; genuine collisions such as `APP_A__B` vs
  `APP_a__b` still error, and their message now spells the path as HOCON would
  (`both map to "foo.bar"` vs `both map to a.b`) so the two cases are
  distinguishable. The same path serves `parse_dotenv`.
- **Environment variable names were case-folded with full Unicode rules
  (F1.3).** `str.lower()` maps `İ` (U+0130) to `i` + U+0307, while Go's simple
  mapping yields plain `i` — so `APP_İ` alongside `APP_I` was an F1.6 collision
  error in go.hocon and two coexisting keys here, for the same environment.
  New F1.3 pins ASCII-only folding (`A`–`Z` only, every other codepoint left
  alone), which all four implementations now share. Variable names are ASCII in
  every practical setting, so nothing else changes.
- **`.properties` silently dropped `__proto__`, `constructor` and `prototype`
  keys (F2.9).** A denylist ported verbatim from ts.hocon's first commit made
  `_set_nested` return without inserting, so `x.__proto__ = f` produced a
  phantom empty `x` object and the value was lost. A Python dict has no
  prototype, so the list protected nothing while causing data loss; new F2.9
  pins that these are ordinary keys everywhere. The denylist is removed — the
  keys are preserved with their values, at top level and nested, for both
  `adapters.properties` and `include "x.properties"` (the shared syntax
  layer). The env adapter nests through its own path and never dropped them.
- **JSONC comment stripping could fuse the tokens around a block comment
  (F3.2).** `strip_comments` replaced a `/* */` comment with the empty string
  (plus any contained newlines), so `{"a":1/*x*/2}` decoded as `{"a": 12}` and
  `{"b": tr/*x*/ue}` as `{"b": true}` instead of erroring. A comment is now
  replaced by whitespace — at least one space, with the contained newlines still
  preserved for line numbers — so the surrounding tokens stay separate and the
  malformed document fails the JSON decode as `AdapterError`.
- **A JSONC `//` comment terminated by CR silently deleted the following key
  (F3.2).** The scan looked for `\n` only, so a lone CR — a CRLF file whose
  line endings were split, or a classic-Mac ending — was comment body and the
  next line was swallowed. With the now-dangling comma stripped behind it the
  document stayed valid JSON, so `{"port": 8080, // c\r "tlsRequired": true}`
  loaded as `{"port": 8080}` with no diagnostic at all: the same silent-loss
  failure F3.2 exists to prevent, and a divergence from the dialect this
  adapter implements, where CR ends a comment. A `//` comment now ends at LF
  or CR. U+2028/U+2029 deliberately do **not** end one: `node-jsonc-parser`
  does not treat them as line breaks either, so a document reads the same here
  as in the editor that owns the format.

**Migrating from 1.10.0**: input that used to be accepted can now change shape
or raise. A variable name with a literal `.` that was relied on for nesting
(`APP_FOO.BAR` → `foo.bar`) must be respelled with the separator
(`APP_FOO__BAR`), or read through a quoted path (`cfg.get_string('"foo.bar"')`);
and a JSONC document where a block comment sat between two tokens
(`{"a": 1/*x*/2}`) now raises instead of silently decoding as `12`. An ingested
document carrying an integer beyond int64 (`{"a": 9223372036854775808}`) now
raises as well — decode it as a string or a float if the value is genuinely
that large. In the other direction, documents that used to lose data now load
fully: a key after a CR-terminated JSONC comment, and the first key of a
BOM-prefixed file, both reappear.

## [1.10.0] - 2026-07-25

### Added — format adapters for config owned by other programs

- **Properties, env, JSONC, TOML and YAML can now be mounted under a HOCON
  document**, so a `${...}` can reach into a file another program maintains
  (`hocon.adapters.{properties,env,jsonc,toml,yaml}`). The base install stays
  pure standard library: **TOML uses `tomllib`, which Python 3.11 ships**, so the
  only adapter needing a dependency is YAML, behind the `[yaml]` extra
  (`pip install hocon-parser[yaml]`). Plain JSON needs no adapter, HOCON being a
  JSON superset.
- Ingestion is AST-level — a document is decoded and built into a value tree via
  `from_map`, never rendered to HOCON text. A `${a.b}` in a mounted value stays
  literal. Parse the host document with `resolve_substitutions=False` before
  attaching the fallback.
- **YAML scalar resolution is the library's answer, not a guarantee here**, so
  `yaml.from_value` takes an already-decoded tree for a caller who needs a
  different library. `ruamel.yaml` is the default rather than the more widely
  installed PyYAML, which implements YAML 1.1 and resolves `no` to `False` — the
  Norway problem — along with `010` to 8.

### Fixed — `.properties` now accepts the whole java.util.Properties syntax (S23.5, S23.6)

- **Backslash continuations, escapes, and whitespace separators in a
  `.properties` file were mishandled**, and a continued line was dropped
  silently. `parse_properties` had implemented roughly the
  `key=value`-with-comments subset; `b\:c = 2` produced the key `b\` with value
  `c = 2`, and `a = one\` continued by `two` lost the second line. S23.5/S23.6
  were out-of-scope until [xx.hocon#73](https://github.com/o3co/xx.hocon/pull/73)
  brought them in.
- **Behavior change**: a value keeps its trailing whitespace, because Java skips
  whitespace before a value and never after it. A malformed escape raises
  `ParseError`. An unpaired surrogate is rejected: a Python `str` can hold one,
  but encoding it to UTF-8 raises, so accepting it would only defer the failure
  to serialization. The syntax layer is shared with `adapters.properties`.

### Fixed

- **Empty path segments rejected in key position (S11.7,
  [xx.hocon#68](https://github.com/o3co/xx.hocon/issues/68)).** `hocon.parse("a..b: 3")`
  now raises `ParseError` instead of silently collapsing to `{"a": {"b": 3}}`;
  likewise `.a: 3` (was `{"a": 3}`), `a...c: 4` (was `{"a": {"c": 4}}`),
  `a...c."": 4` and the nested form `o { a..b: 3 }`. HOCON.md L515-519 is
  explicit: an empty path element must always be quoted — `a."".b` is a valid
  three-element path, but `a..b`, or a path starting/ending with `.`, "is
  invalid and should generate an error". The **substitution** path lexer already
  enforced this (`${a..b}` / `${.a}` / `${a.}` all raised "empty segment in
  path"); only the **key** path parser diverged, because it dropped empty
  segments while splitting an unquoted token on `.`. It now rejects two adjacent
  periods inside one token (nothing can intervene without splitting the token,
  so the empty element is never fillable) and a leading period that is not
  serving as a separator for an already-open segment. Trailing dots were already
  rejected, and the E13 path-whitespace forms (`a .b`, `a . b`, `a. .b`,
  `a b. c`) are unaffected — the whitespace there *is* the segment content, so
  nothing is empty. `a."".b` (S11.6) remains legal. Pinned by
  `tests/test_issue68_path_empty_segment.py`; the error-fixture harness
  auto-discovers the xx.hocon `path-empty-segment/pe01–pe08` sidecars (pe07 is
  the `a."".b` must-succeed case) once synced.

- **Backtick rejected in unquoted strings (S8.1,
  [xx.hocon#68](https://github.com/o3co/xx.hocon/issues/68)).** `` a = `t` ``
  now raises `ParseError` instead of parsing as the string ``` `t` ```, as does
  a backtick in key position (`` `k` = 1 ``) or mid-token (``a = x`y``).
  HOCON.md L245-247 lists ``$ " { } [ ] : = , + # ` ^ ? ! @ * & \`` as forbidden
  outside quotes; every member was already rejected except the backtick, which
  was missing from the lexer's unquoted start/continue sets (the substitution
  path scanner had it all along). A backtick **inside** a quoted, triple-quoted
  or comment context stays ordinary content, and `(` / `)` remain deliberately
  unreserved (xx.hocon#34) — paren handling is untouched. Pinned by
  `tests/test_issue68_path_empty_segment.py` and the xx.hocon
  `unquoted-forbidden/uf01–uf04` fixtures (uf04 is the backtick-in-quotes
  must-succeed case).

## [1.9.0] - 2026-07-23

Cross-impl release coordinated to land at v1.9.0 across ts.hocon / go.hocon /
rs.hocon / py.hocon. Covers the two same-day spec corrections from
[xx.hocon#62](https://github.com/o3co/xx.hocon/pull/62) (S3.1 — empty document
parses to `{}`) and [xx.hocon#64](https://github.com/o3co/xx.hocon/pull/64)
(S3.5 — array-root document rejected with a type error), and ships the
`__version__` metadata fix and README badge additions from the previous cycle.
MINOR (not PATCH): sibling impls add public API surface in the same
coordinated cycle (rs `HoconError::Config`, go `ResolveError.Cause`/`Unwrap`)
and the error-taxonomy / empty-document behavior changes are
consumer-observable. The package version is tag-injected at build time (source
tree stays at the snapshot default).

### Fixed

- **Array-root document rejected with a type error (S3.5,
  [xx.hocon#64](https://github.com/o3co/xx.hocon/pull/64)).** `hocon.parse("[1,2]")`
  now raises `ConfigError` ("document has type array rather than object at file
  root", HOCON.md L989-991, with origin + bracket position) instead of `ParseError`
  "expected key, got lbracket". An array-root document is syntactically valid HOCON;
  the reference implementation parses it and rejects at the Config boundary
  (`Parseable.forceParsedToObject`, `ConfigException.WrongType`). The parser now
  parses the root array (malformed arrays and trailing content remain
  `ParseError`s); `parse_file` names the file in the array-root diagnostic via
  an internal S3.5-only origin fallback (deliberately NOT a global
  `origin_description` default, which would mis-attribute resolver errors
  originating inside included files to the top-level file). Include
  paths (file + package) raise `ResolveError` "included file has array at file
  root … (HOCON.md L993-994)" naming the **innermost** included source (the AST is
  checked at each parse site, so nested chains cannot accuse an intermediate
  file) — this also pins S14b.1 (previously 🤷). Net behavior is unchanged
  (array-root documents still error) — only the error class, layer, and message
  change. Pinned by `tests/test_spec_s3_5_array_root.py`; the error-fixture
  harness auto-discovers the xx.hocon `array-root/ar01–ar03` `.error` sidecars
  once synced.

- **Empty document parses to `{}` (S3.1 corrected,
  [xx.hocon#62](https://github.com/o3co/xx.hocon/pull/62)).** `hocon.parse("")`
  (and whitespace-only / comment-only / BOM-only input) returns an empty
  `Config` instead of raising `ParseError`. The S3.1 checklist item "Empty file
  is invalid (HOCON.md L130)" misread the L130-132 *JSON baseline* as
  HOCON-normative; the L134-136 brace-omission relaxation parses any document
  not beginning with `[` or `{` as if enclosed in `{}` — an empty document is
  therefore the empty object. Confirmed by the reference implementation
  (Lightbend's `"Empty document"` error is `ConfigSyntax.JSON`-only;
  `ConfigFactory.parseString("")` is a valid empty config in its own test
  suite). The ported `assert_non_empty_document` guard is removed
  (`_internal/parser/empty_check.py` deleted), along with the package-include
  zero-byte special-case and the #105 file-include carve-out — the rule is
  uniform on every path. The empty-file fixture group (ef01–ef06) joins the
  conformance and adapter corpora with its `{}` sidecars as normative. Pure
  loosening — no previously-valid input changes meaning; previously-rejected
  empty documents now succeed.

- `hocon.__version__` is now derived from the installed distribution metadata
  (`importlib.metadata.version("hocon-parser")`) instead of a hardcoded
  `"0.0.0"`, so it tracks the tag-injected release version. Falls back to
  `"0.0.0"` only when run from an uninstalled source tree.

### Changed

- README badges: added PyPI version / Python versions / CI / Codecov badges
  (matching the sibling implementations); the Python badge is now driven by the
  package's `requires-python`.

## [1.8.0] - 2026-07-16

Initial published release. The version is aligned to the sibling o3co
implementations (go.hocon / rs.hocon / ts.hocon, all at 1.8.0), which move in
lockstep — py.hocon enters that lockstep at parity rather than starting a
separate 0.x line. Distributed on PyPI as `hocon-parser` (imported as `hocon`).

### Added

- `tools/hocon_json.py` — differential-harness adapter registering py.hocon in
  xx.hocon's cross-impl driver (`generate/DifferentialDriver.java`). Parses +
  resolves a `.conf` and emits canonical JSON to stdout (via the oracle-aligned
  `_render_json_for_test` renderer, mirroring ts.hocon), or a single-line
  `{"__error__":{type,message}}` record + exit 3 on failure. `tests/test_hocon_json_adapter.py`
  runs it over the whole spec-corpus and asserts equality with the
  Lightbend-generated expected JSON (an in-repo oracle differential), plus
  CLI-contract and process-env-resolution checks. `ruff` now also lints `tools`.
- Conformance-corpus expansion — five new fixture harnesses closing the gap to
  the sibling test surface (full suite: 306 passed / 1 skipped / 4 xfailed):
  - `tests/conformance/test_error_fixtures.py` — 38 error fixtures
    (`-expected-error.json` + `.error` sidecars: subst-tokenize st-err,
    concat-errors, include-reservation, env-var-list, self-ref-lookback sr05,
    path-expr-whitespace pw06, …) with ts-parity error-class pinning; us15 is
    a strict-xfail tripwire for the `+`-reservation gap shared by all siblings
    (ts#73 / rs `#[should_panic]`).
  - `tests/test_units_default.py` — units-default ud/ub/un accessor fixtures
    at rs parity. Known cross-impl note: negative durations stay signed
    (Lightbend/go-faithful; rs rejects only because `std::time::Duration` is
    unsigned) — pinned both ways (passing signed test + strict-xfail rs
    tripwire on ud06).
  - `tests/test_deferred_resolution_fixtures.py` — all 31 E12 scenario-YAML
    fixtures (dr01–dr30 incl. dr11a/b) via a dependency-free purpose-built
    scenario loader, plus dr19/dr29 programmatic companions; consumes dr12 and
    dr17, which the sibling YAML runners skip.
  - `tests/test_properties_conflict_fixtures.py` — pc01–pc04 (S23.4
    object-wins, input-order independent).
  - `tests/test_include_package_fixtures.py` — ipk01–ipk14 E11 scenarios via
    the `package_resolver` kwarg (ipk03 N/A per E11 decision 3, as in ts).
- `Config.get_period` + `Period(years, months, days)` frozen dataclass —
  S20.1–S20.4 period accessor at rs.hocon parity (ts / go remain ➖ here):
  integer-only per Lightbend `Integer.parseInt` (fractional rejected, up03),
  bare numbers default to days (HOCON.md L1321), lowercase-only units
  (`d`/`day`/`days`, `w`/`week`/`weeks` folded into days, `m`/`mo`/`month`/
  `months`, `y`/`year`/`years`), negative periods permitted, i32-bounded.
- Initial parser implementation, ported from `@o3co/ts.hocon` with the same
  3-stage pipeline (Lexer → Parser → Resolver):
  - **Lexer** — full HOCON whitespace set, quoted / triple-quoted / unquoted
    strings, `${...}` / `${?...}` substitutions with the `[]` list suffix (S13c),
    path-expression whitespace tracking (E13).
  - **Parser** — objects, arrays, value concatenation, path expressions with
    space-concat (S10.8), `+=` append, `include` (bare / `file(...)` /
    `package(...)` / `required(...)`), `include` key-path reservation (S12.5).
  - **Resolver** — two-phase build/resolve, substitution resolution with
    self-reference lookback and chained-self-append folding (S13a, #118/#120),
    delayed object merge, env-var and env-var-list fallback (S13c), numeric
    object → array conversion (S15), `.properties` includes (S23).
  - **Config accessors** (rs.hocon-style snake_case): `get` / `get_string` /
    `get_number` / `get_int` / `get_float` / `get_boolean` / `get_duration` /
    `get_bytes` / `get_config` / `get_list` / `get_value` / `has` / `keys` /
    `to_object`, plus deferred resolution (`resolve` / `resolve_with` /
    `with_fallback`, E12) and `from_map` / `empty` value factories.
  - Duration / byte-size coercion with case-sensitive duration units (S19.8) and
    power-of-two single-letter byte abbreviations (S21.4).
- Conformance harness against the shared o3co/xx.hocon corpus: **134/134 spec
  corpus** and **14/16 Lightbend suite** (the 2 held-out fixtures reference JVM
  system properties `${?java.version}` / `${?user.home}` — every non-JVM parser
  caps at 14/16). At parity with go.hocon and rs.hocon.
- Project scaffold: package layout mirroring the sibling implementations, error
  type hierarchy (`ParseError`, `ResolveError`, `PackageLookupError`,
  `ConfigError`, `NotResolvedError`), and tooling (hatchling, pytest, mypy
  strict, ruff) with the `make testdata` corpus-sync target.
