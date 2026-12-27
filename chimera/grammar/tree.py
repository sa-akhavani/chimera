"""Derivation: grammar pack + seed -> input tree -> raw request bytes.

Everything is driven by an explicit ``random.Random(seed)``, so a campaign is
replayable from (pack digest, seed) alone. That property is what makes a finding
reportable: a bug report carries a seed, not a 4 KB byte blob.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field

from .node import InputTreeNode
from .placeholders import (
    PlaceholderContext,
    substitute_early,
    substitute_late,
    unresolved,
)
from .spec import SYMBOL_RE, Alternative, GrammarPack

MAX_DEPTH = 40


def bake_early(root: InputTreeNode, ctx: PlaceholderContext) -> None:
    """Resolve early placeholders into a subtree's terminals, in place.

    Must be called on every freshly expanded subtree, not only at derivation:
    a tree mutation regrows a subtree from the grammar, and those new terminals
    hold template tokens exactly as the grammar wrote them. Leaving them makes
    the campaign ship the literal bytes ``_CANARY_NAME_`` to 20 servers.

    ``unresolved()`` does not catch that, by design -- it flags tokens it does
    *not* recognise, to find typos like ``_CONTENT_LEN_``. A correctly spelled
    ``_CANARY_NAME_`` is known, so it passes silently. The regression test for
    this asserts on the literal bytes instead.
    """
    for node in root.walk():
        if node.is_terminal and node.value:
            node.value = substitute_early(node.value, ctx)


class DerivationError(RuntimeError):
    pass


@dataclass
class InputTree:
    """A derivation of one request, plus everything needed to reproduce it."""

    pack: GrammarPack
    seed: int
    root: InputTreeNode
    ctx: PlaceholderContext
    frozen_body_length: int | None = None
    mutation_log: list[str] = field(default_factory=list)

    # ---- construction -----------------------------------------------------

    @classmethod
    def derive(
        cls,
        pack: GrammarPack,
        seed: int,
        ctx: PlaceholderContext | None = None,
    ) -> InputTree:
        ctx = ctx or PlaceholderContext(request_id=str(seed))
        rng = random.Random(seed)
        root = InputTreeNode(symbol=pack.start_symbol)
        _expand(root, pack, rng, depth=0)

        # Resolve the early placeholders into the tree's terminals NOW, before
        # any mutation can touch them.
        #
        # This ordering is load-bearing. A string mutation deletes a byte from a
        # terminal's rendered bytes; if the terminal still held the literal
        # token `_BOUNDARY_`, the mutation would produce `_OUNDARY_` -- a
        # corrupted template token, not a corrupted boundary. That is not a
        # mutation of anything an HTTP parser will ever see, and in a 150-input
        # smoke run it wasted roughly a quarter of the budget producing inputs
        # that could not be rendered at all.
        #
        # With the substitution done here, the same mutation turns
        # `chimeraBOUNDARY` into `chimeraBOUNDAR`, which is exactly the
        # delimiter-edge input the campaign is looking for.
        bake_early(root, ctx)

        tree = cls(pack=pack, seed=seed, root=root, ctx=ctx)
        tree.frozen_body_length = len(tree._body_before_mutation())
        return tree

    # ---- rendering --------------------------------------------------------

    def _body_before_mutation(self) -> bytes:
        from .placeholders import split_head_body

        return split_head_body(self.root.render())[2]

    def render(self) -> bytes:
        """Final wire bytes.

        Early placeholders were baked in at derivation; only the body-derived
        ones (Content-Length) are resolved here, against the post-mutation body.
        """
        return substitute_late(
            self.root.render(), self.ctx, frozen_length=self.frozen_body_length
        )

    def render_checked(self) -> bytes:
        """Render, refusing anything with a placeholder left in it.

        For linting and sampling an *unmutated* derivation, where a leftover
        token means a misspelled placeholder in the grammar. A campaign calls
        plain ``render()``: once bytes have been mutated, a token that merely
        looks like a placeholder is just bytes, and rejecting the input would
        throw away a legitimate mutation.
        """
        data = self.render()
        leftover = unresolved(data)
        if leftover:
            names = ", ".join(sorted({x.decode("latin-1") for x in leftover}))
            raise DerivationError(
                f"unresolved placeholder(s) in rendered request: {names}. "
                "Check the grammar for a misspelled placeholder."
            )
        return data

    # ---- identity ---------------------------------------------------------

    def shape(self) -> str:
        return self.root.shape()

    def shape_digest(self) -> str:
        return hashlib.sha256(self.shape().encode()).hexdigest()[:16]

    def byte_digest(self) -> str:
        return hashlib.sha256(self.render()).hexdigest()[:16]

    def clone(self) -> InputTree:
        return InputTree(
            pack=self.pack,
            seed=self.seed,
            root=self.root.clone(),
            ctx=self.ctx,
            frozen_body_length=self.frozen_body_length,
            mutation_log=list(self.mutation_log),
        )

    def mutable_nodes(self) -> list[InputTreeNode]:
        kinds = self.pack.policy.symbol_kinds
        return [n for n in self.root.walk() if n.symbol in kinds]


def _choose(rule_alts: list[Alternative], weights: list[float], rng: random.Random) -> int:
    total = sum(weights)
    if total <= 0:
        return rng.randrange(len(rule_alts))
    target = rng.random() * total
    acc = 0.0
    for i, w in enumerate(weights):
        acc += w
        if target <= acc:
            return i
    return len(rule_alts) - 1


def _expand(node: InputTreeNode, pack: GrammarPack, rng: random.Random, depth: int) -> None:
    """Recursively expand a nonterminal node in place."""
    if node.symbol is None:
        return
    if depth > MAX_DEPTH:
        # Cut the derivation rather than recurse forever on a left-recursive
        # rule. The brain can emit one by accident; a campaign should degrade,
        # not hang.
        node.symbol = None
        node.value = b""
        node.children = []
        return

    rule = pack.rules.get(node.symbol)
    if rule is None:
        raise DerivationError(f"no rule for symbol {node.symbol}")

    index = _choose(rule.alternatives, rule.weights(), rng)
    alt = rule.alternatives[index]
    node.rule_index = index
    node.origin = alt.origin or rule.rfc

    for piece in _split_template(alt.template):
        if SYMBOL_RE.fullmatch(piece):
            child = node.add_child(InputTreeNode(symbol=piece))
            _expand(child, pack, rng, depth + 1)
        else:
            node.add_child(InputTreeNode(value=_decode_literal(piece)))


def _split_template(template: str) -> list[str]:
    """Split 'A<b>C' into ['A', '<b>', 'C'], dropping empties."""
    out: list[str] = []
    pos = 0
    for match in SYMBOL_RE.finditer(template):
        if match.start() > pos:
            out.append(template[pos : match.start()])
        out.append(match.group())
        pos = match.end()
    if pos < len(template):
        out.append(template[pos:])
    return [p for p in out if p != ""]


def _decode_literal(text: str) -> bytes:
    """Literal text to bytes.

    Grammars are authored as Python/YAML strings, so ``\\r\\n`` has already
    become real control characters by the time it reaches here. latin-1 maps
    code points 0-255 one-to-one onto bytes, which is what lets a grammar carry
    an arbitrary byte such as \\x80 without a UTF-8 detour.
    """
    return text.encode("latin-1", errors="replace")
