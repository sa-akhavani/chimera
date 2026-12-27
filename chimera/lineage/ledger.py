"""Mutation lineage, and the pruning rule.

From the plan: *for each mutation, if we find something from a mutation, we
stop mutating on top of that, to avoid duplicate structures.*

Why it matters. Plain T-Reqs draws a seed, mutates, sends, and repeats. If a
mutation finds a real split -- say a bare CR inside a multipart boundary -- then
every further mutation layered on top of that input inherits the bare CR and
reproduces the same split. The campaign then spends its remaining budget
re-finding one bug, and the report is thousands of occurrences of six root causes.

The rule here: a node that yields a finding is **closed**. It is kept as
evidence but never used as a parent again. Exploration continues from benign
siblings, so budget flows toward structures whose behaviour is still unknown.

Two further guards layer on top:

* **shape coverage** -- a derived structure already tested is not re-derived,
  even by a different seed, so the fleet is not asked the same question twice.
* **signature dedup** -- two findings with the same behavioural signature
  collapse into one cluster with several occurrences, however different the
  inputs that reached them look.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from enum import Enum


class NodeStatus(str, Enum):
    PENDING = "pending"
    """Generated, not yet judged."""

    BENIGN = "benign"
    """Judged, no finding. The only status eligible to be a parent."""

    FINDING = "finding"
    """Produced a finding. Closed for descent, unless the prune scope kept it
    open -- see ``LineageNode.keep_open``."""

    PRUNED = "pruned"
    """Closed because an ancestor produced a finding, or the shape was already
    covered. Never sent."""

    FAILED = "failed"
    """Could not be rendered or delivered."""


@dataclass
class LineageNode:
    input_id: str
    seed: int
    parent_id: str | None
    generation: int
    shape_digest: str
    mutation_log: list[str] = field(default_factory=list)
    mutation_count: int | None = None
    """Mutations *requested* for this step, or None if the step derived its own
    count from the key.

    Distinct from ``len(mutation_log)`` on purpose. An operator that finds no
    mutable node returns nothing, so the log can be shorter than the request --
    and replaying the shorter number consumes the step RNG differently and
    reconstructs a different input. Replay needs the request, not the result."""
    status: NodeStatus = NodeStatus.PENDING
    signature: str | None = None
    finding_class: str | None = None
    children: list[str] = field(default_factory=list)

    keep_open: bool = False
    """Set on a finding node the prune scope declined to close.

    The node is still a finding and is still clustered and reported; what it
    keeps is its eligibility to be a parent. The two are separate claims: "this
    input produced a result" and "this input has nothing left to give". Only
    the second is a reason to stop mutating it, and only the campaign's prune
    scope can judge it -- see ``FleetDifferential.closes_lineage``."""

    @property
    def open_for_descent(self) -> bool:
        if self.status is NodeStatus.BENIGN:
            return True
        return self.status is NodeStatus.FINDING and self.keep_open


@dataclass
class FindingCluster:
    """One behavioural signature and every input that reached it."""

    signature: str
    finding_class: str
    first_input_id: str
    occurrences: list[str] = field(default_factory=list)
    """Input ids that produced this signature.

    Not "witnesses": that word now means a member of the fleet, and one
    finding seen by 14 witnesses in a single input is a different claim from
    one finding reproduced by 14 separate inputs.
    """

    @property
    def occurrence_count(self) -> int:
        return len(self.occurrences)


class LineageLedger:
    """Tracks the mutation tree and decides what may be mutated next."""

    def __init__(self, dedup_shapes: bool = True) -> None:
        self.nodes: dict[str, LineageNode] = {}
        self.clusters: dict[str, FindingCluster] = {}
        self.seen_shapes: set[str] = set()
        self.dedup_shapes = dedup_shapes
        self._counter = 0

    # ---- registration -----------------------------------------------------

    def next_id(self, prefix: str = "i") -> str:
        self._counter += 1
        return f"{prefix}{self._counter:07d}"

    def register(
        self,
        seed: int,
        shape_digest: str,
        parent_id: str | None = None,
        mutation_log: list[str] | None = None,
        input_id: str | None = None,
        mutation_count: int | None = None,
    ) -> LineageNode:
        """Add a node. Pre-pruned if its ancestor is closed or its shape is old.

        ``input_id`` may be reserved in advance with ``next_id()``: the mutation
        key is ``(parent_id, input_id)``, so the caller has to know the id
        before it can mutate reproducibly.
        """
        node = LineageNode(
            input_id=input_id or self.next_id(),
            seed=seed,
            parent_id=parent_id,
            generation=(self.nodes[parent_id].generation + 1) if parent_id else 0,
            shape_digest=shape_digest,
            mutation_log=list(mutation_log or []),
            mutation_count=mutation_count,
        )

        if parent_id is not None:
            parent = self.nodes[parent_id]
            parent.children.append(node.input_id)
            if not parent.open_for_descent:
                # Belt and braces: the scheduler should never have chosen this
                # parent, but a resumed campaign can race against a late verdict.
                node.status = NodeStatus.PRUNED

        if (
            node.status is NodeStatus.PENDING
            and self.dedup_shapes
            and shape_digest in self.seen_shapes
        ):
            node.status = NodeStatus.PRUNED

        self.seen_shapes.add(shape_digest)
        self.nodes[node.input_id] = node
        return node

    # ---- verdict recording ------------------------------------------------

    def record_benign(self, input_id: str) -> None:
        node = self.nodes[input_id]
        node.status = NodeStatus.BENIGN
        node.keep_open = False

    def record_failed(self, input_id: str, reason: str = "") -> None:
        node = self.nodes[input_id]
        node.status = NodeStatus.FAILED
        if reason:
            node.finding_class = f"failed:{reason}"[:120]

    def record_finding(
        self,
        input_id: str,
        signature: str,
        finding_class: str,
        keep_open: bool = False,
    ) -> tuple[FindingCluster, bool]:
        """Record a finding on a node and attach it to its signature cluster.

        Returns ``(cluster, is_new)``. The flag is returned rather than left for
        the caller to infer from ``occurrence_count``: the cluster is live and
        keeps accumulating occurrences, so a count read later says nothing about
        whether *this* call discovered the behaviour.

        ``keep_open`` leaves the node eligible to be a parent and leaves its
        subtree alone. The finding is recorded either way; what changes is
        whether the search is allowed to carry on from here.
        """
        node = self.nodes[input_id]
        node.status = NodeStatus.FINDING
        node.signature = signature
        node.finding_class = finding_class
        node.keep_open = keep_open

        cluster = self.clusters.get(signature)
        is_new = cluster is None
        if cluster is None:
            cluster = FindingCluster(
                signature=signature,
                finding_class=finding_class,
                first_input_id=input_id,
            )
            self.clusters[signature] = cluster
        cluster.occurrences.append(input_id)

        # Close the subtree below it too: anything already queued under this
        # node inherits the structure that caused the finding. Not when the node
        # is kept open -- its descendants are the whole point of keeping it.
        if not keep_open:
            self._prune_descendants(input_id)
        return cluster, is_new

    @staticmethod
    def mutation_key(parent_id: str | None, input_id: str) -> str:
        """The key that makes one mutation step reproducible.

        Both halves are stored on the node, so the key is recoverable from the
        run database alone -- which is what lets ``_rebuild`` replay a lineage
        months later from nothing but the record.
        """
        return f"{parent_id or 'root'}|{input_id}"

    def chain_to_root(self, input_id: str) -> list[LineageNode]:
        """The ancestry of a node, root first. Replay order."""
        chain: list[LineageNode] = []
        current: str | None = input_id
        while current is not None:
            node = self.nodes.get(current)
            if node is None:
                break
            chain.append(node)
            current = node.parent_id
        return list(reversed(chain))

    def _prune_descendants(self, input_id: str) -> None:
        stack = list(self.nodes[input_id].children)
        while stack:
            child_id = stack.pop()
            child = self.nodes.get(child_id)
            if child is None or child.status is NodeStatus.FINDING:
                continue
            if child.status in (NodeStatus.PENDING, NodeStatus.BENIGN):
                child.status = NodeStatus.PRUNED
            stack.extend(child.children)

    # ---- scheduling -------------------------------------------------------

    def descent_candidates(self, max_generation: int | None = None) -> list[LineageNode]:
        return [
            n
            for n in self.nodes.values()
            if n.open_for_descent
            and (max_generation is None or n.generation < max_generation)
        ]

    def choose_parent(
        self,
        rng: random.Random,
        max_generation: int | None = None,
        depth_bias: float = 0.5,
    ) -> LineageNode | None:
        """Pick a node to mutate from.

        ``depth_bias`` in [0, 1] trades breadth for depth: 0 samples uniformly,
        1 always takes the deepest open node. Deep descent stacks mutations and
        reaches stranger inputs; shallow keeps structural diversity. The default
        sits in the middle because a campaign wants both.
        """
        candidates = self.descent_candidates(max_generation)
        if not candidates:
            return None
        if depth_bias <= 0 or rng.random() > depth_bias:
            return rng.choice(candidates)
        deepest = max(n.generation for n in candidates)
        return rng.choice([n for n in candidates if n.generation == deepest])

    # ---- reporting --------------------------------------------------------

    def stats(self) -> dict[str, int]:
        counts = dict.fromkeys((s.value for s in NodeStatus), 0)
        for node in self.nodes.values():
            counts[node.status.value] += 1
        counts["total"] = len(self.nodes)
        counts["clusters"] = len(self.clusters)
        counts["occurrences"] = sum(c.occurrence_count for c in self.clusters.values())
        counts["kept_open"] = sum(
            1
            for n in self.nodes.values()
            if n.status is NodeStatus.FINDING and n.keep_open
        )
        return counts

    def pruning_yield(self) -> float:
        """Findings per distinct signature.

        1.0 means every finding was a distinct bug. A large number means the
        campaign is re-finding the same thing and the pruning is not biting --
        worth checking before trusting a run's headline count.
        """
        if not self.clusters:
            return 0.0
        occurrences = sum(c.occurrence_count for c in self.clusters.values())
        return occurrences / len(self.clusters)
