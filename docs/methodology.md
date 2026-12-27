# Chimera: methodology

This document describes what Chimera does, why each part exists, and how the
parts fit together. It is the entry point; `architecture.md` covers code layout,
`oracle.md` the verdict logic, `grammar-format.md` the grammar, `brain.md` the
language-model component.

---

> A shorter, plain-language version of this document, with one input traced
> end to end from real run data, is in
> [`walkthrough.md`](walkthrough.md). Start there if you want the shape of
> the system before the justification for it.

## 1. The question

Chimera asks one question, several hundred thousand times:

> Given these **exact bytes**, what did each web framework's **default body
> parser** think the **first form field** was?

Everything else is machinery for asking that question cheaply, answering it
precisely, and reporting it honestly.

Three words in it are load-bearing.

**Exact bytes.** No HTTP client library appears anywhere in the send path.
`requests` and `httpx` normalise what is under test: they recompute
Content-Length, reject a header containing NUL, re-case field names, and refuse
to send a malformed request line at all. A differential fuzzer that lets a
client library pre-clean its inputs is measuring the client library. Chimera
opens a socket, writes the bytes, and reads until the peer stops talking.

**Default parser.** The point of the fleet is what each ecosystem actually
ships — Werkzeug's form parser under Flask, `busboy` under Fastify,
`mime/multipart` under `net/http`, `rfc1867.c` under PHP. Hand-rolling a parser
to make a witness behave would measure the harness.

