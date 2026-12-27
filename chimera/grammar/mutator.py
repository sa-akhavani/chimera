"""Mutation operators.

Two, selected per symbol by the pack's mutation policy:

* tree mutation   -- replace a subtree with a fresh derivation of some symbol
* string mutation -- insert / replace / delete a byte from ``char_pool``

Both are byte-exact, and every operator application is recorded in
``InputTree.mutation_log``. The log is what the lineage ledger prunes on: a
finding's log is the minimal recipe, and nothing is descended from it again.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from .node import InputTreeNode
from .placeholders import PlaceholderContext
from .spec import Alternative, GrammarPack, MutationKind
from .tree import InputTree, _expand, bake_early

DEFAULT_CHAR_POOL = [bytes([i]) for i in range(0x00, 0x80)]


@dataclass
class MutationOp:
    """A single applied operator, enough to replay or describe it."""

    kind: str
    symbol: str
    detail: str

    def __str__(self) -> str:
        return f"{self.kind}:{self.symbol}:{self.detail}"


def step_rng(key: str) -> random.Random:
    """The RNG for one mutation step, derived only from its key.

    Mutation must be a pure function of (tree, key) or a recorded
    ``mutation_log`` is decorative: replaying it would apply *different*
    operators and reconstruct a different input. Deriving the RNG from a key
    that is itself recorded -- ``(parent_id, child_id)`` -- is what makes a
    finding's recipe reproducible, and a bug report should carry a recipe, not
    a 4 KB blob.
    """
    return random.Random(key)


class Mutator:
    def __init__(self, pack: GrammarPack, rng: random.Random | None = None):
        self.pack = pack
        # Fallback RNG, for callers that do not care about reproducibility
        # (``chimera grammar sample``). The campaign always passes a key.
        self.rng = rng or random.Random()
        self.char_pool = pack.policy.char_pool or DEFAULT_CHAR_POOL

    def mutate(
        self,
        tree: InputTree,
        count: int | None = None,
        key: str | None = None,
    ) -> tuple[InputTree, list[MutationOp]]:
        """Return a mutated *copy* of ``tree`` plus the operators applied.

        ``key`` makes the step deterministic: the same (tree, count, key) always
        yields the same operators. Pass one from anything that will need to
        reconstruct the result later.

        The original is never touched -- the ledger keeps parents around as
        potential ancestors for later descent, so they must stay pristine.
        """
        rng = step_rng(key) if key is not None else self.rng

        policy = self.pack.policy
        if count is None:
            lo = max(1, policy.min_mutations)
            hi = max(lo, policy.max_mutations)
            count = rng.randint(lo, hi)

        child = tree.clone()
        ops: list[MutationOp] = []
        for _ in range(count):
            op = self._apply_one(child, rng)
            if op is not None:
                ops.append(op)
        child.mutation_log.extend(str(o) for o in ops)
        return child, ops

    # ---- operator dispatch ------------------------------------------------

    def _apply_one(self, tree: InputTree, rng: random.Random) -> MutationOp | None:
        candidates = tree.mutable_nodes()
        if not candidates:
            return None
        node = rng.choice(candidates)
        kind = self.pack.policy.kind_for(node.symbol or "")
        if kind is MutationKind.TREE:
            return self._tree_mutation(node, rng, tree.ctx)
        return self._string_mutation(node, rng)

    def _tree_mutation(
        self, node: InputTreeNode, rng: random.Random, ctx: PlaceholderContext
    ) -> MutationOp | None:
        """Regrow ``node`` as a derivation of a symbol drawn from the pool.

        If ``symbol_pool`` is empty, draw from the node's own children, which
        keeps the replacement structurally plausible. (This is also what the
        interoperable config format specifies for an empty pool.)
        """
        pool = self.pack.policy.symbol_pool
        if pool:
            weights = _pool_weights(pool)
            alt = _weighted_pick(pool, weights, rng)
            replacement_symbol = alt.template
        else:
            child_symbols = [c.symbol for c in node.children if c.symbol]
            if not child_symbols:
                return None
            replacement_symbol = rng.choice(child_symbols)

        if replacement_symbol not in self.pack.rules:
            return None

        node.children = []
        node.value = None
        original_symbol = node.symbol
        node.symbol = replacement_symbol
        _expand(node, self.pack, rng, depth=node.depth())
        # The regrown subtree came straight from the grammar, so its terminals
        # still hold template tokens. Bake them now, exactly as derivation does
        # -- otherwise `_CANARY_NAME_` goes out on the wire as literal bytes.
        bake_early(node, ctx)
        node.symbol = original_symbol
        return MutationOp("tree", original_symbol or "?", f"regrown-as={replacement_symbol}")

    def _string_mutation(self, node: InputTreeNode, rng: random.Random) -> MutationOp:
        """Edit the node's rendered bytes in place.

        The node keeps its symbol -- the mutation policy must still see it on
        later rounds -- but its children collapse into a single terminal holding
        the edited run. Keeping the old children would make the shape
        fingerprint describe a structure that was never sent.
        """
        data = bytearray(node.render())
        action = rng.choice(("insert", "replace", "delete"))
        char = rng.choice(self.char_pool)

        if action == "insert" or not data:
            pos = rng.randint(0, len(data))
            data[pos:pos] = char
            detail = f"insert@{pos}={char.hex()}"
        elif action == "replace":
            pos = rng.randrange(len(data))
            data[pos : pos + 1] = char
            detail = f"replace@{pos}={char.hex()}"
        else:
            pos = rng.randrange(len(data))
            removed = bytes(data[pos : pos + 1])
            del data[pos : pos + 1]
            detail = f"delete@{pos}was={removed.hex()}"

        symbol = node.symbol
        node.value = None
        node.children = []
        node.add_child(InputTreeNode(value=bytes(data), origin=f"mutated:{symbol}"))
        return MutationOp("string", symbol or "?", detail)


def _pool_weights(pool: list[Alternative]) -> list[float]:
    fixed = [a.probability for a in pool]
    claimed = sum(p for p in fixed if p is not None)
    free = [i for i, p in enumerate(fixed) if p is None]
    if not free:
        total = claimed or 1.0
        return [(p or 0.0) / total for p in fixed]
    share = max(0.0, 1.0 - claimed) / len(free)
    return [share if p is None else p for p in fixed]


def _weighted_pick(
    pool: list[Alternative], weights: list[float], rng: random.Random
) -> Alternative:
    total = sum(weights)
    if total <= 0:
        return rng.choice(pool)
    target = rng.random() * total
    acc = 0.0
    for alt, w in zip(pool, weights, strict=False):
        acc += w
        if target <= acc:
            return alt
    return pool[-1]
