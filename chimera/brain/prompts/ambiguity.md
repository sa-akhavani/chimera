Below are clauses pulled mechanically from the RFC corpus because each contains
a permissive keyword (SHOULD, MAY, OPTIONAL) or a hedging phrase ("undefined",
"for historical reasons", "tolerant", and so on).

Your task is to identify which of them actually admit **more than one
implementation**, and to say what those implementations would do differently.

```
{candidates}
```

## What counts

An ambiguity is reportable here only if two conforming implementations could
handle the **same bytes** differently. That is a narrower test than "the text is
vague". In particular:

- A SHOULD that every implementation follows anyway is not ambiguous in
  practice. Say so by not listing it.
- A clause about registration procedure, security considerations, or
  documentation requirements cannot be observed by a fuzzer. Skip it.
- A clause whose divergence cannot reach the **first parsed field** is still
  real, but mark `affects_first_field: false` so the campaign can rank it below
  the ones that can.

## What to produce

For each genuine ambiguity: the clause quoted verbatim from the text above,
what specifically is underdetermined, at least two readings with their
consequences, and a concrete input fragment whose handling differs between
them.

Be honest about `confidence`. A long list of weak ambiguities costs a campaign
its budget and produces 20 identical rejections. Three `high`-confidence
entries are worth more than thirty `low` ones, and "none of these are genuinely
ambiguous" is a valid answer for a batch.

Quote clauses only from the text above. Do not cite a section that does not
appear there.
