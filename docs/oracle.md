# The oracle, and the pruning rule

## Success criterion

From the project plan: *if the framework is able to parse the first field and
value from the fuzzer, that is a successful case for our oracle.*

Mechanically: every grammar plants a canary field, `chimera_f1=chimera_v1`, and
each witness reports what its parser produced. A witness's verdict is a judgement
about what happened to that canary.

## Per-witness verdicts

| Verdict | Meaning |
|---|---|
| `accept_canary` | First field is exactly the canary. **The success case.** |
| `accept_renamed` | Parsed a first field under a different name — the parser disagreed about where the name begins or ends. |
| `accept_mangled` | Canary name, different value — truncated, padded, decoded differently. |
| `accept_reordered` | Canary present but not first. |
| `accept_empty` | Parser ran clean, found nothing. |
| `reject_app` | The parser saw the body and raised. |
| `reject_server` | The HTTP layer answered; the handler never ran. |
| `no_response` | Connection accepted, nothing said. |
| `hang` | Never finished. Usually a parser waiting for bytes that will not come. |
| `down` | Nothing listening. Infrastructure, **not a result** — excluded from analysis. |

`reject_app` versus `reject_server` is the distinction that makes the fleet
worth building. The first says *this parser considered these bytes and refused
them*; the second says *the request never got that far*. Only the first is
evidence about the parser.

## Differential classes

One request produces 20 verdicts. The vector is classified:

| Class | Shape | Why it matters |
|---|---|---|
| `content_disagreement` | Two or more accept, and disagree about the first field | **Highest value.** Nothing errors anywhere; two components of one system hold different data. |
| `split_accept` | Some recover the canary, others reject outright | The classic parser differential: one tier of a stack would pass this through, the next would not. |
| `lone_accept` | Exactly one accepts | A permissive outlier. |
| `lone_reject` | Exactly one rejects | A strict outlier. Noisy on a 20-witness fleet, so **opt-in** — but it is also how you find the one parser that is right. |
| `liveness` | Something hung | Possible DoS surface. Always separated from a parse rejection. |
| `none` | Everything usable agreed | Not interesting. |

Precedence runs `liveness` → `content_disagreement` → `split_accept` →
`lone_accept` → `lone_reject`. Content disagreement deliberately outranks
split-accept: a request that makes two parsers disagree *and* a third reject is
first of all a content disagreement.

## Signatures

A finding's identity is its **behavioural signature**: a hash of the sorted
`(witness, verdict, canonicalised-first-field)` tuples. Two different mutations
that produce the same split collapse to one signature with two occurrences.

This is what turns "4,000 findings" into "6 bugs". The headline number in a
campaign summary is `distinct=`, not `findings=`.

### Why the field is canonicalised first

The canary shares a grammar node with the delimiters the mutator aims at, so a
campaign routinely sends `name="himera_f1"` where it planted `chimera_f1`. Every
witness then reports the dented name, and if those bytes go into the signature,
one root cause mints a fresh "distinct finding" for each way the canary happened
to get dented. Measured on the real fleet: six signatures, one identical 14/20
split.

So `planted_canary()` resolves the canary's on-the-wire form **once, from the
payload**, and each witness's answer is then matched against it exactly. Doing
the fuzzy match per witness instead would also merge a parser that truncates the
field name by one byte with one that does not — and that is a finding, not
noise.

Two things deliberately keep their own signature:

* **An intact canary.** `accept_canary` and `accept_renamed` are different
  verdicts, so a split witnessed with a pristine canary is stronger evidence and
  is recorded separately.
* **A parser that mangles differently from the others.** When the planted name
  is `chimera _f1`, `php-native` reports `chimera__f1` — PHP rewrites spaces in
  field names to underscores. Nineteen witnesses canonicalise to the token and
  PHP does not, which is exactly the disagreement worth keeping.

## The pruning rule

From the plan: *for each mutation, if we find something from a mutation, we stop
mutating on top of that, to avoid duplicate structures.*

### What it fixes

A grammar fuzzer that draws a seed, mutates, sends and repeats has no way to
stop. Suppose a mutation inserts a bare CR into a multipart boundary and that
produces a real split. Every further mutation layered on top of that input
still contains the bare CR, so it reproduces the same split. The campaign then spends the rest of its budget
re-finding one bug, and the report is thousands of witnesses to a handful of
root causes.

### How it works

`chimera/lineage/ledger.py` keeps the mutation tree. Each node carries its
parent, its mutation log, and a status:

```
PENDING → BENIGN   → may be chosen as a parent
        → FINDING  → CLOSED: never a parent again, kept as evidence
        → PRUNED   → never sent (ancestor closed, or shape already covered)
        → FAILED   → could not be rendered or delivered
```

When a node yields a finding, `record_finding` marks it `FINDING` and walks its
subtree marking descendants `PRUNED` — including children already queued, since
they inherit the structure that caused the finding. The scheduler draws parents
only from `BENIGN` nodes, so exploration flows toward structures whose behaviour
is still unknown.

Two guards layer on top:

- **Shape coverage.** A structural fingerprint (nonterminals, with terminal
  bytes abstracted away) that has already been tested is not re-derived, even
  by a different seed.
- **Signature dedup.** Described above.

### Reading the numbers

`occurrences per distinct finding` is printed at the end of a run. 1.0 means every
finding was a distinct behaviour. A large number means pruning is not biting and
the headline count should not be trusted — check it before believing a run.

`chimera fuzz --no-prune` disables both pruning and shape dedup. That is the
ablation arm: run a campaign both ways on the same seed and the difference in
`distinct`-per-`delivered` is the measurement of what the rule buys.

