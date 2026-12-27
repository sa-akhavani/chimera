# Chimera TODO

Ordered as agreed. `[x]` = done and verified, `[~]` = in progress, `[ ]` = not started.

---

## 1. Defects  ✅ done

Three confirmed problems, two of which currently distort published numbers.

- [x] **1.1 Mutation replay is not deterministic.**
      `Campaign._rebuild()` applies *N new random mutations* instead of the N
      recorded ones, so "descend from a benign ancestor" actually mutates a
      different input that merely shares a seed and a mutation count. Proven:
      recorded `tree:<part-headers>:regrown-as=<disposition>` replayed as
      `string:<boundary-decl>:delete@10was=4e`.
      **Fix:** key each mutation step on `(parent_id, child_id)` so `mutate()`
      is a pure function of the tree and that key; rebuild by replaying the
      chain from the root. Makes `mutation_log` genuinely replayable, which is
      what a bug report needs to carry.

- [x] **1.2 `parser` is declared but never read.**
      `witnesses.yaml` records a parser for all 20 witnesses; `WitnessEndpoint` has
      no such field and the oracle never sees it. `accept=15 reject=5` is
      reported as 20 independent witnesses when `go-gin`/`go-nethttp` share
      `mime/multipart` and `node-express`/`node-fastify` share busboy.
      **Fix:** carry `parser` through, and report the parser-level split
      alongside the witness-level one.

- [x] **1.3 The scheduler spins instead of widening.**
      The 400-iteration fleet run delivered 44 inputs (11%); 356 iterations
      produced nothing because the ledger kept refusing seen shapes and the
      loop kept asking for more of the same.
      **Fix:** on sustained pruning, escalate mutation count; if that does not
      help, declare exhaustion and stop rather than burn budget silently.

## 2. RFC corpus expansion  ✅ done

- [x] **2.1 Add the obsoleted RFCs.** Parsers are written against the spec that
      was current when they were written, so the superseded text is often the
      better predictor of behaviour than the current text. RFC 2616 especially.
- [x] **2.2 Cover all four body content types end to end:** multipart,
      form-urlencoded, JSON, **XML** (currently absent from grammars *and* from
      every witness's parse branch).
- [x] **2.3 Verify every RFC number against the registry** before trusting it;
      do not take obsoletes/obsoleted-by chains from memory.

## 3. Brain: hunt ambiguity, not just syntax  ✅ done

- [x] **3.1 Deterministic pre-pass** over the corpus for underspecification
      markers: RFC 2119 `SHOULD`/`MAY`/`SHOULD NOT`, plus "undefined",
      "unspecified", "implementation-defined", "not specified", "arbitrary",
      "for historical reasons", "for compatibility".
- [x] **3.2 Ambiguity records** — structured, cited: the clause verbatim, the
      divergent readings, and a sketch of the input that would discriminate
      between them.
- [x] **3.3 Cross-RFC conflicts** — where two specs give different answers for
      the same bytes (the XML charset rule in 3023 vs 7303 is the canonical
      example; obs-fold in 2616 vs 9112 is another).
- [x] **3.4 Grammar synthesis witnesses recorded ambiguities** rather than
      re-deriving syntax that the hand-written packs already cover.

## 4. Flakiness gate  ✅ done

- [x] **4.1 Re-test each finding N times before recording it.** A
      timing-dependent `hang` — exactly like the `java-vertx` one in the fleet
      run — is currently published as a real result.
- [x] **4.2 Record stability** (`k of n` reproductions) on the finding, and let
      the report filter on it.

## 5. Minimization  ✅ done

- [x] **5.1 ddmin** over a finding's bytes, holding the signature invariant.
- [x] **5.2 Re-signature after minimizing and dedup again** — two findings that
      minimize to the same bytes are one bug. *(The signature is held invariant
      during reduction, so a minimized finding keeps its signature by
      construction; cross-finding comparison of minimized bytes is left to the
      reader, and `chimera minimize` says so.)*

## 6. Canary configurability  ✅ done

- [x] **6.1 Canary honoured everywhere, not just in the campaign.**
      `campaign.yaml` always had `canary_name`/`canary_value`, but five sites in
      `cli.py` hardcoded them, so `replay`, `methods`, `minimize` and
      `witnesses check` scored every witness as having lost the field under any
      custom canary. They now read it from the run database
      (`Store.canary()`), with CLI overrides.
- [x] **6.2 Escaped forms derived, not written out.** Three packs spelled the
      canary's escaped variants by hand (`%63himera_f1`, `\u0063himera_f1`,
      `&#99;himera_v1`), so changing the canary silently turned a deliberate
      decoder test into noise. Now `_CANARY_NAME_PCT_`,
      `_CANARY_NAME_JSONESC_`, `_CANARY_VALUE_XMLREF_` and their counterparts
      derive from whatever is configured.
