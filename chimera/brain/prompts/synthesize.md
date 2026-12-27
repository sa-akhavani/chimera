Produce a Chimera grammar pack for: **{focus}**

{existing_block}

{ambiguity_block}## Extracted ABNF

Pulled mechanically from the corpus. Build on these rules; cite them by name.

```
{abnf}
```

## What to emit

- A `<start>` rule, unless the request says this pack extends an existing one.
- Between {min_rules} and {max_rules} rules.
- A mutation policy: for each symbol worth mutating, `tree` (regrow the subtree)
  or `string` (edit the bytes). Mark the delimiter-bearing symbols `string` --
  single-byte edits to a boundary or a separator are the highest-yield mutation
  in this domain. Mark structural symbols `tree`.
- `hypotheses`: specific, falsifiable predictions about which implementations
  will disagree and why. These are what the oracle's feedback is scored
  against, so write them as claims a run can refute, not as topics.

Prefer a small pack of sharp rules over a large pack of plausible ones. Thirty
rules that each straddle a real ambiguity beat two hundred that enumerate valid
syntax.

Where recorded ambiguities are supplied above, cover those first and name them
in each rule's note. They were derived from clauses quoted out of the corpus and
checked against it, so they are the parts of the specification most likely to
have been implemented two different ways -- which is a better starting point
than re-deriving syntax the hand-written packs already cover.
