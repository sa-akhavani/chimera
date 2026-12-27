# Runbook: the first real brain synthesis call

**Status: not yet done.** Everything below is written and tested against
fixtures. None of it has been run against the API.

This file exists so the call can be made cold, weeks later, without
reconstructing the reasoning. Read it top to bottom before spending money.

---

## 1. Why this is the next thing

The brain's deterministic half works and is verified: 70 RFCs fetched and
cached, ABNF extracted, sections located (0 unlocated), corpus budgeting
enforced, 179 ambiguity candidates found across 16 RFCs, quote verification
implemented.

The half that talks to a model has never run.

That means these are all unexercised against real output:

| What | Where | What it asserts |
|---|---|---|
| `PACK_SCHEMA` | `chimera/brain/schema.py` | emitted rules fit the grammar loader |
| `AMBIGUITY_SCHEMA` | same | `affects_first_field`, `confidence`, >= 2 readings |
| `CONFLICT_SCHEMA` | same | `same_bytes_differ` gates a cross-spec conflict |
| `verify_quotes()` | `chimera/brain/ambiguity.py` | the model quoted real RFC text |
| prompt caching | `chimera/brain/provider.py` | corpus block is a stable cached prefix |
| refusal handling | same | `stop_reason` checked before `content` |

The ambiguity *scanner* only finds suspicious prose — permissive RFC 2119
keywords and vague phrasing. It has no idea whether a clause actually admits
two implementations. Only the model call answers that, and only the schema
gates keep the answer usable.

**Do this before proxy chains (TODO item A).** Proxy-chain work would sit on
top of generated packs. If the schema or the prompts are wrong, finding out
now costs under a dollar; finding out later costs a rewrite with dependents.

---

## 2. Prerequisites

- **Credentials.** Neither `ANTHROPIC_API_KEY` nor the `ant` CLI was present
  on this machine as of 2026-12-26. Either:
  - `ant auth login` — browser sign-in (Claude Console account, separate from
    claude.ai). Writes a profile under `~/.config/anthropic/` that the SDK
    picks up with no env var set. The CLI needs installing first.
  - `export ANTHROPIC_API_KEY=...` — works the same for the SDK.

  Verify with `ant auth status` and read the **Credentials** block, not the
  `Active profile:` line.

  > If Claude Code warns that its own `/login` is expiring, run `/login`
  > before doing any of this. Otherwise Claude Code may switch to the Console
  > sign-in on its own, which sends the conversation so far to that Console
  > organization and bills it there.

- **The venv.** `anthropic 2.25.0` is installed in `.venv`, not in the system
  Python. Use `.venv/bin/python -m chimera ...` or activate the venv first.
  `make install` rebuilds it.

- **The offline guard.** `CHIMERA_BRAIN_OFFLINE=1` makes every call raise
  `BrainOffline` instead of spending money. It is currently unset. Set it in
  any shell where an accidental call would be unwelcome.

- **The RFC cache.** `rfcs/cache/` holds all 70 documents. No network fetch is
  needed; `brain fetch` does not have to be re-run.

---

## 3. The calls, in order

Both commands write to `grammars/generated/`.

### Step 1 — ask which clauses actually admit two implementations

```
chimera brain ambiguities -t multipart -t xml --max-candidates 50
```

Batches 25 candidates per call, so this is 2 calls, plus the cross-spec
conflict pass (`--no-conflicts` to skip it). Writes
`grammars/generated/ambiguities.yaml`.

`-t multipart -t xml` is the recommended first scope: multipart is where the
fleet already disagrees, and XML carries the RFC 3023 vs 7303 charset conflict
that `conflict_pairs()` is built to find. Add `--status current` to cut the
corpus to current RFCs if the budget check complains.

### Step 2 — ask for a grammar pack built on those clauses

```
chimera brain synthesize \
    --ambiguities grammars/generated/ambiguities.yaml \
    --extend grammars/multipart-core.yaml \
    -f "boundary delimiter and Content-Disposition parameter parsing" \
    --dry-run
```

**Use `--dry-run` on the first call** so a malformed pack does not land in
`grammars/generated/`. Re-run without it once the output looks right.

`synthesize` filters the ambiguities file down to entries that are
`quote_verified`, `affects_first_field`, and `confidence` high or medium — so
if step 1 produced nothing meeting that bar, step 2 gets no ambiguity block
and you have learned something already.

### Cost

Roughly 75k input tokens of corpus per call (measured: `core` at
`--status current` is 74,753), cached with a 1h TTL after the first.
Model `claude-opus-5-5` at effort `high`, `max_tokens=32000`.
Four or five calls total. **Well under a dollar**, but confirm against the
usage line rather than trusting this sentence.

Overrides, if wanted: `CHIMERA_BRAIN_MODEL`, `CHIMERA_BRAIN_EFFORT`.

---

## 4. What to watch, in the order it would bite

**1. `cache hit 0%`.** Both commands print
`usage: {...} (cache hit NN%)`. The first call is necessarily 0% — it writes
the cache. If the *second and later* calls are also 0%, the corpus block is
not caching and you are paying full input every time. Cause is almost always
a per-request value appearing before the cached prefix; caching is a prefix
match. Look at `provider.py` and check `cache_write` is non-zero on call 1 and
`cache_read` non-zero on call 2.

**2. The unverified-quotes warning.** Printed to stderr:
`N clause quote(s) were not found in the corpus.` A few is normal —
whitespace-normalised containment at >= 30 chars is a strict test. A
*majority* means the model is paraphrasing RFC text rather than citing it,
which makes the sourcing story decorative. That is a prompt problem
(`chimera/brain/prompts/ambiguity.md`), not a verifier problem — do not
loosen `verify_quotes()` to make the warning go away.

**3. `pack failed validation; not written`.** `GrammarPack.validate` rejected
the pack — undefined or unreachable symbols. Expected occasionally. If it
happens *every* time, `PACK_SCHEMA` needs to be explicit about which symbols
`--extend` makes available, since the model cannot otherwise know what
`multipart-core.yaml` defines.

**4. A refusal.** `stop_reason == "refusal"` is checked before content is
read, and server-side fallback is on (`fallbacks="default"`), so a classifier
false positive on security-adjacent text should degrade to another model
rather than crash. If it crashes anyway, that path is wrong — it has never
been exercised either.

---

## 5. What success looks like

- `ambiguities.yaml` exists, with entries carrying real RFC section numbers
  and quotes that survived verification.
- At least one entry has `affects_first_field: true` and confidence
  high/medium — i.e. something the oracle can actually score.
- A generated pack loads clean:

  ```
  chimera grammar lint grammars/generated/<pack>.yaml
  chimera grammar sample grammars/generated/<pack>.yaml
  ```

  `lint` runs `GrammarPack.validate` (undefined and unreachable symbols);
  `sample` renders unmutated bytes, which is how you see whether the model
  understood the placeholder contract — a pack that emits a literal
  `chimera_f1` instead of `_CANARY_NAME_` is wrong even though it validates.

Then, and only then, run a campaign with the generated pack alongside the
hand-written ones and compare findings per iteration. That comparison —
hand-written grammar vs RFC-derived grammar — is a result worth reporting,
and it is the first time the brain earns its place in the paper.

---

## 6. After this

TODO item **A, proxy / origin chains** — the paper. The ambiguities file
produced here is reusable there: a clause that two body parsers read
differently is exactly the kind of clause a proxy and an origin read
differently.

See `TODO.md` for the full ranked list (A–H) and the recorded known
limitations.