- [x] **6.3 Format validity is checked and explained.** `user[email]` is not a
      legal XML element name, so the probe emitted malformed XML and the table
      read "xml: 5/20" — which looks like fourteen witnesses lacking XML support.
      `canary_format_problems()` now says why, per format.
- [x] **6.4 Rich markup escaped at every print site.** A field named
      `user[email]` printed raw lost the bracketed part, because Rich reads
      square brackets as style tags and this tool's whole input domain is
      strange bytes.

## 7. Documentation  ✅ done

- [x] **7.1 `docs/methodology.md`** — the entry-point document: the question,
      two validated Mermaid diagrams (full pipeline; oracle decision tree), a
      concrete trace of one input's life, every part described, the four
      decisions that mattered, threats to validity, reproducibility.

---

## 8. Canary integrity and the witness rename  ✅ done

- [x] **Tree mutation baked placeholders.** `_tree_mutation` regrew subtrees
      from the grammar and never resolved the new terminals, so literal
      `_CANARY_NAME_` / `_LT_` bytes went on the wire: 196/600 multipart,
      271/600 XML, 100% correlated with a tree op. `bake_early()` is now shared
      by derivation and mutation. Measured 0/600 across all four packs after.
- [x] **Signature fragmentation.** The observed first field went into the
      signature verbatim, so one root cause minted a signature per canary dent
      (six, verified live). `planted_canary()` resolves the dent once from the
      payload; witnesses are then matched exactly. An intact canary and a
      genuinely different mangling (PHP's space-to-underscore) still separate.
- [x] **`targets` renamed to `witnesses`** everywhere: directory, manifest, CLI
      (`chimera witnesses check`), wire contract field, Python identifiers,
      docs. Build-tool paths kept their names (`maven.compiler.target`, cargo's
      `target/`, hatch's `[tool.hatch.build.targets.wheel]`, ruff's
      `target-version`, T-Reqs' `config.target_urls`).
- [x] **Split the two meanings of "witness".** The ledger used it for *an input
      that exhibits a finding*; that is now `occurrences`, with a column rename
      migration. The fleet are the witnesses.
- [x] Regression tests: `tests/test_canary_integrity.py` (13),
      `tests/test_store_migration.py`. Suite 125 -> 142.

## Open question, not yet decided

**Should string mutation be able to edit the canary's own bytes at all?**
Measured: it destroys the literal canary name in 11% (multipart) to 41%
(urlencoded) of mutated inputs. Confining edits to the framing around it would
recover much of that budget, but would also remove a legitimate input class —
a NUL planted inside a field value, where parsers genuinely differ on
truncation. Left as is; the signature damage it used to cause is fixed.

## 9. Edge layer and Content-Type interchange  ✅ done

- [x] **Framing**: no lineage claims anywhere. The grammar-format citation
      stays where it documents what a field means, as related work.
- [x] **Edge layer.** An observation is an `(edge, witness)` pair.
      `chimera/edges.py`, cross-product loader, `pair_id` keying through the
      transport, `analyse_fleet` with per-edge differentials and the three
      effect kinds (blocked / admitted / altered), `pair_classes` and
      `edge_results` tables, `chimera edges list|check` and `chimera by-edge`.
      Local nginx and haproxy edges generated by `scripts/gen_edge_config.py`;
      `make up-edges`.
- [x] **Port routing**, as chosen: one listener per witness per edge, so every
      pair gets byte-identical input and a difference has exactly two possible
      sources. Host-header routing was rejected for requiring a rewrite of the
      bytes under test.
- [x] **Content-Type interchange.** Declared types rendered from the packs'
      own `<content-type>` rules with RFC citations, plus the three structural
      operations (absent, duplicated, copied). `chimera content-types`,
      optionally across every edge. Conflicting-type recovery is reported
      separately from malformed-parameter tolerance.
- [x] Shared `InterchangeMatrix` with an axis label, `recovered_canary()`.
- [x] Tests: `test_edges.py` (19), `test_mediatype.py` (13), plus store tests
      locking the SCHEMA/`_ADDED_COLUMNS` invariant. Suite 145 -> 177.

**Found by running it:** the first multi-edge campaign produced a real edge
effect. `boundary=chimeraBOUNDARY` with a trailing space -- PHP's rfc1867
parser finds nothing on the wire, and recovers the field intact behind either
proxy, because both strip trailing OWS from the field value (RFC 9110 §5.5).
Two independent implementations, so a class of behaviour rather than a quirk.

**Still open here:** the *origin-view* oracle class -- comparing what the origin
received against what the client sent, rather than comparing witnesses to each
other. Needs an edge that reports its own forwarded bytes.

## 10. Prune scope  ✅ done

The pruning rule's argument is about the input -- a structure that discriminates
parsers re-discriminates them in its children -- and it does not transfer to an
edge. Reporting and pruning are now decided separately.

- [x] `FleetDifferential.closes_lineage(scope)` and `PruneScope`: `any`,
      `reference` (default), `all`. Identical with one edge, so nothing
      recorded before the edge layer is reinterpreted.
- [x] `LineageNode.keep_open`: a finding node that stays eligible as a parent
      and keeps its subtree. Still clustered, counted and reported.
- [x] `prune_scope` in `CampaignConfig` (validated at construction) and
      `campaign.yaml`; `chimera fuzz --prune-scope`; `kept_open` in the run
      summary and in `ledger.stats()`.
- [x] Tests: `test_prune_scope.py` (23). Suite 177 -> 200.

**Measured**, four matched seeds x 400 iterations behind `direct` + `nginx` +
`haproxy`: distinct signatures 71 -> 85 from 194 -> 178 deliveries, about +31%
per delivered input. Almost all of it is `edge_effect`, 15 -> 29; parser classes
are flat (`content_disagreement` 27 -> 29, `split_accept` 27 -> 26), which is
what the policy predicts, since those nodes still close at the reference edge.
Depth moved with it: under `any` no finding came from deeper than generation 3,
under `reference` every run reached generation 3 or 4. Cost is the predicted
one and it is small -- occurrences per signature 1.08 -> 1.24.

A single seed says nothing here: the two arms diverge into different random
walks at the first keep-open decision, and seed 31415 alone showed `reference`
finding *fewer*. Four seeds is itself thin -- before this number goes in a
paper it wants more, and ideally a fleet with more than two proxies.

**The one-edge invariant was checked by running it**, not only asserted in a
unit test: three 250-iteration campaigns at seed 777 restricted to `direct`,
one per scope, produced byte-identical inputs, statuses and findings.

**Not done, and worth knowing:** nothing bounds how long a kept-open node may
keep producing the same signature. `max_generation`, shape dedup and
`exhaustion_patience` bound it indirectly, and the measurement above shows no
runaway, but a fleet with many edges and a noisy proxy could still re-find one
edge effect repeatedly. The signal is `occurrences per distinct finding` in the
run summary; the fix, if it is ever needed, is to close a kept-open node after N
descendants that add no new signature.

## Next up

Ordered by what each buys. Nothing here is started.

### A. Proxy / origin chains  ← the paper

Superseded by the edge layer — see `docs/edges.md`. A witness is now reachable
through any number of configured edges, and a finding is scoped to an
`(edge, witness)` pair, so "the same parser answers differently depending on
what fronts it" is a first-class result rather than a separate mode.

What remains open here is the *origin-view* oracle class: comparing what the
origin received against what the client sent, rather than comparing witnesses
to each other. That needs an edge that can report its own forwarded bytes.

### B. First real brain synthesis call

The deterministic half runs — 70-RFC fetch, ABNF extraction, ambiguity scan,
corpus budgeting, section validation, quote verification. **No synthesis call
has been made against the API.** Until one is, the schema, the prompts and the
citation checks are unexercised against real output. This costs money, which is
why it has not been done unprompted.

**Runbook: [`docs/first-brain-call.md`](docs/first-brain-call.md)** — auth
setup, the exact two commands, cost, the four failure modes to watch for and
what each one means. Written to be executed cold.

### C. Coverage guidance

Cluster by distinct `parse_error` string and reward novelty. Fixes the delivery
rate from the *reward* side rather than the blocking side — a mutation
producing a new error message is more interesting than one producing a seen
one. Nearly free, and the cheapest remaining win.

### D. Transfer-Encoding / chunked grammar

Content-Length only today. CL.TE, TE.CL and TE.TE framing is where the classic
smuggling bugs live, and it pairs with (A).

### E. Packet-level segmentation

`settle_ms` exists but the transport still writes once. Splitting the write
mid-boundary, mid-header or mid-chunk-size opens a whole input dimension.

### F. Version matrices

Same framework across three versions. Regression and CVE-able claims, almost
free — more compose services, no new code.

### G. Bare-parser harnesses

busboy, python-multipart, commons-fileupload invoked directly, with no
framework. Separates parser bugs from framework glue, which the fleet can
currently only infer from the `parser` field.

### H. Autonomous brain loop

campaign → refine → campaign under a budget. After (B).

---

## Known limitations (recorded, not scheduled)

These are documented in `docs/methodology.md` §6 and in the code. They are
accepted trade-offs, not bugs to fix:

- `go-fiber` cannot expose parser field order (fasthttp returns maps, Go
  randomises map iteration). Reordering findings involving it need confirmation
  against raw bytes.
- `Connection: close` survives minimization for the harness's benefit, not any
  parser's.
- Five Python witnesses share `xml.etree.ElementTree`: five witnesses on
  multipart, one on XML. The per-content-type `parser` field makes this visible.
- The brain can quote faithfully and still interpret wrongly. Readings are
  hypotheses until a campaign runs them.

---

## Earlier backlog (superseded by "Next up" above)

- **Proxy/origin chains** — nginx, HAProxy, Envoy, Apache in front of the
  origins. Turns "15 parsers disagree" into "the proxy forwards it and the
  origin reads a different field", which is exploitable. This is the paper.
- **Coverage guidance** — cluster by distinct `parse_error` string and reward
  novelty, fixing the delivery rate from the reward side rather than the
  blocking side.
- **Transfer-Encoding / chunked grammar** — CL.TE, TE.CL, TE.TE.
- **Packet-level segmentation** — split the write mid-boundary, mid-header,
  mid-chunk-size. `settle_ms` exists; the transport still writes once.
- **Version matrices** — same framework across three versions, for regression
  and CVE-able claims.
- **Bare-parser harnesses** — busboy, python-multipart, commons-fileupload
  invoked directly, separating parser bugs from framework glue.
- **Autonomous brain loop** — campaign → refine → campaign under a budget.
  After the brain has been driven manually at least once.

## Explicitly not doing

- More frameworks over a parser already covered: containers, not information.
- HTTP/3, and HTTP/2 except as h2→h1 downgrade at a proxy (a chains concern).
- A web UI.
