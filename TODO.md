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
      `targets.yaml` records a parser for all 20 targets; `TargetEndpoint` has
      no such field and the oracle never sees it. `accept=15 reject=5` is
      reported as 20 independent witnesses when `go-gin`/`go-nethttp` share
      `mime/multipart` and `node-express`/`node-fastify` share busboy.
      **Fix:** carry `parser` through, and report the parser-level split
      alongside the target-level one.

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
      every target's parse branch).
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
- [x] **3.4 Grammar synthesis targets recorded ambiguities** rather than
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
      `targets check` scored every target as having lost the field under any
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
      read "xml: 5/20" — which looks like fourteen targets lacking XML support.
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

## Next up

Ordered by what each buys. Nothing here is started.

### A. Proxy / origin chains  ← the paper

Put nginx, HAProxy, Envoy and Apache in front of the origins. Right now a
finding is a curiosity — "15 parsers disagree". With a chain it becomes "nginx
forwards this and Gunicorn reads a *different field name*", which is
exploitable and reconnects to T-Reqs' smuggling lineage from the body-parsing
side.

Concretely: a `chains:` section in `targets.yaml` (proxy image + origin
target), and a new oracle class comparing what the origin saw against what the
client sent. Everything else below is infrastructure for this.

### B. First real brain synthesis call

The deterministic half runs — 70-RFC fetch, ABNF extraction, ambiguity scan,
corpus budgeting, section validation, quote verification. **No synthesis call
has been made against the API.** Until one is, the schema, the prompts and the
citation checks are unexercised against real output. This costs money, which is
why it has not been done unprompted.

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
- Five Python targets share `xml.etree.ElementTree`: five witnesses on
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