**First field.** A single, checkable criterion. The grammar plants a canary
field; the oracle asks what came back. That turns a vague question ("did it
parse correctly?") into a decidable one, and the decidability is what makes
automated differential testing possible at all.

---

## 2. The methodology, end to end

```mermaid
flowchart TD
    subgraph BRAIN["PART 1 · RFC brain  (chimera/brain)"]
        IDX["rfcs/index.yaml<br/>70 RFCs · 36 current · 34 superseded<br/>verified against rfc-editor.org"]
        FETCH["fetch + cache<br/>section slicing"]
        ABNF["mechanical ABNF extraction<br/><i>deterministic, free</i>"]
        SCAN["ambiguity scan<br/>SHOULD / MAY / 'undefined' /<br/>'for historical reasons'<br/><i>deterministic, free</i>"]
        INTERP["interpret: which clauses admit<br/>two IMPLEMENTATIONS?<br/><i>Claude, schema-constrained</i>"]
        CONFLICT["cross-spec conflicts<br/>current vs superseded<br/>same bytes, different answers"]
        SYNTH["grammar synthesis<br/><i>Claude, schema-constrained</i>"]
        VALID{"validate<br/>• every ref defined<br/>• no left recursion<br/>• canary reachable<br/>• quotes + ABNF citations<br/>  checked against corpus"}

        IDX --> FETCH --> ABNF & SCAN
        SCAN --> INTERP
        FETCH --> CONFLICT
        ABNF --> SYNTH
        INTERP --> SYNTH
        CONFLICT --> SYNTH
        SYNTH --> VALID
    end

    PACK[("grammar pack (YAML)<br/>rules + mutation policy<br/>+ RFC provenance")]
    VALID -->|"pass"| PACK
    VALID -->|"fail"| REJECT["discarded<br/><i>never reaches a campaign</i>"]

    HAND[("hand-written seed packs<br/>multipart · urlencoded<br/>json · xml")] --> PACK

    subgraph FUZZ["PART 2 · Grammar engine  (chimera/grammar)"]
        DERIVE["derive(pack, seed)<br/>→ input tree"]
        SUBST["resolve early placeholders<br/>INTO the tree<br/>_CANARY_NAME_ _BOUNDARY_ _LT_"]
        MUT["mutate(tree, count, key)<br/>tree regrow | single-byte edit<br/><i>pure function of the key</i>"]
        LATE["resolve _CONTENT_LENGTH_<br/>against the FINAL body<br/>honest | frozen | absent"]
        BYTES(["raw request bytes"])

        DERIVE --> SUBST --> MUT --> LATE --> BYTES
    end

    PACK --> DERIVE

    subgraph LEDGER["Lineage ledger  (chimera/lineage)"]
        SCHED{"choose parent<br/>BENIGN nodes only"}
        SHAPE{"shape already<br/>covered?"}
        SCHED --> SHAPE
    end

    SHAPE -->|"new"| MUT
    SHAPE -->|"seen"| PRUNED["PRUNED · never sent"]

    subgraph WIRE["Transport  (chimera/transport)"]
        SOCK["raw sockets, 20 at once<br/><b>no HTTP client library</b>"]
    end

    BYTES --> SOCK

    subgraph FLEET["PART 3 · Witness fleet  (witnesses/)"]
        T1["Python ×5<br/>werkzeug · django · python-multipart<br/>aiohttp · tornado"]
        T2["Node ×4<br/>busboy ×2 · formidable · pez"]
        T3["Go ×3<br/>mime/multipart ×2 · fasthttp"]
        T4["Rust ×2<br/>actix-multipart · multer"]
        T5["Java ×2<br/>tomcat · netty"]
        T6["Ruby ×2 · PHP ×1 · .NET ×1<br/>rack · actiondispatch<br/>rfc1867 · kestrel"]
    end

    SOCK --> T1 & T2 & T3 & T4 & T5 & T6

    REPORTS[("20 contract reports<br/>always HTTP 200<br/>fields in PARSER order<br/>parser named per content type")]
    T1 & T2 & T3 & T4 & T5 & T6 --> REPORTS

    subgraph ORACLE["PART 4 · Oracle  (chimera/oracle)"]
        JUDGE["judge: per-witness verdict<br/>accept_canary / _renamed / _mangled<br/>_reordered / _empty<br/>reject_app / reject_server<br/>no_response / hang / down"]
        ANALYSE{"analyse the vector"}
        INDEP["parser-independence correction<br/>20 witnesses ≠ 20 witnesses"]
        SIG["behavioural signature<br/>(witness, verdict, first-field)"]
        RETEST{"re-test ×3<br/>does the signature<br/>come back?"}

        JUDGE --> ANALYSE --> INDEP --> SIG --> RETEST
    end

    REPORTS --> JUDGE

    ANALYSE -->|"all agree"| BENIGN["BENIGN<br/>eligible as a parent"]
    BENIGN --> SCHED

    RETEST -->|"3/3"| STABLE["finding: stable"]
    RETEST -->|"1-2/3"| FLAKY["finding: FLAKY<br/><i>nondeterministic parser</i>"]
    RETEST -->|"0/3"| SPUR["finding: SPURIOUS<br/><i>load or timing</i>"]

    STABLE & FLAKY & SPUR --> SCOPE{"prune scope:<br/>did the reference<br/>edge fire?"}
    SCOPE -->|"yes"| CLOSE["node CLOSED for descent<br/><b>never mutated on top of</b>"]
    SCOPE -->|"no, only an edge did"| KEPT["finding recorded,<br/>node stays a parent"]
    KEPT --> SCHED
    CLOSE & KEPT --> STORE[("run database (SQLite)<br/>inputs · verdicts · findings<br/>+ raw bytes for findings")]

    subgraph POST["Post-processing  (on demand)"]
        MIN["minimize: ddmin<br/>lines, then bytes<br/>signature held invariant"]
        METH["PART 5 · method interchange<br/>replay identical bytes across<br/>every method token"]
        REP["report: findings ranked<br/>by witnesses"]
    end

    STORE --> MIN & METH & REP

    subgraph FEED["Feedback to the brain"]
        PROF["per-witness verdict histogram"]
        GAPS["coverage gaps<br/><i>a witness near 0% is a<br/>GRAMMAR problem</i>"]
        WIT["one witness per signature<br/>with raw bytes, escaped"]
    end

    STORE --> PROF & GAPS & WIT
    PROF & GAPS & WIT --> SYNTH

    classDef free fill:#e8f5e9,stroke:#2e7d32
    classDef paid fill:#fff3e0,stroke:#ef6c00
    classDef bad fill:#ffebee,stroke:#c62828
    classDef data fill:#e3f2fd,stroke:#1565c0
    class ABNF,SCAN free
    class INTERP,CONFLICT,SYNTH paid
    class REJECT,PRUNED,SPUR bad
    class PACK,HAND,BYTES,REPORTS,STORE data
```

Green boxes are deterministic and free. Orange boxes call the API. Red boxes are
where work is thrown away — deliberately, and the throwing-away is most of the
value.

---

## 3. One input's life

A concrete trace, with the real numbers from a 300-iteration run.

```
  seed 1021, pack multipart-core
      │
      ├─ derive ──────────────► input tree, 47 nodes
      │                         <request> → <headers> → <content-type> → …
      │
      ├─ bake placeholders ───► _CANARY_NAME_ → chimera_f1
      │                         _BOUNDARY_    → chimeraBOUNDARY
      │                         (BEFORE mutation: see §5.2)
      │
      ├─ ledger: reserve id ──► i0000022, parent i0000009
      │
      ├─ mutate(key="i0000009|i0000022")
      │                       ► string:<disposition>:replace@13=20
      │                         "form-data; name=" → "form-data; name ="
      │
      ├─ resolve Content-Length against the final body ──► 167
      │
      ├─ send to 20 witnesses over raw sockets ──► 14 ms
      │
      ├─ judge ───────────────► 18 × accept_canary
      │                         2 × reject_app
      │
      ├─ analyse ─────────────► split_accept
      │                         parsers 17v2  (18 witnesses, 17 parsers)
      │                         signature spli-396f82610412
      │
      ├─ re-test ×3 ──────────► stable 3/3
      │
      ├─ record ──────────────► finding; raw bytes stored
      │
      └─ ledger: CLOSE i0000022
                 ↳ and PRUNE every descendant already queued
```

That last step is the one Chimera adds to its ancestor. See §5.4.

---

## 4. Part by part

### Part 1 — the RFC brain

Turns normative specification text into fuzzer grammar.

**The corpus is a catalogue, not a prompt.** 70 RFCs across 10 topics, of which
34 are superseded. Every number, status and obsoletion relation was verified
against rfc-editor.org's own index; `scripts/rfc_graph.py --check` walks the
obsoletion closure and exits non-zero if a relative is neither listed nor
excluded with a stated reason. The catalogue is larger than any single prompt:
what gets quoted is a topic-filtered subset, and `build_corpus_block` refuses an
assembly over budget rather than letting a request be billed and then rejected
for length.

**Superseded documents are in because parsers implement them.** A parser follows
whatever was current when it was written, then keeps that behaviour for a decade
for compatibility. RFC 2616 is obsolete and still predicts deployed HTTP/1.1
behaviour better than RFC 9112 does. php-src's multipart parser is called
`rfc1867.c`; RFC 1867 was declared HISTORIC in 2000. RFC 4627 *required* a JSON
text to be an object or array, which is why some parsers still reject a bare
top-level string.

**ABNF is extracted mechanically, before the model sees anything.** ABNF is the
normative part and the part a language model is most likely to produce a
plausible variant of. Quoting it verbatim means the model is asked to translate
and extend a known-correct rule set, not to recall one. Every rule it claims an
ABNF basis for is then checked back against the extracted set.

**Ambiguity is hunted before syntax.** A grammar derived only from ABNF produces
*valid* requests, and valid requests mostly agree. The disagreements live where
the prose is vague, so `brain scan` greps for permissive RFC 2119 keywords
(`SHOULD`, `MAY`, `OPTIONAL` — not `MUST`, which is where implementations agree)
plus ~30 hedging phrases, ranks the candidates, and `brain ambiguities` asks
which admit two *implementations* — a narrower test than "the text is vague".

**Every claim is checked against its source.** Clause quotes are matched back
against the text actually supplied; ABNF citations against the extracted rules.
A fabricated citation — an ambiguity that reads plausibly, cites a section, and
is invented — is the one failure mode here that would quietly corrupt a paper, so
it is verified rather than trusted, and unverified entries are excluded from
grammar synthesis.

**Validation is a gate, not advice.** A pack with a dangling nonterminal, left
recursion, or no way to emit the canary is discarded before it reaches a
campaign.

### Part 2 — the grammar engine

Grammar derivation and mutation, byte-exact and seed-reproducible. The loader
also reads the Python `config` grammar format published by T-Reqs (Jabiyev et
al., CCS 2021) — `grammars/treqs-baseline.py` is that project's example
grammar, unmodified, and it loads. That is an interoperability choice: a
comparison against prior work is only a claim if both systems can be run on
identical grammars and identical seeds.

Two mutation operators, selected per symbol:

- **tree** — replace a subtree with a fresh derivation. For structural symbols.
- **string** — insert, replace or delete one byte from a pool. For
  delimiter-bearing symbols: a single-byte edit at a boundary or separator is
  the highest-yield mutation in this domain, and the `framing` pool is the
  eleven bytes that actually decide HTTP framing (`\r \n \t SP : ; - " = , NUL`).

Mutation is a **pure function of `(tree, count, key)`**, where the key is
`(parent_id, child_id)` — both stored, so any input replays from the database
alone. (It was not, originally; see §5.1.)

### Part 3 — the witness fleet, and what fronts it

An observation is an **(edge, witness) pair**, never a witness alone: the same
twenty parsers behind two different proxies are two experiments, and the
difference between them is itself a result. Routing is by port — one listener
per witness per edge — because that is the only scheme under which every pair
receives byte-identical input. See [`edges.md`](edges.md).



20 servers, 8 languages, one response contract. All 20 parse all four body types
— multipart, form-urlencoded, JSON, XML — verified by probing, not assumed.

Two contract invariants carry most of the weight:

**Always answer 200 with a report.** A framework returning its own 400 tells the
oracle only "something went wrong". Catching the parse error and reporting it is
what lets the oracle distinguish *the parser considered the body and refused it*
(`reject_app`) from *the request never reached the handler* (`reject_server`).
Only the first is evidence about the parser.

**Field order is the parser's order.** The criterion is about the *first* field,
so a witness serialising from a hash map manufactures reordering findings that
are harness bugs. Where a framework's API genuinely cannot expose emission order
(`go-fiber`, because fasthttp returns maps and Go randomises map iteration), the
witness says so in a comment and the limitation is recorded.

**`parser` is declared per content type.** `py-flask` is
`werkzeug.formparser` on multipart and `flask-get_json/python-stdlib-json` on
JSON, so the oracle can see that five Python witnesses are five parsers on
multipart and one on XML.

### Part 4 — the oracle

Ten per-witness verdicts and six differential classes. The decision is
mechanical:

```mermaid
flowchart TD
    R["one witness's report"] --> D{"delivery?"}
    D -->|"nothing listening"| DOWN["down<br/><i>infrastructure, NOT a result<br/>excluded from analysis</i>"]
    D -->|"never finished"| HANG["hang"]
    D -->|"closed silently / reset"| NORESP["no_response"]
    D -->|"answered, not a report"| RSRV["reject_server<br/><i>HTTP layer answered;<br/>handler never ran</i>"]
    D -->|"contract report"| PE{"parse_error set?"}

    PE -->|"yes"| RAPP["reject_app<br/><i>the parser saw the body<br/>and refused it</i>"]
    PE -->|"no"| F{"any fields?"}
    F -->|"none"| AEMPTY["accept_empty"]
    F -->|"some"| FIRST{"first field vs canary"}

    FIRST -->|"name and value match"| CANARY["accept_canary<br/><b>the success case</b>"]
    FIRST -->|"name matches, value differs"| MANG["accept_mangled"]
    FIRST -->|"canary present, not first"| REORD["accept_reordered"]
    FIRST -->|"different name"| RENAM["accept_renamed"]

    CANARY & MANG & REORD & RENAM & AEMPTY & RAPP & RSRV & NORESP & HANG --> VEC[("verdict vector<br/>across 20 witnesses")]
    DOWN -.->|"dropped"| VEC

    VEC --> C1{"any witness hung?"}
    C1 -->|"yes"| LIVE["liveness<br/><i>possible DoS surface</i>"]
    C1 -->|"no"| C2{"2+ accepting witnesses<br/>report DIFFERENT first fields?"}
    C2 -->|"yes"| CONT["content_disagreement<br/><b>highest value: nothing errors,<br/>two components hold different data</b>"]
    C2 -->|"no"| C3{"some recovered the canary<br/>AND some rejected?"}
    C3 -->|"yes"| SPLIT["split_accept<br/><i>the classic parser differential</i>"]
    C3 -->|"no"| C4{"exactly one accepted?"}
    C4 -->|"yes"| LONEA["lone_accept<br/><i>permissive outlier</i>"]
    C4 -->|"no"| C5{"exactly one rejected?"}
    C5 -->|"yes"| LONER["lone_reject<br/><i>strict outlier · OPT-IN:<br/>noisy on 20 witnesses</i>"]
    C5 -->|"no"| NONE["none<br/><i>everything usable agreed</i>"]

    classDef win fill:#e8f5e9,stroke:#2e7d32
    classDef hot fill:#fff3e0,stroke:#ef6c00,stroke-width:2px
    classDef cold fill:#eceff1,stroke:#607d8b
    class CANARY win
    class CONT,SPLIT,LIVE hot
    class DOWN,NONE cold
```

Precedence runs top to bottom: a request that makes two parsers disagree *and* a
third reject is first of all a content disagreement. `down` is dropped before any
of this — a dead container is not evidence about a parser.

Three things about it are worth stating here.

**The taxonomy is deliberately wide.** Collapsing "rejected" and "accepted but
produced different content" into one failure bucket throws away the most
dangerous class: two components that both accept a request and disagree about
what it contains. Nothing errors, and the system is inconsistent with itself.

**Findings are identified by behaviour, not by input.** A signature is a hash of
the sorted `(witness, verdict, observed-first-field)` tuples, so two different
mutations producing the same split collapse to one signature with two witnesses.
This is what turns "4,000 findings" into "21 bugs" — the headline number in a
run summary is `distinct=`, not `findings=`.

**Nothing is believed on one observation.** Each finding is re-sent and its
signature has to come back. Stability is recorded rather than used to discard: a
finding reproducing 2 times in 5 is a *nondeterministic parser*, which is its own
result and arguably a worse one.

### Part 5 — interchangeability modes

Two of them. Both hold a request's bytes fixed and vary exactly one axis, then
ask which witnesses still parse a body. The comparison is the point: not "does
this request parse" but "does the set of requests that carry a body differ
across implementations".

#### Method interchangeability

Its own campaign mode, not a mutation operator, because the question is
comparative: not "does this request parse" but "does the set of methods that
carry a body differ across implementations". RFC 9110 leaves that latitude open —
a body on GET is not forbidden, just undefined in effect — so every stack
resolves it differently, and a proxy and an origin resolving it differently is
the gap a smuggle lives in.

The variants cover registered methods, WebDAV extensions, and the lexical edges:
lowercase (methods are case-sensitive per RFC 9110 §9.1, so `get` must not be
treated as `GET`), whitespace-padded, NUL-terminated, over-long, and empty. Only
the method token changes; every other byte is identical.

---

#### Content-Type interchangeability

The sharper of the two. A method swap asks whether a request carries a body at
all; a media-type swap asks **when the declared type and the actual body
disagree, which one does the implementation believe?**

That question has no single answer in the specifications. RFC 9110 §8.3 lets a
recipient receiving no Content-Type "examine the content to determine its
type", and for a present-but-wrong type it leaves the recipient's recourse
open. A framework that sniffs is not broken and one that trusts the header is
not broken — and two tiers of one stack choosing differently is a real gap.

The declared types are **rendered from the grammar packs**, not listed in
source. Every pack carries a `<content-type>` rule with its own RFC provenance,
so each variant keeps the citation of the rule that produced it and the corpus
grows whenever the brain adds a rule. Three structural operations are not
values and so cannot come from a grammar of values: removing the header,
duplicating it (a singleton field, so every implementation is free to take the
first, the last, join, or refuse), and copying one body format's declared type
onto another.

The report separates two things that would otherwise be conflated: a variant
that keeps the bare type and mangles a parameter asks whether the parser
tolerates malformed parameters, while a variant that changes the bare type asks
whether it believes the declaration at all. Only the second is content
sniffing.

## 5. The five decisions that matter most

### 5.1 Mutation must be replayable from the record

Originally it was not: `_rebuild` applied *N new random* mutations instead of the
N recorded ones, so "descend from a benign ancestor" actually mutated a different
input that merely shared a seed and a mutation count. The recorded
`mutation_log` was decorative.

Fixing it surfaced a second layer. An operator that finds no mutable node returns
nothing, so `len(mutation_log)` can be *less* than the count requested — and
replaying the shorter number consumes the step RNG differently and reconstructs
something else again. The *requested* count is now recorded separately from the
log.

This matters because a bug report should carry a recipe, not a 4 KB blob.

### 5.2 Placeholders resolve in two phases

`_CANARY_NAME_`, `_BOUNDARY_` and the rest are baked into the derivation tree
**before** mutation, so a single-byte edit turns `chimeraBOUNDARY` into
`chimeraBOUNDAR` — a delimiter-edge input — rather than turning `_BOUNDARY_` into
`_OUNDARY_`, which is a corrupted template token no parser will ever see. Before
this was fixed, roughly a quarter of a 150-input run was unsendable.

A tree mutation regrows a subtree straight from the grammar, so its new
terminals hold template tokens exactly as the grammar wrote them — and they have
to be baked too. Until that was fixed, 196 of 600 multipart inputs and 271 of 600
XML inputs shipped a literal `_CANARY_NAME_` or `_LT_` to all twenty witnesses.
The existing guard could not see it: `unresolved()` flags tokens it does *not*
recognise, to catch typos like `_CONTENT_LEN_`, and a correctly spelled
`_CANARY_NAME_` is known, so it passed silently.

`_CONTENT_LENGTH_` resolves **after** mutation, against the final body, because
whether framing stays honest is a campaign knob (`length_policy`: honest, frozen,
absent) and not a constant.

The canary's escaped forms are *derived* (`_CANARY_NAME_PCT_`,
`_CANARY_NAME_JSONESC_`, `_CANARY_VALUE_XMLREF_`) rather than written out,
because a pack that spells `%63himera_f1` by hand is tied to one canary — change
`canary_name` and that alternative encodes nothing in particular, silently
turning a deliberate decoder test into noise.

