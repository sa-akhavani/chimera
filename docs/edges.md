# Edges: what sits in front of the witnesses

An observation in Chimera is not a witness. It is an **(edge, witness) pair**.

A witness on its own answers one question: how does this parser read these
bytes. In a deployment nobody reaches the parser directly — there is a reverse
proxy, a load balancer, an ingress controller. Each of those reads the request
first and has its own idea of what a well-formed request is. It may rewrite a
header, re-frame a body, answer in the origin's place, or forward something
subtly different from what arrived.

So the same twenty parsers behind proxy A and behind proxy B are **two
experiments**, and the difference between those two experiments is itself a
result. A single fleet-wide verdict would average them into something true of
no deployment.

---

## Routing is by port, and that is not a convenience

Every pair gets its own `host:port`. An edge listens on one port per witness
and forwards to that witness, so addressing a pair means opening a different
socket — it never means changing the request.

That constraint is what makes the comparison valid. Routing by path prefix or
by `Host` header would require rewriting the very bytes under test, and then a
difference between two pairs could come from the edge, from the parser, or from
the rewrite, with no way to tell which. With port routing **every pair receives
byte-identical input**, so a difference has exactly two possible sources: the
edge, or the parser.

The cost is configuration — an edge serving twenty witnesses needs twenty
listeners — which is why `scripts/gen_edge_config.py` generates them from
`witnesses/witnesses.yaml` rather than anyone maintaining them by hand.

```
witness py-flask  :10001
  direct/py-flask     -> 127.0.0.1:10001     (no intermediary; the control)
  nginx/py-flask      -> 127.0.0.1:11001     -> forwards to :10001
  haproxy/py-flask    -> 127.0.0.1:12001     -> forwards to :10001
```

---

## Configuring edges

`witnesses/edges.yaml`:

```yaml
witness_port_base: 10001

edges:
  - name: direct
    kind: none
    software: none

  - name: nginx
    kind: proxy
    host: 127.0.0.1
    port_base: 11001
    software: nginx
    version: "1.27"
    enabled: false
```

`software` is to edges what `parser` is to witnesses: **the unit of independent
evidence**. Four edges running the same nginx build are one witness to an edge
effect, not four, and the oracle corrects for that exactly as it corrects for
witnesses sharing a parser. A version is required for the same reason — "nginx"
without a version is not a reproducible result.

The shipped proxies are **disabled by default**. A campaign pointed at an edge
that is not listening records twenty refused connections, which is noise, not a
finding.

```
make up-edges                 # generate configs, start nginx + haproxy
chimera edges list            # what is configured and enabled
chimera edges check           # one valid request through every pair
make down-edges
```

`chimera edges check` is the **control measurement**, and it should be run
before every campaign. An edge that cannot carry an unambiguously valid
multipart request is misconfigured, and every finding measured behind it would
be an artefact of that. The command exits non-zero when any pair fails.

The generated configurations stay deliberately close to each product's
defaults. The question is what a stock deployment does to a request, not what a
hardened one can be made to do, so nothing turns off normalisation, raises
limits or relaxes checks. Where a directive is required for the proxy to speak
HTTP/1.1 to the origin at all it is set, and the generator says so inline.

---

## What the oracle does with edges

`analyse_fleet` answers two questions `analyse` cannot.

### 1. Does the story change per edge?

One `Differential` per edge, over that edge's own witnesses. Twenty parsers
behind one proxy may split 12-against-8 while the same twenty behind another
are unanimous, because the second rejected the request at the door. Both are
recorded; `story_changed()` reports whether the shape differs at all.

### 2. Did the edge change what a parser saw?

When one witness answers differently depending only on what fronts it, the
parser is a constant and the bytes are not. That is `edge_effect`, and it comes
in three kinds that must not be collapsed into "differs":

| kind | meaning |
|---|---|
| `blocked` | the edge answered instead of the parser. Says nothing about the parser and everything about the edge's own acceptance rules. |
| `admitted` | the parser accepted here but refused on the reference edge. The edge made an input palatable, usually by re-framing it. |
| `altered` | both accepted and both parsed, but the parser reported **different content**. The serious one: the bytes that reached the parser were not the bytes that were sent. |

`edge_effect` outranks every parser class. If an edge rewrites requests, the
parser classes measured behind it describe input nobody sent, so the edge is
the thing to report first.

The **reference edge** is what others are compared against; it defaults to the
control edge when configured, otherwise the first alphabetically. Dropping the
control from a run does not disable effect detection, but it does make every
effect relative to another intermediary rather than to the wire.

---

## Reading the results

Every delivered input writes a row per pair, findings included or not — "edge B
was quiet where edge A split" is only readable if the quiet edge was recorded
too.

```
chimera by-edge runs/x.sqlite                 # classes per edge, effects per pair
chimera by-edge runs/x.sqlite --input i0000003   # one input's full pair matrix
```

Tables:

