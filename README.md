# Chimera

A grammar-based differential fuzzer for **HTTP request body parsers**.

Chimera generates a request from an RFC-derived grammar, plants a canary form
field in it, delivers the identical bytes to 20 web frameworks across 8
languages, and asks each one what its *default* body parser extracted. A finding
is a disagreement — and the most valuable kind is two frameworks that both
accept the request and report different content, because nothing errors anywhere
and two components of one system hold different data.

Chimera's own contributions are the unit of comparison (body parsers, reached
through configurable edge deployments), the oracle, and a search strategy that
stops re-finding the same bug. Its grammar loader also accepts the config
format used by [T-Reqs][treqs] (Jabiyev et al., CCS 2021), so grammars and
seeds written for that format can be run here unchanged — interoperability
with prior work, so results can be compared on identical inputs.

[treqs]: https://github.com/bahruzjabiyev/t-reqs

## Quick start

```bash
make install            # venv + editable install
make up                 # build and start all 20 witnesses, then verify the contract
make fuzz N=5000        # run a campaign
chimera report runs/chimera-run.sqlite
```

If `make up` fails with `failed to add the host (veth…) <=> sandbox (veth…) pair
interfaces: operation not supported`, Docker's bridge driver is unavailable. Use
`make up-host` instead, which runs the fleet under host networking. On Arch this
usually means the running kernel's modules were removed by an update — check
`uname -r` against `ls /lib/modules/`; a reboot fixes it.

## The five parts

| Part | Where | What it does |
|---|---|---|
| **1. RFC brain** | `chimera/brain` | Reads 70 RFCs (36 current, 34 superseded), extracts ABNF mechanically, hunts underspecified clauses, emits validated grammar packs. |
| **2. Fuzzer** | `chimera/grammar` | Grammar derivation and mutation, byte-exact and seed-reproducible. |
| **3. Witness fleet** | `witnesses/` | 20 echo servers, 8 languages, 19 distinct body parsers, one response contract. Reachable through configurable **edges** (reverse proxies, load balancers), so an observation is an `(edge, witness)` pair. |
| **4. Oracle** | `chimera/oracle` | Per-witness verdicts, six differential classes, behavioural signatures, parser-independence correction, stability re-testing, delta-debugging. |
| **5. Method interchange** | `chimera/methods` | Replays identical bytes across every method, registered and malformed. |
| **5b. Content-Type interchange** | `chimera/mediatype` | Holds the body, varies what it claims to be. Declared types rendered from the packs' own rules, each with its RFC citation. |

Plus `chimera/lineage`, which implements the plan's dedup rule: **a mutation that
yields a finding is never mutated on top of.**

## Why that rule matters

A grammar fuzzer that simply draws a seed, mutates, sends and repeats will
sink its budget into one bug. If a mutation finds a real split — say a bare CR
inside a multipart boundary — every further mutation on top of it inherits the
bare CR and reproduces the same split.

Chimera closes a node once it yields a finding: kept as evidence, never a parent
again. Exploration flows toward structures whose behaviour is still unknown.
Shape-coverage dedup and signature clustering layer on top, which is what turns
"4,000 findings" into "6 bugs". The run summary prints `occurrences per distinct
finding`; near 1.0 means the rule is working, a large number means it is not and
the headline count should not be trusted.

**How much of the fleet has to fire** is a separate question from whether the
result is worth reporting, and `prune_scope` answers it. The rule's argument is
about the *input* — a structure that discriminates parsers will re-discriminate
them in its children. That argument does not transfer to an edge: "haproxy
stripped a trailing space" is a fact about haproxy, not evidence that this
structure is mined out. The default, `reference`, closes a node only when the
reference edge fires, so an input that moved only an edge stays open. Measured
over four matched seeds it raises distinct findings per delivered input by about
31%, nearly doubling distinct edge effects, at 1.24 repeats per signature
instead of 1.08. With one edge configured all scopes are the same rule — see
[docs/edges.md](docs/edges.md).

`chimera fuzz --no-prune` is the ablation arm.

## The fleet

All 20 witnesses parse **all four body types** — multipart, form-urlencoded, JSON
and XML — and declare their parser *per content type*, so the oracle can see that
five Python witnesses are five parsers on multipart and one on XML.

