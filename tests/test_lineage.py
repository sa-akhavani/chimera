"""Lineage pruning -- the plan's dedup rule.

These tests pin the behaviour the plan asked for: once a mutation yields a
finding, nothing descends from it again.
"""

import random

from chimera.lineage import LineageLedger, NodeStatus


def test_finding_closes_node_for_descent():
    ledger = LineageLedger()
    node = ledger.register(seed=1, shape_digest="s1")
    ledger.record_benign(node.input_id)
    assert node.open_for_descent

    ledger.record_finding(node.input_id, "sig-a", "split_accept")
    assert not node.open_for_descent
    assert node.input_id not in [n.input_id for n in ledger.descent_candidates()]


def test_descendants_of_a_finding_are_pruned():
    """A child already queued under a node that later yields a finding must not
    be sent: it inherits the structure that caused the finding."""
    ledger = LineageLedger()
    parent = ledger.register(seed=1, shape_digest="s1")
    ledger.record_benign(parent.input_id)
    child = ledger.register(seed=2, shape_digest="s2", parent_id=parent.input_id)
    grandchild = ledger.register(seed=3, shape_digest="s3", parent_id=child.input_id)
    ledger.record_benign(child.input_id)

    ledger.record_finding(parent.input_id, "sig-a", "split_accept")

    assert ledger.nodes[child.input_id].status is NodeStatus.PRUNED
    assert ledger.nodes[grandchild.input_id].status is NodeStatus.PRUNED


def test_registering_under_closed_parent_is_pruned():
    ledger = LineageLedger()
    parent = ledger.register(seed=1, shape_digest="s1")
    ledger.record_finding(parent.input_id, "sig-a", "split_accept")

    child = ledger.register(seed=2, shape_digest="s2", parent_id=parent.input_id)
    assert child.status is NodeStatus.PRUNED


def test_shape_dedup_blocks_repeat_structures():
    ledger = LineageLedger(dedup_shapes=True)
    first = ledger.register(seed=1, shape_digest="same")
    second = ledger.register(seed=2, shape_digest="same")
    assert first.status is NodeStatus.PENDING
    assert second.status is NodeStatus.PRUNED


def test_shape_dedup_can_be_disabled_for_ablation():
    ledger = LineageLedger(dedup_shapes=False)
    ledger.register(seed=1, shape_digest="same")
    second = ledger.register(seed=2, shape_digest="same")
    assert second.status is NodeStatus.PENDING


def test_signature_clustering_collapses_witnesses():
    """The same behaviour reached from two different inputs is one bug."""
    ledger = LineageLedger(dedup_shapes=False)
    a = ledger.register(seed=1, shape_digest="s1")
    b = ledger.register(seed=2, shape_digest="s2")

    cluster_a, a_is_new = ledger.record_finding(a.input_id, "sig-same", "split_accept")
    cluster_b, b_is_new = ledger.record_finding(b.input_id, "sig-same", "split_accept")

    assert a_is_new, "first witness should be reported as a new behaviour"
    assert not b_is_new, "second should attach to the same cluster, not count again"
    assert cluster_a is cluster_b
    assert cluster_b.occurrence_count == 2
    assert len(ledger.clusters) == 1
    assert cluster_b.first_input_id == a.input_id


def test_pruning_yield_reports_duplication():
    ledger = LineageLedger(dedup_shapes=False)
    for i in range(5):
        node = ledger.register(seed=i, shape_digest=f"s{i}")
        ledger.record_finding(node.input_id, "one-signature", "split_accept")
    # Five findings, one distinct signature -> pruning is not biting.
    assert ledger.pruning_yield() == 5.0
    assert len(ledger.clusters) == 1


def test_choose_parent_respects_generation_cap():
    ledger = LineageLedger(dedup_shapes=False)
    root = ledger.register(seed=0, shape_digest="s0")
    ledger.record_benign(root.input_id)
    current = root
    for i in range(1, 6):
        current = ledger.register(seed=i, shape_digest=f"s{i}", parent_id=current.input_id)
        ledger.record_benign(current.input_id)

    rng = random.Random(0)
    for _ in range(20):
        chosen = ledger.choose_parent(rng, max_generation=3)
        assert chosen is None or chosen.generation < 3


def test_choose_parent_returns_none_when_all_closed():
    """The signal that the grammar is mined out."""
    ledger = LineageLedger()
    node = ledger.register(seed=1, shape_digest="s1")
    ledger.record_finding(node.input_id, "sig", "split_accept")
    assert ledger.choose_parent(random.Random(0)) is None


def test_depth_bias_extremes():
    ledger = LineageLedger(dedup_shapes=False)
    root = ledger.register(seed=0, shape_digest="s0")
    ledger.record_benign(root.input_id)
    deep = ledger.register(seed=1, shape_digest="s1", parent_id=root.input_id)
    ledger.record_benign(deep.input_id)

    rng = random.Random(1)
    always_deep = {ledger.choose_parent(rng, depth_bias=1.0).input_id for _ in range(10)}
    assert always_deep == {deep.input_id}
