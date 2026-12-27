# The pipeline in plain terms, with one worked example

A plain-language companion to `docs/methodology.md`. That document is the
rigorous account — diagrams, design decisions, threats to validity. This one
answers two questions directly: *what are the five parts, and what actually
happens to one request from start to finish?*

Everything below is real output from `runs/postfix.sqlite`, a 300-iteration
campaign run on 2026-12-26 against all 20 witnesses.

---

## The five parts

Each part hands exactly one thing to the next.

### 1. The brain — reads RFCs, writes grammar

70 specifications are cached locally in `rfcs/`, including 30 that are
obsoleted. Obsolete specs are kept on purpose: deployed parsers still
implement them, and the gap between a current RFC and the one a library was
written against is a source of disagreement, not a historical footnote.

A free, deterministic pass extracts ABNF and flags prose that two implementers
could read differently — permissive RFC 2119 keywords (SHOULD, MAY, OPTIONAL)
and vague phrasing. A paid pass asks a model which of those clauses genuinely
admit two implementations, and turns them into grammar rules with citations.

**This part has not yet been run against the API.** See
`docs/first-brain-call.md`.

### 2. The grammar engine — turns rules plus a seed into bytes

Derives a tree from the grammar, then mutates it, by one of two operators:

* **tree mutation** — regrow a subtree from the grammar
* **string mutation** — insert, replace or delete one byte

Both are a pure function of `(tree, count, key)`, where the key is
`(parent_id, child_id)`. That is what makes any input rebuildable from its
record, so a bug report can carry a recipe instead of a 4 KB blob.

### 3. The witnesses — 20 servers that only report

20 echo servers, 8 languages, 19 distinct body parsers (`witnesses/`). Each
parses with its framework's **default** parser and answers the same JSON
report: the fields it found, *in the parser's own order*, or the error it
raised. They never normalise and never refuse — a hang or a silence is data,
not a failure.

Field order is load-bearing: the success criterion is about the **first**
field, so a witness that sorts its fields destroys the signal.

### 4. The oracle — decides whether disagreement is interesting

Per witness, a **verdict** about what happened to the planted canary field.
Across witnesses, a **differential class**, plus three corrections that keep
the headline number honest:

* **parser independence** — 20 witnesses sharing 19 parsers are not 20
  independent pieces of evidence
* **stability** — the input is re-sent before anything is recorded, so load
  and timing do not get reported as parser behaviour
* **signatures** — one root cause gets one identity, however many inputs reach
  it

### 5. Method interchangeability

Replays a finding across HTTP methods: does this parser read a body on GET,
TRACE, CONNECT, QUERY?

**The loop:** findings feed back to the brain, which writes more grammar.

---

## One input, start to finish

Seed `20261322`, pack `multipart-core`.

### Step 1 — derive: input `i0000097`

The grammar emits a request with a duplicated `boundary` parameter and a
duplicated `name` parameter, canary first:

```
POST /chimera HTTP/1.1
Host: localhost
X-Chimera-Id: 20261322
Content-Type: multipart/form-data; boundary=chimeraBOUNDARY; boundary=chimeraBOUNDARY
Content-Length: 122
Connection: close

--chimeraBOUNDARY--
Content-Disposition: form-data; name="chimera_f1"; name="shadow"

chimera_v1
--chimeraBOUNDARY--
```

Placeholders are baked into the tree's terminals **at this point**, before any
mutation. That ordering is load-bearing: a later byte edit has to land on a
real delimiter, not on template text (§5.2 of the methodology).

Sent to all 20 witnesses. They agree closely enough that the oracle returns
`none`. The node is marked **benign** and stays in the pool as a possible
parent. Raw bytes are not stored — only findings keep those.

### Step 2 — mutate: input `i0000219`

The ledger picks `i0000097` as parent and reserves the child id *first*,
because the mutation key is `(parent_id, child_id)`. The keyed RNG draws one
operator:

```
string:<ct-params>:replace@9=3b
```

Byte 9 of `<ct-params>` becomes `;` (0x3b):

```diff
- Content-Type: multipart/form-data; boundary=chimeraBOUNDARY; boundary=chimeraBOUNDARY
+ Content-Type: multipart/form-data; boundar;=chimeraBOUNDARY; boundary=chimeraBOUNDARY
```

One byte. The first parameter is now junk; the second is still a valid
`boundary`.

### Step 3 — judge: 20 reports, four behaviours

| behaviour | n | parsers |
|---|---|---|
| `accept_empty` — parsed clean, found nothing | 11 | werkzeug, tornado, busboy ×2, formidable, pez, fasthttp, php-src-rfc1867, aiohttp, python-multipart, tomcat-fileupload |
| `reject_app` — the parser raised | 7 | kestrel, mime/multipart ×2, actiondispatch, rack-multipart, actix-multipart, multer |
| `accept_renamed \| shadow=§` | 1 | **django.http.multipartparser** |
| `accept_renamed \| --chimeraBOUNDARY-- Content-Disposition: …` | 1 | **netty-HttpPostRequestDecoder** |

The two singletons are the finding:

* **Django ignored the junk parameter, found the *second* `name=`, and reported
  the field as `shadow`** — the decoy. Any other parser that got that far would
  take the first.
* **Vert.x took the entire first body line as a field name.**

