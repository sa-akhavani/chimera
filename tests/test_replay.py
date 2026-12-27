"""Mutation replay determinism.

Defect 1.1: `_rebuild` used to apply N *new* random mutations instead of the N
recorded ones, so a recorded `mutation_log` was decorative and "descend from a
benign ancestor" actually mutated a different input with the same seed and
mutation count. These tests pin the property that was missing.
"""

import random

import pytest

from chimera.grammar import InputTree, Mutator, PlaceholderContext, load_pack
from chimera.lineage import LineageLedger

PACK = "grammars/multipart-core.yaml"


@pytest.fixture(scope="module")
def pack():
    return load_pack(PACK)


def test_same_key_yields_identical_mutation(pack):
    tree = InputTree.derive(pack, 5, PlaceholderContext(request_id="5"))
    mutator = Mutator(pack)

    first, ops_a = mutator.mutate(tree, count=2, key="root|i0000001")
    second, ops_b = mutator.mutate(tree, count=2, key="root|i0000001")

    assert [str(o) for o in ops_a] == [str(o) for o in ops_b]
    assert first.render() == second.render()


def test_different_key_yields_different_mutation(pack):
    """A key that does nothing would make the whole scheme vacuous."""
    tree = InputTree.derive(pack, 5, PlaceholderContext(request_id="5"))
    mutator = Mutator(pack)

    outcomes = {
        mutator.mutate(tree, count=2, key=f"root|i{i:07d}")[0].render()
        for i in range(1, 25)
    }
    assert len(outcomes) > 1


def test_mutation_is_independent_of_call_order(pack):
    """The old bug: operators came from a campaign-wide RNG, so an input's
    bytes depended on how many mutations happened to precede it."""
    tree = InputTree.derive(pack, 5, PlaceholderContext(request_id="5"))
    mutator = Mutator(pack)

    direct, _ = mutator.mutate(tree, count=1, key="root|witness")

    # Churn the shared RNG and some unrelated keys first.
    mutator.rng = random.Random(999)
    for i in range(20):
        mutator.mutate(tree, count=3, key=f"root|noise{i}")
    mutator.mutate(tree, count=2)

    after, _ = mutator.mutate(tree, count=1, key="root|witness")
    assert direct.render() == after.render()


def test_ledger_mutation_key_is_recoverable_from_stored_ids():
    ledger = LineageLedger()
    assert ledger.mutation_key(None, "i0000001") == "root|i0000001"
    assert ledger.mutation_key("i0000001", "i0000002") == "i0000001|i0000002"


def test_chain_to_root_is_replay_order():
    ledger = LineageLedger(dedup_shapes=False)
    a = ledger.register(seed=1, shape_digest="s1")
    b = ledger.register(seed=1, shape_digest="s2", parent_id=a.input_id)
    c = ledger.register(seed=1, shape_digest="s3", parent_id=b.input_id)

    chain = ledger.chain_to_root(c.input_id)
    assert [n.input_id for n in chain] == [a.input_id, b.input_id, c.input_id]


def test_rebuild_reproduces_a_descended_input_exactly(pack, tmp_path):
    """The end-to-end property: every input the campaign generates must rebuild,
    byte for byte, from its lineage record alone -- at every generation."""
    from chimera.campaign import Campaign
    from chimera.config import CampaignConfig
    from chimera.store import Store
    from chimera.transport import WitnessEndpoint

    config = CampaignConfig(
        name="rebuild-test",
        packs=[PACK],
        iterations=0,
        seed_start=400,
        run_dir=str(tmp_path),
        dedup_shapes=False,
        mutate_probability=1.0,
    )
    campaign = Campaign(
        config,
        pack=pack,
        endpoints=[WitnessEndpoint(name="x", host="127.0.0.1", port=1)],
        store=Store.open(tmp_path / "t.sqlite"),
    )

    rendered: dict[str, bytes] = {}
    for i in range(40):
        tree, parent, ops, child_id, mut_count = campaign._next_input(i)
        node = campaign.ledger.register(
            seed=tree.seed,
            shape_digest=tree.shape_digest(),
            parent_id=parent,
            mutation_log=ops,
            input_id=child_id,
            mutation_count=mut_count,
        )
        campaign.ledger.record_benign(node.input_id)
        rendered[node.input_id] = tree.render()

    generations = {campaign.ledger.nodes[i].generation for i in rendered}
    assert max(generations) >= 2, "test did not actually build a deep lineage"

    for input_id, original in rendered.items():
        node = campaign.ledger.nodes[input_id]
        assert campaign._rebuild(input_id).render() == original, (
            f"{input_id} (generation {node.generation}, "
            f"{len(node.mutation_log)} ops) did not rebuild from its record"
        )


def test_rebuild_survives_a_forced_count(pack, tmp_path):
    """Escalation forces a mutation count; replay must honour the recorded
    request, not re-derive it from the key."""
    from chimera.campaign import Campaign
    from chimera.config import CampaignConfig
    from chimera.store import Store
    from chimera.transport import WitnessEndpoint

    config = CampaignConfig(
        name="forced", packs=[PACK], iterations=0, seed_start=7,
        run_dir=str(tmp_path), dedup_shapes=False, mutate_probability=1.0,
    )
    campaign = Campaign(
        config, pack=pack,
        endpoints=[WitnessEndpoint(name="x", host="127.0.0.1", port=1)],
        store=Store.open(tmp_path / "t.sqlite"),
    )

    tree, parent, ops, child_id, mut_count = campaign._next_input(0, extra_mutations=5)
    assert mut_count is not None and mut_count > 1
    campaign.ledger.register(
        seed=tree.seed, shape_digest=tree.shape_digest(), parent_id=parent,
        mutation_log=ops, input_id=child_id, mutation_count=mut_count,
    )
    assert campaign._rebuild(child_id).render() == tree.render()