### 5.3 Twenty witnesses are not twenty witnesses

`go-gin` and `go-nethttp` are both `mime/multipart`; `node-express` and
`node-fastify` are both busboy. A split reported as `accept=15 reject=5` can be a
3-against-2 split once shared parsers are collapsed. The oracle reports both
counts and flags the case where *every* parser appears on both sides — which is
framework glue around a shared parser, not a parser difference.

### 5.4 The canary is mutable, and the signature must survive that

Nothing protects the canary from mutation: it sits inside `<disposition>`, the
same node that holds the `;` `=` `"` framing the mutator is aiming at, and a
string edit picks a byte position uniformly across the whole node. In 600
derivations per pack, the literal canary name was destroyed in 11% (multipart)
to 41% (urlencoded) of mutated inputs.

Leaving it mutable is deliberate — an edit landing on a delimiter is the
highest-yield mutation in this domain, and the canary is collateral in the same
node. What is *not* acceptable is letting the dent reach the finding's identity,
because then one bug is counted many times. See §6 and `docs/oracle.md`.

### 5.5 A finding closes its lineage

From the project plan: *if we find something from a mutation, we stop mutating on
top of that, to avoid duplicate structures.*

Without it: a mutation inserts a bare CR into a multipart boundary and produces a
real split; every further mutation layered on top inherits the bare CR and
reproduces the same split; the campaign spends its remaining budget re-finding
one bug.

