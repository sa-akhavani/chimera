"""Mutation operators.

T-Reqs offers two, selected per symbol by ``symbol_mutation_types``:

* tree mutation   -- replace a subtree with a fresh derivation of some symbol
* string mutation -- insert / replace / delete a byte from ``char_pool``

Chimera keeps both, byte-exact, and records every operator application in
``InputTree.mutation_log``. The log is what the lineage ledger prunes on: a
finding's log is the minimal recipe, and nothing is descended from it again.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from .node import InputTreeNode
from .spec import Alternative, GrammarPack, MutationKind
from .tree import InputTree, _expand

DEFAULT_CHAR_POOL = [bytes([i]) for i in range(0x00, 0x80)]


@dataclass
class MutationOp:
    """A single applied operator, enough to replay or describe it."""

    kind: str
    symbol: str
    detail: str

    def __str__(self) -> str:
        return f"{self.kind}:{self.symbol}:{self.detail}"


class Mutator:
    def __init__(self, pack: GrammarPack, rng: random.Random):
        self.pack = pack
        self.rng = rng
        self.char_pool = pack.policy.char_pool or DEFAULT_CHAR_POOL

    def mutate(self, tree: InputTree, count: int | None = None) -> tuple[InputTree, list[MutationOp]]:
        """Return a mutated *copy* of ``tree`` plus the operators applied.

        The original is never touched -- the ledger keeps parents around as
        potential ancestors for later descent, so they must stay pristine.
        """
        policy = self.pack.policy
        if count is None:
            lo = max(1, policy.min_mutations)
            hi = max(lo, policy.max_mutations)
            count = self.rng.randint(lo, hi)

        child = tree.clone()
        ops: list[MutationOp] = []
        for _ in range(count):
            op = self._apply_one(child)
            if op is not None:
                ops.append(op)
        child.mutation_log.extend(str(o) for o in ops)
        return child, ops

    # ---- operator dispatch ------------------------------------------------

    def _apply_one(self, tree: InputTree) -> MutationOp | None:
        candidates = tree.mutable_nodes()
        if not candidates:
            return None
        node = self.rng.choice(candidates)
        kind = self.pack.policy.kind_for(node.symbol or "")
        if kind is MutationKind.TREE:
            return self._tree_mutation(node)
        return self._string_mutation(node)

    def _tree_mutation(self, node: InputTreeNode) -> MutationOp | None:
        """Regrow ``node`` as a derivation of a symbol drawn from the pool.

        T-Reqs semantics: if ``symbol_pool`` is empty, draw from the node's own
        children, which keeps the replacement structurally plausible.
        """
        pool = self.pack.policy.symbol_pool
        if pool:
            weights = _pool_weights(pool)
            alt = _weighted_pick(pool, weights, self.rng)
            replacement_symbol = alt.template
        else:
            child_symbols = [c.symbol for c in node.children if c.symbol]
            if not child_symbols:
                return None
            replacement_symbol = self.rng.choice(child_symbols)

        if replacement_symbol not in self.pack.rules:
            return None

        node.children = []
        node.value = None
        original_symbol = node.symbol
        node.symbol = replacement_symbol
        _expand(node, self.pack, self.rng, depth=node.depth())
        node.symbol = original_symbol
        return MutationOp("tree", original_symbol or "?", f"regrown-as={replacement_symbol}")

    def _string_mutation(self, node: InputTreeNode) -> MutationOp:
        """Edit the node's rendered bytes in place.

        The node keeps its symbol -- the mutation policy must still see it on
        later rounds -- but its children collapse into a single terminal holding
        the edited run. Keeping the old children would make the shape
        fingerprint describe a structure that was never sent.
        """
        data = bytearray(node.render())
        action = self.rng.choice(("insert", "replace", "delete"))
        char = self.rng.choice(self.char_pool)

        if action == "insert" or not data:
            pos = self.rng.randint(0, len(data))
            data[pos:pos] = char
            detail = f"insert@{pos}={char.hex()}"
        elif action == "replace":
            pos = self.rng.randrange(len(data))
            data[pos : pos + 1] = char
            detail = f"replace@{pos}={char.hex()}"
        else:
            pos = self.rng.randrange(len(data))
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
