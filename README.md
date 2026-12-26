# Chimera

A grammar-based differential fuzzer for **HTTP request body parsers**.

Chimera generates a request from an RFC-derived grammar, plants a canary form
field in it, delivers the identical bytes to 20 web frameworks across 8
languages, and asks each one what its *default* body parser extracted. A finding
is a disagreement — and the most valuable kind is two frameworks that both
accept the request and report different content, because nothing errors anywhere
and two components of one system hold different data.

It is a descendant of [T-Reqs][treqs] (Jabiyev et al., CCS 2021) and keeps its
grammar format byte-compatible, so published T-Reqs grammars and seeds still
run. What is new is the target of comparison (body parsers, not proxy chains),
the oracle, and a search strategy that stops re-finding the same bug.

[treqs]: https://github.com/bahruzjabiyev/t-reqs

## Quick start

```bash
make install            # venv + editable install
make up                 # build and start all 20 targets, then verify the contract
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
| **1. RFC brain** | `chimera/brain` | Reads 15 RFCs, extracts ABNF mechanically, emits validated grammar packs and falsifiable hypotheses. |
| **2. Fuzzer** | `chimera/grammar` | T-Reqs-compatible derivation and mutation, byte-exact and seed-reproducible. |
| **3. Target fleet** | `targets/` | 20 echo servers, 8 languages, 18 distinct body parsers, one response contract. |
| **4. Oracle** | `chimera/oracle` | Per-target verdicts, six differential classes, behavioural signatures, feedback to the brain. |
| **5. Method interchange** | `chimera/methods` | Replays identical bytes across every method, registered and malformed. |

Plus `chimera/lineage`, which implements the plan's dedup rule: **a mutation that
yields a finding is never mutated on top of.**

## Why that rule matters

Stock T-Reqs draws a seed, mutates, sends, repeats. If a mutation finds a real
split — say a bare CR inside a multipart boundary — every further mutation on
top of it inherits the bare CR and reproduces the same split. The campaign
spends its remaining budget re-finding one bug.

Chimera closes a node once it yields a finding: kept as evidence, never a parent
again. Exploration flows toward structures whose behaviour is still unknown.
Shape-coverage dedup and signature clustering layer on top, which is what turns
"4,000 findings" into "6 bugs". The run summary prints `witnesses per distinct
finding`; near 1.0 means the rule is working, a large number means it is not and
the headline count should not be trusted.

`chimera fuzz --no-prune` is the ablation arm.

## The fleet

| Language | Targets | Parsers |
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

Every target obeys one contract (`targets/_contract/README.md`). The two
invariants that matter most: **always answer 200 with a report**, so a parser
refusal is distinguishable from the request never arriving; and **field order is
the parser's order**, because the success criterion is about the *first* field.

## Commands

```bash
chimera targets check                      # fleet health + contract conformance
chimera grammar lint <pack>...             # validate without sending
chimera grammar sample <pack> -n 5 --mutate 2
chimera fuzz -c campaign.yaml
chimera replay <db> <input-id>             # re-send one stored input
chimera methods <db> <input-id>            # method interchangeability matrix
chimera report <db>
chimera brain fetch | abnf | synthesize | refine
```

## Example finding

From a 400-iteration run against all 20 targets — one request, **five distinct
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
timeout while 19 other targets answered — recorded as a `liveness` finding, not
a parse rejection.

Both reproduce deterministically under `chimera replay`. Neither has been
manually confirmed against the specifications yet: the oracle reports what the
parsers did, and attributing a finding to a specific clause is the researcher's
next step, not the tool's.

## Docs

- [`docs/architecture.md`](docs/architecture.md) — the loop, and why each boundary is where it is
- [`docs/oracle.md`](docs/oracle.md) — verdicts, differential classes, the pruning rule
- [`docs/grammar-format.md`](docs/grammar-format.md) — both grammar formats, placeholders, mutation policy
- [`docs/brain.md`](docs/brain.md) — RFC ingestion, validation, cost, feedback
- [`docs/adding-targets.md`](docs/adding-targets.md) — the contract, and what to add next
- [`targets/_contract/README.md`](targets/_contract/README.md) — the target contract invariants

## Status

Scaffold and boilerplate, verified end to end on real traffic.

- **All 20 target images build, and 20/20 pass the contract check** across 8
  languages — `chimera targets check` sends one unambiguously valid request and
  insists every target recovers the canary and reports a conforming document.
- A 400-iteration campaign against the full fleet produced **22 findings, 21 of
  them behaviourally distinct** (1.05 witnesses per finding): 9 content
  disagreements, 12 split-accepts, 1 liveness. Findings replay deterministically.
- 59 tests cover the grammar engine, oracle, lineage ledger, method swapping,
  and fleet/contract consistency.
- The brain's code paths are complete and its deterministic parts (RFC fetch,
  ABNF extraction, schema, validation) are exercised, but **no synthesis call
  has been made against the API** — that spends money and is the first thing to
  try next.

The contract gate earned its place during bring-up: it caught six targets that
would otherwise have produced plausible-looking nonsense. Three Ruby/Python
targets read the raw body *before* the framework's parser ran, consuming the
stream so the parser reported "could not find starting boundary" for every
input — indistinguishable from a very strict parser. Both Rust targets ignored
`PORT` and collided on 8080 under host networking. None of these are visible in
a campaign summary; all were caught by one valid request.

See `plan.md` for the original project definition.