With it: a node that yields a finding is kept as evidence and never used as a
parent again, and its already-queued descendants are pruned too. Exploration
flows toward structures whose behaviour is still unknown.

The run summary prints `occurrences per distinct finding`. Near 1.0 means the rule
is working; a large number means it is not and the headline count should not be
trusted. `--no-prune` is the ablation arm.

**The rule's scope, once there is an edge layer.** The argument above is about
the input: *this structure* discriminates parsers, so its children mostly
re-discriminate them. It does not carry over to an intermediary. An input that
changed nothing among the parsers but was rewritten by one proxy has told you
something about the proxy, and nothing about whether its structure is exhausted
as a discriminator — closing it there discards a live branch on irrelevant
evidence. So reporting and pruning are decided separately. `prune_scope` takes
`any` (close on the first pair that fires), `reference` (the default: close only
when the reference edge fires) or `all` (wait for every edge); with one edge
configured the three are the same rule, so nothing recorded before the edge
layer is reinterpreted. Measured effect and its cost: [edges.md](edges.md).

---

## 6. Threats to validity

Stated plainly, because a differential fuzzer's failure mode is publishing its
own bugs as findings.

**Harness bugs look exactly like strict parsers.** During bring-up the contract
gate caught three witnesses that read the raw body *before* the framework's parser
ran, consuming the stream, so the parser reported "could not find starting
boundary" for every input. From outside, that is indistinguishable from a very
strict parser. Mitigation: `witnesses check` sends one unambiguously valid request
of each body type and insists the canary comes back; a witness failing that gate
is broken, not strict.

