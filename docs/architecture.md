# Architecture

Chimera asks one question, several hundred thousand times:

> Given these exact bytes, what did each framework's **default body parser**
> think the first form field was?

Everything in the system exists to make that question cheap to ask, precise to
answer, and honest to report.

## The loop

```
                   ┌──────────────────────┐
                   │   RFC corpus         │  rfcs/index.yaml + cache
                   │   (15 RFCs, sliced)  │
                   └──────────┬───────────┘
                              │ ABNF extracted mechanically
                              ▼
                   ┌──────────────────────┐
                   │   RFC brain          │  chimera/brain
                   │   (Claude, schema-   │  grammar + falsifiable
                   │    constrained)      │  hypotheses
                   └──────────┬───────────┘
                              │ validated grammar pack (YAML)
                              ▼
   ┌───────────────────────────────────────────────────┐
   │  grammar engine          chimera/grammar          │
   │  derive(pack, seed) -> input tree -> raw bytes    │
   │  mutate: tree regrow | single-byte string edit    │
   └──────────┬────────────────────────────────────────┘
              │ exact bytes
              ▼
   ┌──────────────────────┐        ┌─────────────────────────┐
   │  raw transport       │───────▶│  20 echo witnesses        │
   │  chimera/transport   │        │  8 languages, 1 contract│
   │  (sockets, no HTTP   │◀───────│  witnesses/               │
   │   client library)    │        └─────────────────────────┘
   └──────────┬───────────┘
              │ 20 reports
              ▼
   ┌──────────────────────┐
   │  oracle              │  per-witness verdict, then
   │  chimera/oracle      │  cross-witness differential class
   └──────────┬───────────┘
              │ finding? signature?
              ▼
   ┌──────────────────────┐
   │  lineage ledger      │  finding -> node CLOSED for descent
   │  chimera/lineage     │  signature -> witnesses clustered
   └──────────┬───────────┘
              │ summarised feedback
              └──────────────▶ back to the brain
```

## Why each boundary is where it is

**The transport uses no HTTP client library.** `requests` and `httpx` normalise
exactly what is under test: they recompute Content-Length, reject a header
containing NUL, re-case field names, and refuse to send a malformed request line
at all. A differential fuzzer that lets a client library pre-clean its inputs is
measuring the client library. So: socket, write bytes, read until quiet.

**Placeholders resolve in two phases.** `_BOUNDARY_`, `_CANARY_NAME_` and the
rest are baked into the derivation tree *before* mutation, so a single-byte edit
turns `chimeraBOUNDARY` into `chimeraBOUNDAR` — a delimiter-edge input — rather
than turning `_BOUNDARY_` into `_OUNDARY_`, which is a corrupted template token
no parser will ever see. `_CONTENT_LENGTH_` resolves *after* mutation, against
the final body, because whether framing stays honest is a campaign knob
(`length_policy`) and not a constant.

**The oracle's verdict taxonomy is deliberately wide.** Collapsing "rejected"
and "accepted but produced different content" into one failure bucket throws
away the most dangerous finding class: two components that both accept a request
and disagree about what it contains. Nothing errors, and the system is
inconsistent with itself.

**Field order is part of the contract.** The success criterion is about the
*first* field, so a witness that serialises from a hash map manufactures
reordering findings that are harness bugs. Where a framework's API genuinely
cannot expose emission order (`go-fiber`), the witness says so in a comment and
sorts for determinism, and the limitation is recorded in
`witnesses/_contract/README.md`.

**The ledger closes a node on a finding.** See `docs/oracle.md` — this is the
plan's dedup rule, and the reason a campaign's budget goes to unexplored
structures instead of to one bug in a thousand costumes.

## What the system is built around

| | Chimera |
|---|---|
| Unit of comparison | body parsers — 20 witnesses, 8 languages, 19 parsers |
| Deployment | each witness reachable through configurable edges (CDN, load balancer, proxy); a finding is scoped to an `(edge, witness)` pair |
| Oracle | per-witness parse verdict, six differential classes, parser-independence correction, stability re-testing |
| Search | lineage ledger; descent closed below a finding |
| Dedup | behavioural signature clustering, canary-canonicalised |
| Grammar source | hand-written seed packs plus RFC-derived synthesis |
| Interchange modes | HTTP method and Content-Type, both byte-exact |

## Grammar-format interoperability

The loader reads two formats. One is Chimera's own YAML. The other is the
Python `config` format used by T-Reqs (Jabiyev et al., CCS 2021):
`config.grammar`, `opt(prob=)` markup, `symbol_mutation_types` (`0` = tree,
`1` = string), `symbol_pool` and `char_pool`, all with their published
meanings. `grammars/treqs-baseline.py` is that project's example grammar,
unmodified, and it loads.

Reading that format is a deliberate interoperability choice, not a dependency:
a claim that one system finds what another does not is only a claim if both can
be run on identical grammars and identical seeds. Nothing in Chimera's
derivation engine, oracle, fleet or search is inherited from it.

## Reproducibility

A campaign is `(pack digest, seed_start, config)`. The config, including every
knob that affects results, is written into the run database at
`campaign.config_json`. A benign input is reconstructible from its seed and
mutation log; a finding also keeps its exact bytes, because a bug report should
carry a seed, not a 4 KB blob.

`chimera replay <db> <input-id>` re-sends a stored input and prints the verdicts.
It is deterministic: run it three times and the verdicts do not move. If they
do, something in the fleet is stateful and that is a bug in the witness, not a
finding.
