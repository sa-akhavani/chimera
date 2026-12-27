# The RFC brain

The brain turns normative specification text into fuzzer grammar, and oracle
results into more grammar. It is the part of Chimera that is a language model,
so it is also the part with the most scaffolding around it.

## Pipeline

```
rfcs/index.yaml ──▶ fetch + cache ──▶ section slicing ──▶ cached system prefix
                                            │
                        mechanical ABNF extraction (extract.py)
                                            │
                                            ▼
                             schema-constrained emission
                                            │
                        ┌───────────────────┴──────────────────┐
                        ▼                                      ▼
              structural validation                  provenance validation
              - every ref defined                    - cited ABNF names exist
              - no left recursion                      in the corpus
              - canary reachable
                        └───────────────────┬──────────────────┘
                                            ▼
                               grammars/generated/<name>.yaml
```

Every step before emission is deterministic. That is the design: the model is
asked to *translate and extend* a known-correct rule set, not to recall one.

## Why ABNF is extracted mechanically first

ABNF is the normative part, and it is the part a language model is most likely
to produce a plausible-looking variant of. Pulling it verbatim out of the RFC
text and putting it in the prompt means the model builds on real syntax. Then
every rule it claims an ABNF basis for is checked back against the extracted
set, and a citation to a rule name appearing in no indexed RFC is reported as
`unverifiable`.

A fabricated citation is the one failure mode here that would quietly corrupt a
paper's claims — a rule that *looks* RFC-derived, cites a section, and is
invented. So it is checked, not trusted.

`chimera brain abnf -t multipart` shows the extraction with no API call.

## Cost

The corpus is tens of thousands of tokens and is byte-identical across every
call in a session, so it goes in a cached system block with a 1h TTL. The
volatile part — the specific ask, the oracle feedback — goes in `messages`,
after the cached prefix.

Caching is a prefix match, so **nothing per-request may appear before the
corpus**. `build_corpus_block` iterates the index in file order and never sorts
per call or keys on a set, because any reordering invalidates the cache and
silently triples the cost of a synthesis session. `chimera brain synthesize`
prints the cache hit ratio; if it is 0% on a second call, something upstream of
the corpus is varying.

Section slicing matters for the same reason: a full RFC 9110 is ~250k
characters, and the clauses that describe field and body syntax are a fraction
of that. `rfcs/index.yaml` names the sections per RFC; leave `sections` empty
for the whole document.

## Hunting ambiguity, not just syntax

A grammar derived only from ABNF produces *valid* requests, and valid requests
mostly agree. The disagreements live where the prose is vague.

So the brain hunts those clauses first, in two deterministic-then-interpretive
stages:

**1. Scan (free, no API call).** `chimera brain scan` greps the corpus for
clauses carrying a permissive RFC 2119 keyword (`SHOULD`, `MAY`, `OPTIONAL` —
not `MUST`, which is where implementations agree) or one of ~30 hedging phrases:
"undefined", "implementation-defined", "for historical reasons", "tolerant",
"silently", "arbitrary". Each candidate carries its RFC, section and line.

Candidates are *ranked*, not truncated — an arbitrary first-N would be dominated
by whichever RFC is first in the index. Preference order: clauses that are both
permissive and hedged, then superseded documents, then spread across RFCs so one
verbose specification cannot crowd out the rest.

On the multipart and XML topics this finds 179 candidates across 16 RFCs,
and the top of the ranking is genuinely the right material — RFC 7578 §4.2's
"filenames MAY be percent-encoded", §4.7's deprecated-but-still-sent
Content-Transfer-Encoding, RFC 1867 §3.3's "arbitrary".

**2. Interpret.** `chimera brain ambiguities` asks which candidates actually
admit two *implementations*, which is a narrower test than "the text is vague".
Each record carries the clause quoted verbatim, at least two readings with their
consequences, a discriminating input, whether the divergence can reach the first
parsed field, and a confidence.