**A harness bug can even look like the best class of finding.** `quick-xml`
reports CDATA as a distinct event; the Rust helper only accumulated text, so both
Rust witnesses returned an empty value for CDATA content while 18 others returned
it. The oracle correctly flagged a *content disagreement* — and it was ours.
Mitigation: inspect before believing, and treat "two witnesses sharing a language
disagree with everyone else" as a harness smell.

**Shared parsers inflate counts.** Mitigated by §5.3, not eliminated: the
`parser` field is hand-declared and could be wrong.

**Field order is not always recoverable.** `go-fiber` cannot expose it. A
reordering finding involving that witness needs confirmation against raw bytes;
accept/reject and content findings are unaffected.

**Minimization keeps one byte for our benefit.** `Connection: close` cannot be
removed from a minimized request — not because any parser needs it, but because
without it the servers keep the connection open and the transport waits out its
read timeout. A reader of a minimized request should know that line is ours.

**Five Python witnesses share one XML parser.** No Python web framework ships an
XML body parser, so all five reach `xml.etree.ElementTree`. They are five
witnesses on multipart and one on XML; the per-content-type `parser` field makes
that visible, and the independence correction uses it.

**The brain can fabricate provenance.** Mitigated by mechanical quote and
citation checking, not eliminated: a clause can be quoted faithfully and
interpreted wrongly. Readings are the model's, and the discriminating input it
proposes is a hypothesis until a campaign runs it.