The seven rejections do not even agree with each other: `BoundaryTooLongError`,
`request Content-Type isn't multipart/form-data`, `The header contains invalid
values`, `Could not parse Content-Type header`, `failed to decode Content-Type`.

The `§` in Django's cluster key is canonicalisation: the canary is replaced by
a stable token while the bytes that make Django's answer *different* are kept.
See `docs/oracle.md` § Why the field is canonicalised first.

### Step 4 — classify, correct, confirm

* **Class:** `content_disagreement` — two witnesses accepted and disagree about
  content. The most dangerous class, because everyone involved believes the
  request was fine.
* **Independence:** `13v6` — 20 witnesses, 19 parsers, so the finding carries a
  note to read the parser split rather than the witness count.
* **Stability:** re-sent 3 times → `stable 3/3`.
* **Signature:** `cont-13ab822e23d7`.

### Step 5 — record and prune

The node is marked **finding**, its raw bytes are stored, and **its lineage
closes** — nothing descends from it again. That is the plan's rule: once a
mutation yields something, stop mutating on top of it, or the campaign spends
its budget re-finding one bug in a thousand costumes.

It closed here because the *parsers* disagreed. Had the only difference been one
an edge introduced, the default `prune_scope: reference` would have recorded the
finding and left the node open, because an edge rewriting a request says nothing
about whether this structure still has parser behaviour to reveal. Single-edge
runs like this one are unaffected: with one edge every scope is the same rule.

In this run, 260 of 300 candidates were pruned before being sent. That is why
delivery was 13% and why 18 findings were 18 *distinct* findings.

To reproduce:

```
chimera replay runs/postfix.sqlite i0000219
```

---

## Changes of 2026-12-26

Three defects, found by measuring real mutated output rather than by reading
the code. Each was invisible to the check that looked like it covered it.

### Tree mutation shipped literal template tokens

`_tree_mutation` regrew subtrees straight from the grammar and never resolved
the new terminals, so `_CANARY_NAME_`, `_BOUNDARY_` and `_LT_` went out as
literal bytes. Derivation and mutation now share `bake_early()`.

| pack | leaking inputs before | after |
|---|---|---|
| multipart-core | 196 / 600 | 0 |
| urlencoded-core | 88 / 600 | 0 |
| json-core | 149 / 600 | 0 |
| xml-core | 271 / 600 | 0 |

Invisible because `unresolved()` flags tokens it does *not* recognise, to catch
typos like `_CONTENT_LEN_`. A correctly spelled `_CANARY_NAME_` is known, so it
passed silently. The regression test asserts on literal bytes instead.

### Signature fragmentation

The observed first field went into the signature verbatim, so one root cause
minted a fresh "distinct finding" for every way the canary happened to get
dented — six signatures for one identical 14/20 split, verified live.

`planted_canary()` now resolves the canary's on-the-wire form **once from the
payload**, and each witness is matched against it exactly. Fuzzy-matching per
witness instead would have merged a parser that truncates the field name by one
byte with one that does not — and that is a finding, not noise.

Two cases still get their own signature, correctly:

* an **intact canary**, because `accept_canary` is a different verdict and
  stronger evidence;
* **`php-native`**, which reports `chimera__f1` where the planted name was
  `chimera _f1` — PHP rewrites spaces in field names to underscores.

A bug inside that fix, also caught by measuring: `chimera_f1` and `chimera_v1`
differ by one byte, so searching for the dented *name* in a payload still
holding the pristine *value* found the value. Fixed by excluding the other
token and ranking down windows containing `"`, `;`, `=`, CR or LF. It is a
heuristic over an adversarial input space; failing to find a dent is the safe
direction, because canonicalisation then falls back and the worst case is
fragmentation, not a wrong merge.

### `mutation_count` was never persisted

Now stored — but NULL is **not** missing data, and the first diagnosis of this
was wrong. With `count=None` the mutator draws the count as the first value
from the RNG keyed on `(parent_id, child_id)`, so replaying the key reproduces
it. Only escalation overrides the count, and only that is unrecoverable from
the key.

### `targets` renamed to `witnesses`

Directory, manifest, CLI (`chimera witnesses check`), the wire-contract field,
Python identifiers, docs. All 20 images rebuilt, 20/20 contract-clean,
`--strict` passing with the default canary and with a custom one.

Five names were deliberately left alone, because they belong to other tools:
`maven.compiler.target`, cargo's `target/`, hatch's
`[tool.hatch.build.targets.wheel]`, ruff's `target-version`, and T-Reqs'
`config.target_urls`.

The rename also exposed a collision worth more than the rename itself: the
ledger already used "witness" for *an input that exhibits a finding*, so the
run summary printed `witnesses per distinct finding` with two meanings of the
word in one line. The fleet are the witnesses; an input that re-exhibits a
finding is now an **occurrence**, with a column-rename migration. All five
existing run databases were migrated in place — 5,680 verdict rows, 55
findings preserved.

### Open question, deliberately not decided

**Should string mutation be able to edit the canary's own bytes at all?** It
destroys the literal canary name in 11% (multipart) to 41% (urlencoded) of
mutated inputs. Confining edits to the framing around it would recover much of
that budget, but would also remove a legitimate input class — a NUL planted
inside a field value, where parsers genuinely differ on truncation. The damage
it used to do to signatures is fixed either way.