### A caveat worth knowing

On a small grammar the shape space is exhausted quickly, and `pruned` will
dominate. A 150-iteration smoke run against the 16-rule `multipart-core` pack
delivers only ~34 inputs; the rest are pruned as structurally-seen. That is
correct behaviour — it is the campaign reporting that the grammar is mined out,
which is precisely the signal the brain's refinement step consumes. For a long
campaign, grow the grammar or set `dedup_shapes: false`.

## Independence: parsers, not witnesses

Twenty witnesses are not twenty independent witnesses. `go-gin` and `go-nethttp`
are both `mime/multipart`; `node-express` and `node-fastify` are both busboy.
A split reported as `accept=15 reject=5` can be a 3-against-2 split once shared
parsers are collapsed.

Every witness declares its parser in `witnesses/witnesses.yaml`, and the field is
per-content-type: `py-flask` is `werkzeug.formparser` on multipart and
`flask-get_json/python-stdlib-json` on JSON, so the oracle can see that five
Python witnesses are five parsers on multipart and one on XML.

The oracle reports both counts (`accept=12 reject=8 | parsers 12v7`) and adds a
note when they diverge. It also flags the case where *every* parser appears on
both sides of a split: that is framework glue around a shared parser, not a
parser difference, and it is worth knowing before writing it up.

Supplying the parser map does not change the classification — a disagreement is
a disagreement — only how it should be read.

## Stability: re-testing before believing

A single observation is not a result. The first full-fleet run reported
`java-vertx` hanging past a 5-second read timeout; that could be a parser
waiting for bytes that will not come, or a JVM pausing for GC while nineteen
containers compete for cores. One observation cannot tell them apart.

So a finding is re-sent `retest_attempts` times (default 3) before it is
recorded, and its signature has to come back:

| Outcome | Meaning |
|---|---|
| `stable k/k` | Every re-send agreed. The only claim worth making without caveat. |
| `FLAKY k/n` | Reproduced sometimes. A **nondeterministic parser** — its own result, arguably a worse one. |
| `SPURIOUS 0/n` | Never reproduced. Almost always load or timing. |

Stability is *recorded*, not used to discard: silently dropping results makes a
campaign's counts unauditable. `drop_spurious: true` opts into discarding.

The cost is bounded by construction — only inputs that already produced a
finding are re-tested, which after dedup and pruning is a small fraction of a
campaign (15 of 300 inputs in the run this was built against).

This is also what separates a real liveness finding from noise: in that later
run the hangs were `rust-actix`, reproducing 3/3, while the earlier
`java-vertx` hang did not recur at all.

## Minimization

`chimera minimize <db>` delta-debugs a finding down to the bytes that matter,
holding its signature invariant. Two passes:

1. **Lines.** HTTP is line-structured, so a whole header or multipart part is
   usually removable as a unit. This converges in a fraction of the probes.
2. **Bytes.** Cleans up what survives.

The invariant is the **signature**, not merely "still a finding". Without that,
ddmin wanders: it deletes the body, discovers the fleet now splits on something
else, and reports that as the minimal case. `--class-only` relaxes it when a
signature is too brittle to hold, at the cost of that guarantee.

It is a separate command rather than part of `fuzz` because minimizing one
finding costs tens to hundreds of fleet probes — worth paying once for a bug
report, not worth paying inline for every finding.

Two findings that minimize to the same bytes are one bug. Compare before
writing either up.

### What it actually buys, measured

On a 285-byte generated multipart request, minimization reached 267 bytes in
198 fleet probes — a 6% byte reduction. That is not a disappointing result, it
is the correct one: almost everything left is required framing (request line,
Host, the Content-Type carrying the boundary, Content-Length) and the two
anomalies that *are* the finding stand out plainly in what remains:

```
Content-Type: multipart/form-data; boundary =chimeraBOUNDARY ; charset=utf-8
Content-Disposition: form-data; name ="chimera_f1"
```

A space before `=` in both parameters. The line pass removed the one header
that was genuinely surplus (`X-Chimera-Id`), and the byte pass then confirmed
that nothing else could go. "Confirmed necessary" is a useful answer.

Expect larger wins on larger inputs — a deeply mutated body with several decoy
parts has much more to shed than a near-minimal one does.

**One honest caveat.** `Connection: close` cannot be removed, but not because
any parser needs it: without it the servers keep the connection open, the
transport waits out its read timeout, and the verdict vector changes. That byte
is load-bearing for the *harness*, not for the behaviour. A reader of a
minimized request should know that one line is ours.

### Why minimization is slow, and the two budgets

A healthy fleet probe is ~14 ms. A probe against a *reduced* request is often
much worse, because reductions truncate bodies and a truncated body is exactly
what makes a parser sit waiting for the rest of it. At the campaign's 5-second
read timeout a few hundred probes take the better part of an hour.

So minimization uses its own, much tighter read timeout (`--probe-timeout`,
default 0.4 s — around 30× the healthy response time) and enforces **both** a
probe count and a wall clock. The count alone is not enough: it says nothing
about probes that spend a second each waiting. A hang still changes the verdict
vector and so correctly rejects the reduction; the timeout only decides what
that costs.

## Coverage warnings

`chimera report` flags any witness that accepted under 2% of inputs. A witness
near zero is almost always a **grammar** problem — the requests never reach its
parser in a form it will consider — not a result about that implementation.
Publishing "framework X rejected everything" when the grammar never produced
anything X would parse is the most common way to get this kind of work wrong.