The clause quote is **checked back against the text that was supplied**. A
fabricated quote — an ambiguity that reads plausibly, cites a section, and is
invented — is the failure mode that would quietly corrupt a paper, so it is
verified rather than trusted. Unverified entries are reported and excluded from
grammar synthesis.

## Cross-specification conflicts

The corpus deliberately contains superseded documents, which makes a second kind
of ambiguity available: two specifications that answer the same question
differently.

The canonical case is XML charset resolution. RFC 3023 §3.1 gives the
Content-Type charset parameter precedence over the XML declaration's own
encoding; RFC 7303 obsoletes 3023 and resolves the same question differently. A
body whose declaration and charset parameter disagree is therefore decoded as
different text by parsers written against each, with no error on either side.

`find_conflicts` pairs current with superseded documents by topic and asks for
exactly that: questions where **the same bytes** are handled differently. The
schema's `same_bytes_differ` flag is the whole test — a difference in wording,
scope or registration procedure is not something a fuzzer can observe, and "the
two differ only in presentation" is a common and useful answer.

## Hypotheses

The brain emits falsifiable predictions alongside the grammar — not topics,
claims a run can refute. They are stored with the pack and are what the
refinement step is scored against.

This is the honest part of the loop. A hypothesis that the data refutes is
supposed to be recorded as refuted and abandoned; the refine prompt says so
explicitly. An LLM handed its own earlier hypothesis will otherwise tend to
return it confirmed.

## Feedback

`chimera brain refine <db>` feeds back three summaries, not raw logs — a
campaign produces hundreds of thousands of verdict rows, and dumping them would
cost a fortune and bury the signal:

1. **Per-witness verdict histogram** — which parsers are permissive, which strict.
2. **Coverage gaps** — witnesses accepting almost nothing. This is a grammar
   failure, not a result, and it is the most common way a campaign wastes budget.
3. **One witness per distinct signature**, with its raw bytes, control
   characters escaped so the interesting byte is visible.

Point 3 is where the pruning rule pays off twice: because descent below a
finding is closed, each signature has a small witness set and a clean first
example, so the feedback is one sharp instance per behaviour rather than a
thousand near-duplicates of the same one.

The resulting pack is **additive**. Merge it onto the campaign's packs rather
than replacing them, or a regression run cannot reproduce the findings that
justified it:

```bash
chimera fuzz -p grammars/multipart-core.yaml -p grammars/generated/refined.yaml
```

## Running it

Credentials: `ant auth login` once, and the SDK picks the profile up with no
environment variable set. An `ANTHROPIC_API_KEY` works too.

```bash
chimera brain fetch                        # download + cache the 70 RFCs
chimera brain corpus                       # size per topic; validate sections
chimera brain scan -t multipart            # ambiguity candidates, no API call
chimera brain ambiguities -t multipart     # interpret them (costs money)
chimera brain abnf -t multipart            # inspect extraction, no API call
chimera brain synthesize -t multipart -t encoding \
  --ambiguities grammars/generated/ambiguities.yaml \
  -f "Content-Disposition parameter parsing: quoting, duplication, RFC 2231 \
      continuations alongside a plain filename" \
  --extend grammars/multipart-core.yaml
chimera brain refine runs/campaign.sqlite --current grammars/multipart-core.yaml
```

`CHIMERA_BRAIN_OFFLINE=1` makes every call raise instead of reaching the
network — useful when a run must be provably offline.

`--dry-run` validates and prints without writing.

## Model

`claude-opus-5-5`, adaptive thinking, effort from `CHIMERA_BRAIN_EFFORT`
(default `high`). Output is constrained by `chimera/brain/schema.py` via
`output_config.format`, so a malformed pack cannot be produced in the first
place. Server-side fallback is enabled: this is security-adjacent text, and a
classifier false positive should degrade to another model rather than kill a run
mid-campaign.
