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
   │  raw transport       │───────▶│  20 echo targets        │
   │  chimera/transport   │        │  8 languages, 1 contract│
   │  (sockets, no HTTP   │◀───────│  targets/               │
   │   client library)    │        └─────────────────────────┘
   └──────────┬───────────┘
              │ 20 reports
              ▼
   ┌──────────────────────┐
   │  oracle              │  per-target verdict, then
   │  chimera/oracle      │  cross-target differential class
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
*first* field, so a target that serialises from a hash map manufactures
reordering findings that are harness bugs. Where a framework's API genuinely
cannot expose emission order (`go-fiber`), the target says so in a comment and
sorts for determinism, and the limitation is recorded in
`targets/_contract/README.md`.

**The ledger closes a node on a finding.** See `docs/oracle.md` — this is the
plan's dedup rule and the main thing Chimera adds to T-Reqs' search strategy.

## Relationship to T-Reqs

Chimera reimplements T-Reqs' input-tree core rather than forking it, but keeps
the grammar format byte-compatible: `grammars/treqs-baseline.py` is the
published example grammar, unmodified, and it loads. `config.grammar`,
`opt(prob=)` markup, `symbol_mutation_types` (`0` = tree, `1` = string),
`symbol_pool` and `char_pool` all mean what they mean upstream.

That compatibility is not nostalgia. "Chimera found N findings T-Reqs did not"
is only a claim if the same grammar and the same seeds can run through both.

What is new:

| | T-Reqs | Chimera |
|---|---|---|
| Target of comparison | proxy/origin chains, request smuggling | body parsers, 20 targets, 8 languages |
| Oracle | response differences between two hops | per-target parse verdict + 6 differential classes |
| Search | draw seed, mutate, repeat | lineage ledger; descent closed below a finding |
| Dedup | none | behavioural signature clustering |
| Grammar source | hand-written | hand-written seed packs + RFC-derived synthesis |
| Methods | one grammar symbol | its own campaign mode, byte-exact swapping |

## Reproducibility

A campaign is `(pack digest, seed_start, config)`. The config, including every
knob that affects results, is written into the run database at
`campaign.config_json`. A benign input is reconstructible from its seed and
mutation log; a finding also keeps its exact bytes, because a bug report should
carry a seed, not a 4 KB blob.

`chimera replay <db> <input-id>` re-sends a stored input and prints the verdicts.
It is deterministic: run it three times and the verdicts do not move. If they
do, something in the fleet is stateful and that is a bug in the target, not a
finding.
