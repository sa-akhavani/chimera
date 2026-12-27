A Chimera campaign has run against your grammar. Here is what the oracle saw.

## Fleet behaviour

Per-witness verdict counts. `accept_canary` means the parser recovered the canary
field intact; `reject_app` means its parser raised; `reject_server` means the
request never reached the handler.

```
{profile}
```

## Coverage gaps

Witnesses that accepted almost nothing. A witness near 0% is usually a *grammar*
problem -- the requests never reach its parser in a form it will consider -- not
a result about that implementation.

```
{gaps}
```

## Findings so far

Each is a distinct behavioural signature, with the request that first produced it.

```
{findings}
```

## Your task

{task}

Work from what the data shows, not from what the earlier hypotheses predicted. If
a hypothesis was refuted, say so in the notes and move on; an honest negative
result is worth more to this project than a rule that chases a dead theory.

Emit rules that:
- Generalise a confirmed split -- if one byte position produced a disagreement,
  reach the neighbouring positions and the same idea in adjacent constructs.
- Close a coverage gap -- if a witness rejects everything, work out what its
  parser needs to even engage, and add the rules that get a request that far.
- Abandon exhausted ground -- do not re-emit rules whose whole neighbourhood is
  already covered by a finding. The campaign prunes descent below a finding, so
  grammar that only reproduces known splits consumes budget for nothing.
