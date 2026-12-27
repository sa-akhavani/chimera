# Grammar format

Two formats load. Both compile to the same internal `GrammarPack`.

## T-Reqs `.py` config (compatibility)

A Python file that assigns to a `config` object, exactly as upstream T-Reqs
expects. `grammars/treqs-baseline.py` is the published example grammar,
unmodified.

```python
config.grammar = {
    '<start>':       ['<request>'],
    '<method-name>': ['(GET, opt(prob=0.99))', 'HEAD', 'POST'],
    '<newline>':     ['\r\n'],
}
config.symbol_mutation_types = {'<method-name>': 1, '<newline>': 1}  # 0=tree, 1=string
config.symbol_pool = ['<method-name>', '<newline>']
config.char_pool = [chr(i) for i in range(0x00, 0x80)]
config.min_num_mutations = 1
config.max_num_mutations = 1
```

> The loader **executes** this file. It is a grammar the researcher wrote or
> vendored, in a format whose upstream also executes it. Read any such file from
> elsewhere before loading it.

## Chimera `.yaml` pack (preferred)

What the brain emits and what new work should use. It is diffable, carries RFC
provenance per rule, and cannot execute code — which matters when the author is
a language model.

```yaml
name: multipart-core
start: "<start>"

provenance:
  author: hand-written
  basis: "RFC 2046 §5.1, RFC 7578 §4"

mutation:
  min: 1
  max: 2
  char_pool: framing        # named pool, see below
  symbols:
    "<boundary-decl>": string
    "<part-headers>": tree

rules:
  "<start>":
    alternatives: ["<request>"]

  "<boundary-decl>":
    rfc: "2046"
    section: "5.1.1"
    note: >-
      Trailing whitespace is significant: RFC 2046 says the delimiter is the
      boundary with trailing space stripped, which several parsers skip.
    alternatives:
      - "(_BOUNDARY_, opt(prob=0.6))"
      - "_BOUNDARY_ "
      - "_BOUNDARY_--"
```

A rule may also be written as a bare list when it needs no metadata:

```yaml
  "<space>": [" "]
```

## Alternatives

An alternative is a string of literal bytes and `<nonterminal>` references.
**Nothing else is interpreted** — no regex, no repetition operator, no optional
brackets. Express repetition and optionality as explicit alternatives. This is a
deliberate constraint: it keeps the derivation trivially analysable, which is
what makes shape fingerprinting and left-recursion detection possible.

`(ALTERNATIVE, opt(prob=0.9))` pins one alternative's probability. The remaining
mass is split evenly among the unannotated ones — so
`['(GET, opt(prob=0.99))', 'HEAD', 'POST']` gives GET 99% and the other two
0.5% each.

## Placeholders

| Placeholder | Resolved | Value |
|---|---|---|
| `_HOST_` | early | Host header value |
| `_URI_` | early | request witness |
| `_REQUEST_ID_` | early | per-request correlation id (echoed as `X-Chimera-Id`) |
| `_BOUNDARY_` | early | canonical multipart boundary token |
| `_CANARY_NAME_` | early | the field name the oracle looks for |
| `_CANARY_VALUE_` | early | the field value the oracle looks for |
| `_CONTENT_LENGTH_` | **late** | per `length_policy`, against the final body |
| `_BODY_LENGTH_` | **late** | always the true body length |

"Early" means substituted into the tree's terminals at derivation, **before any
mutation**. That ordering matters: a byte deleted from a baked-in boundary
yields `chimeraBOUNDAR`, a real delimiter-edge input. A byte deleted from an
unsubstituted `_BOUNDARY_` would yield `_OUNDARY_`, a corrupted template token
that no parser will ever see.

`_CONTENT_LENGTH_` is late because it depends on the post-mutation body, and
because whether framing stays honest is a campaign knob:

- `honest` — exact byte count. Isolates body-parser behaviour.
- `frozen` — the pre-mutation length. Mutations desynchronise framing.
- `absent` — renders empty, leaving the header valueless.

An unknown `_LIKE_THIS_` token is a typo. `chimera grammar lint` and the
campaign's preflight both catch it before a run starts; a mutated input is
allowed to contain one, because by then it is just bytes.

**Every body pack must be able to emit the canary.** A pack that cannot place
`_CANARY_NAME_` scores 20 identical rejections and looks, in the summary,
exactly like a pack that found nothing. The brain's output is rejected if no
rule can emit it, and `tests/test_grammar.py` asserts it for the shipped packs.

## Mutation policy

Per symbol, one of:

- **`tree`** — replace the subtree with a fresh derivation of a symbol drawn
  from `symbol_pool` (or, if that is empty, from the node's own children, which
  is T-Reqs' behaviour). Use for structural symbols.
- **`string`** — insert, replace or delete one byte from `char_pool`. Use for
  delimiter-bearing symbols: a single-byte edit at a boundary or separator is
  the highest-yield mutation in this domain.

Named `char_pool` values: `ascii-control`, `ascii-printable`, `ascii-full`,
`latin1-high`, `byte-full`, and `framing` — the eleven bytes that actually
decide HTTP framing and multipart boundaries (`\r \n \t SP : ; - " = , NUL`).
`framing` is usually the right choice; a random printable byte in the middle of
a field value mostly just changes the value.

A list of literal strings works too, for a bespoke pool.

## Composing packs

Packs merge left to right; later packs win on symbol collisions.

```bash
chimera fuzz -p grammars/multipart-core.yaml -p grammars/generated/refined.yaml
```

That is how a brain-generated pack extends a hand-written baseline without
replacing it — and the baseline must stay, or a regression run cannot reproduce
the findings that justified the refinement.

## Validation

`chimera grammar lint <pack>...` checks, without sending anything:

- the start symbol has a rule
- every referenced nonterminal is defined
- no rule has zero alternatives
- the mutation policy names only real symbols
- unreachable rules (reported as dead weight, not an error)

The brain's output additionally gets left-recursion detection, a canary
reachability check, and verification that every cited ABNF rule name actually
appears in the RFC corpus. A fabricated citation is the one failure mode of
LLM-authored grammar that would quietly corrupt a paper's claims, so it is
checked mechanically rather than trusted.
