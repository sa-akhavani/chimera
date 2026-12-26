"""Input-tree nodes.

Mirrors T-Reqs' `input_tree_node.py` but keeps bytes, not str, at the leaves.
HTTP is a byte protocol: the moment you round-trip a request through `str` you
lose the ability to emit a lone \\r, an invalid UTF-8 continuation byte, or a
NUL inside a header value -- which is exactly the input space we care about.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field


@dataclass
class InputTreeNode:
    """One node of a derivation tree.

    A node is either a nonterminal (``symbol`` like ``<method-name>``, with
    children) or a terminal (``symbol`` is None, ``value`` holds the bytes).
    """

    symbol: str | None = None
    value: bytes | None = None
    parent: InputTreeNode | None = field(default=None, repr=False, compare=False)
    children: list[InputTreeNode] = field(default_factory=list, repr=False)

    # Provenance: which grammar rule / alternative produced this node, so a
    # finding can be traced back to the RFC clause the brain derived it from.
    rule_index: int | None = None
    origin: str | None = None

    @property
    def is_terminal(self) -> bool:
        return self.symbol is None

    def add_child(self, node: InputTreeNode) -> InputTreeNode:
        node.parent = self
        self.children.append(node)
        return node

    def render(self) -> bytes:
        if self.is_terminal:
            return self.value or b""
        return b"".join(child.render() for child in self.children)

    def walk(self) -> Iterator[InputTreeNode]:
        yield self
        for child in self.children:
            yield from child.walk()

    def find(self, symbol: str) -> list[InputTreeNode]:
        return [n for n in self.walk() if n.symbol == symbol]

    def depth(self) -> int:
        d, node = 0, self
        while node.parent is not None:
            d += 1
            node = node.parent
        return d

    def clone(self, parent: InputTreeNode | None = None) -> InputTreeNode:
        copy = InputTreeNode(
            symbol=self.symbol,
            value=self.value,
            parent=parent,
            rule_index=self.rule_index,
            origin=self.origin,
        )
        copy.children = [c.clone(copy) for c in self.children]
        return copy

    def shape(self) -> str:
        """Structural fingerprint with terminal bytes abstracted away.

        Two inputs with the same shape exercise the same grammar structure and
        differ only in literal bytes. The lineage ledger uses this to avoid
        re-testing a structure it has already covered.
        """
        if self.is_terminal:
            return "."
        inner = "".join(c.shape() for c in self.children)
        return f"{self.symbol}({inner})"