| Language | Witnesses | Parsers (multipart) |
|---|---|---|
| Python | flask, django, fastapi, aiohttp, tornado | werkzeug, django multipartparser, python-multipart, aiohttp.multipart, tornado.httputil |
| Node | express, fastify, koa, hapi | busboy (×2), formidable, pez |
| Go | net/http, gin, fiber | mime/multipart (×2), fasthttp |
| Rust | actix-web, axum | actix-multipart, multer |
| Java | spring-boot, vert.x | tomcat-fileupload, netty decoder |
| Ruby | sinatra, rails | rack-multipart, actiondispatch |
| PHP | php-builtin | php-src rfc1867 |
| .NET | aspnetcore | kestrel MultipartReader |

Pairs are deliberate. `go-nethttp` and `go-gin` share `mime/multipart`, so a
split between them is framework glue, not a parser difference. `php-native`
parses in C inside the SAPI before user code runs, so it rarely reports a parse
error at all — a split where everything else rejects and PHP accepts is the
expected shape of a PHP finding.

Every witness obeys one contract (`witnesses/_contract/README.md`). The two
invariants that matter most: **always answer 200 with a report**, so a parser
refusal is distinguishable from the request never arriving; and **field order is
the parser's order**, because the success criterion is about the *first* field.

## Commands

```bash
chimera witnesses check                      # fleet health + contract conformance
chimera grammar lint <pack>...             # validate without sending
chimera grammar sample <pack> -n 5 --mutate 2
chimera fuzz -c campaign.yaml
chimera replay <db> <input-id>             # re-send one stored input
chimera methods <db> <input-id>            # method interchangeability matrix
chimera report <db>
chimera brain fetch | abnf | synthesize | refine
```

## Example finding

From a 400-iteration run against all 20 witnesses — one request, **five distinct
interpretations**:

```
POST /chimera HTTP/1.1
Content-Type: multipart/form-data; BOUNDARY=chimeraBOUNDARY ; boundary=decoy
Content-Length: 138
...
--chimeraBOUNDARY
Content-Disposition: form-data; name*=UTF-8''chimera_f1
 Content-Type: text/plain

chimera_v1
--chimeraBOUNDARY--
```

Uppercase `BOUNDARY=`, a space before the `;`, a decoy `boundary=decoy`
parameter, an RFC 8187 extended `name*=` parameter, and an obs-folded
continuation line.

| Parser | First field it reported |
|---|---|
| `py-aiohttp` | `chimera_f1=chimera_v1` — correct |
| `py-django` | `chimera_f1=chimera_v1\r\n--chimeraBOUNDARY--` — **value runs past the close delimiter** |
| `node-fastify` (busboy) | `chimera_f1Content-Type:text/plain=chimera_v1` — **folded line absorbed into the name** |
| `dotnet-aspnet` | `=chimera_v1` — name empty, `name*` ignored |
| 7 others | accepted, found no fields |
| 11 others | rejected outright |

A separate input in the same run made `java-vertx` **hang** past the 5s read
timeout while 19 other witnesses answered — recorded as a `liveness` finding, not
a parse rejection.

Both reproduce deterministically under `chimera replay`. Neither has been
manually confirmed against the specifications yet: the oracle reports what the
parsers did, and attributing a finding to a specific clause is the researcher's
next step, not the tool's.

## Configuring the planted field

The oracle looks for one field, and both halves of it are configurable:

```yaml
# campaign.yaml
canary_name: field_alpha
canary_value: value_beta
```

Every downstream command reads it back from the run database rather than
assuming a default, so `replay`, `methods` and `minimize` score against the same
field the campaign planted. `chimera witnesses check --canary-name X
--canary-value Y` probes the fleet with a different one.

Grammars never write the canary out literally — they use `_CANARY_NAME_` and
`_CANARY_VALUE_`, plus **derived** escaped forms (`_CANARY_NAME_PCT_`,
`_CANARY_NAME_JSONESC_`, `_CANARY_VALUE_XMLREF_`) so that a rule asking "does
this parser decode the key before matching it?" stays meaningful whatever the
canary is. A pack that spelled `%63himera_f1` by hand would be tied to one
canary and would silently degrade into noise under any other.

One constraint, checked and explained rather than discovered: the canary is a
field **name** in four different grammars, and they do not accept the same
names. `user[email]` is not a legal XML element name, so
`canary_format_problems()` says so instead of letting the coverage table read
"xml: 5/20" as if fourteen witnesses lacked XML support.