* `pair_classes` — one row per `(input, edge, witness)`: parser, verdict,
  cluster key, the class its edge produced, and the effect kind. **This is the
  table that answers "which class belongs to which (edge, witness) pair".**
* `edge_results` — one row per `(input, edge)`: that edge's class, signature
  and cluster count.
* `verdicts` — now keyed `(input_id, edge, witness)`.

A finding's signature in a multi-edge run is a `fleet-` signature over the full
`(edge, witness) -> key` map, so a result obtained behind one set of edges is
never confused with the same parser split obtained behind another. With a
single edge configured the campaign keeps its original per-edge signatures, so
runs recorded before the edge layer remain comparable.

---

## A worked finding

First multi-edge campaign, 120 iterations across `direct`, `nginx` and
`haproxy`, input `i0000003`:

```
Content-Type: multipart/form-data; boundary=chimeraBOUNDARY␠
--chimeraBOUNDARY
Content-Disposition: form-data; NAME="chimera_f1"
Content-Disposition: form-data; name="shadow"

chimera_v1
--chimeraBOUNDARY--
```

A **trailing space** after the boundary value, and a duplicated
`Content-Disposition` whose first copy spells the parameter `NAME`.

| pair | verdict | first field |
|---|---|---|
| `direct/php-native` | `accept_empty` | — |
| `nginx/php-native` | `accept_canary` | `chimera_f1=chimera_v1` |
| `haproxy/php-native` | `accept_canary` | `chimera_f1=chimera_v1` |

PHP's `rfc1867` parser finds **nothing** when the request arrives on the wire,
and recovers the field intact when the identical bytes pass through either
proxy. Both strip the trailing optional whitespace from the field value when
they re-emit the header, which RFC 9110 §5.5 permits — and that normalisation
decides whether the origin sees a field at all.

Two independent implementations do it, so this is a class of behaviour rather
than a quirk. It is also precisely the result the pair scoping exists to
express: *"PHP ignores this request"* and *"PHP reads this field"* are both
true, of different deployments, and only the pair says which.

A second effect in the same run, `admitted` rather than `altered`: `go-fiber`
(fasthttp) rejected an input directly and accepted it behind `haproxy` — but
not behind `nginx`. The two proxies differ from each other, which is the whole
reason `software` is recorded per edge.

---

## How much of the fleet has to fire before an input is closed

Chimera never mutates on top of an input that produced a finding. The argument
for that rule is about the input: a structure that discriminates parsers will
mostly re-discriminate them in its children, so descending it re-finds what is
already known, and the lineage ledger is there to stop it.

That argument does not transfer to an edge. "haproxy stripped a trailing space"
is a fact about haproxy. It says nothing about whether this input's structure
has been mined out as a parser discriminator, and closing the node on it throws
away a still-productive branch on the strength of evidence about something
else. Reporting and pruning are therefore separate decisions: an edge-only
finding is reported like any other, and `prune_scope` decides whether the
search may carry on from there.

| scope | closes the input when |
|---|---|
| `any` | any pair fired anywhere, including an edge effect |
| `reference` | the **reference edge** fired — an edge-only finding keeps it open |
| `all` | every edge fired |

**With one edge all three are the same rule**, because that edge is the
reference and an edge effect needs two edges to exist. A campaign with no edge
layer is unaffected by this setting, and runs recorded before it existed are
not reinterpreted.

A node left open is still a finding: it is clustered, counted and reported. All
it keeps is its eligibility to be a parent, and its subtree is left alone rather
than pruned. `chimera fuzz` reports how many were kept, and `ledger.stats()`
carries `kept_open`.

### What it buys

Four matched seeds, 400 iterations each, the 20-witness fleet behind `direct`,
`nginx` and `haproxy`:

| | `any` | `reference` |
|---|---|---|
| delivered | 194 | 178 |
| findings | 77 | 105 |
| **distinct signatures** | **71** | **85** |
| occurrences per signature | 1.08 | 1.24 |
| deepest generation to produce a finding | 1, 2, 2, 3 | 3, 4, 4, 4 |

Distinct signatures per delivered input rise about 31%, and the gain is almost
entirely in one class:

| class | `any` | `reference` |
|---|---|---|
| `content_disagreement` | 27 | 29 |
| `split_accept` | 27 | 26 |
| **`edge_effect`** | **15** | **29** |
| `liveness` | 2 | 1 |

Which is what the policy predicts: parser findings are unchanged, because those
nodes still close at the reference edge. The nodes kept open are the ones that
moved only an edge, and descending them finds *more distinct edge effects* —
nearly double. Under `any`, no finding in any of the four runs came from deeper
than generation 3; under `reference`, every run reached generation 3 or 4.

The cost is the predicted one and it is small: repeats per signature go from
1.08 to 1.24. Watch `occurrences per distinct finding` in the run summary — a
large number means the campaign is re-finding the same thing and the scope is
too permissive for the fleet it is pointed at.