**Load affects liveness findings.** Twenty containers share one host. A `hang`
under contention is not a parser behaviour. Mitigated by re-testing, which is
exactly how an early `java-vertx` hang was distinguished from the `rust-actix`
hangs that reproduce 3/3.

---

### Two defects that passing tests did not catch

Both were found by measuring real mutated output, not by reading the code, and
both were invisible to the guard that looked like it covered them. They are
recorded here because they bear directly on numbers reported earlier.

* **Tree mutation shipped literal template tokens** (fixed). Up to 45% of
  mutated XML inputs carried `_LT_` or `_CANARY_NAME_` as literal bytes. Those
  iterations tested nothing: every witness rejected bytes no client would send.
  Any delivery-rate or coverage figure from before the fix is pessimistic by
  roughly that fraction.

* **Signature fragmentation** (fixed). One root cause produced a new "distinct
  finding" for each way the canary was dented — six signatures for one 14/20
  split, verified on the live fleet. This inflates `distinct=`, the headline
  number. Re-examined across the five run databases recorded before the fix:
  55 findings, 3 with no intact canary on any witness, and collapsing by
  verdict-shape merges exactly one pair. So the mechanism was real and the
  recorded results were only lightly affected — lineage pruning stops descent
  after a finding, which limits how many dented variants of one cause get
  explored.

## 7. Reproducibility

A campaign is `(pack digest, seed_start, config)`, and the whole config — every
knob that affects results — is written into the run database at
`campaign.config_json`. Later commands read the campaign's own settings back
rather than assuming defaults: `replay`, `methods` and `minimize` all take the
canary from the run, because scoring against a different field than the campaign
planted would report every witness as having lost it.

A benign input reconstructs from its seed and mutation log. A finding also keeps
its exact bytes.

```bash
chimera replay <db> <input-id>     # deterministic; verdicts do not move
chimera minimize <db>              # ddmin, signature held invariant
chimera methods <db> <input-id>    # the method matrix for that input
```

If a replay's verdicts *do* move, something in the fleet is stateful, and that is
a bug in the witness rather than a finding.