## Docs

- [`docs/methodology.md`](docs/methodology.md) — **start here**: the question, the
  full pipeline diagram, a trace of one input's life, every part in detail,
  threats to validity
- [`docs/walkthrough.md`](docs/walkthrough.md) — the five parts in plain terms,
  then one real input traced from derivation to recorded finding
- [`docs/architecture.md`](docs/architecture.md) — the loop, and why each boundary is where it is
- [`docs/edges.md`](docs/edges.md) — deployments in front of the witnesses; why
  an observation is an `(edge, witness)` pair
- [`docs/oracle.md`](docs/oracle.md) — verdicts, differential classes, the pruning rule
- [`docs/grammar-format.md`](docs/grammar-format.md) — both grammar formats, placeholders, mutation policy
- [`docs/brain.md`](docs/brain.md) — RFC ingestion, validation, cost, feedback
- [`docs/adding-witnesses.md`](docs/adding-witnesses.md) — the contract, and what to add next
- [`docs/first-brain-call.md`](docs/first-brain-call.md) — runbook for the first paid
  synthesis call: **not yet done**, and the brain is unverified until it is
- [`witnesses/_contract/README.md`](witnesses/_contract/README.md) — the witness contract invariants

## Why the corpus includes obsolete specifications

A parser implements whatever was current when it was written, and then keeps
that behaviour for a decade for compatibility. RFC 2616 is obsolete and still
predicts deployed HTTP/1.1 behaviour better than RFC 9112 does. php-src's
multipart parser is called `rfc1867.c`; RFC 1867 was declared HISTORIC in 2000.
RFC 4627 *required* a JSON text to be an object or array, which is why some
parsers still reject a bare top-level string.

So 34 of the 70 indexed RFCs are superseded, every number and obsoletion
relation was verified against rfc-editor.org's own index rather than recalled,
and `scripts/rfc_graph.py --check` walks the obsoletion closure and fails if any
relative is neither listed nor explicitly excluded with a reason.

That also makes a second kind of ambiguity available: **two specifications that
answer the same question differently**. RFC 3023 §3.1 gives the Content-Type
charset parameter precedence over an XML declaration's own encoding; RFC 7303
obsoletes it and resolves the same question the other way. A body whose
declaration and charset disagree is decoded as different text by parsers written
against each, with no error on either side — and `grammars/xml-core.yaml` is
built to reach exactly that.

## Status

Verified end to end on real traffic.

- **All 20 witness images build; 20/20 parse all 4 body types.**
  `chimera witnesses check --strict` probes every witness with one unambiguously
  valid request of each type and insists the canary comes back.
- A 300-iteration campaign across multipart + XML produced 29 findings, every
  one re-tested 3/3 stable, with parser-independence notes attached.
- **200 tests** cover the grammar engine, oracle, lineage ledger, replay
  determinism, method and Content-Type interchange, the edge layer, prune
  scope, ambiguity scanning, stability classification, ddmin, schema migration,
  and fleet/contract consistency.
- The brain's deterministic half runs (70-RFC fetch, ABNF extraction, ambiguity
  scan, corpus budgeting, section validation). **No synthesis call has been made
  against the API** — that spends money and is the first thing to try next.

### What bring-up actually caught

The contract gate and the oracle together caught a long list of harness bugs
that would otherwise have been published as findings:

- Three witnesses read the raw body *before* the framework's parser ran,
  consuming the stream — so the parser reported "could not find starting
  boundary" for every input, indistinguishable from a very strict parser.
- Both Rust witnesses ignored `PORT` and collided on 8080 under host networking.
- `quick-xml` reports CDATA as a distinct event; my helper only accumulated
  text, so both Rust witnesses returned an empty value for any CDATA content
  while 18 others returned it. The oracle correctly flagged a *content
  disagreement* — and it was mine, not the parsers'.
- Ruby 3.3 dropped REXML from its default gems, and `LoadError` is a
  `ScriptError`, not a `StandardError`, so it escaped the rescue entirely and
  WEBrick answered 200 with an empty body.
- `java-spring` read `getInputStream()` before `getParameterMap()`, so Tomcat
  found nothing left to parse on every urlencoded request.

None of these are visible in a campaign summary. All were caught by one valid
request per body type, or by a finding that did not survive inspection.

See `plan.md` for the original project definition and `TODO.md` for what is
done and what is next.
