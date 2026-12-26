"""The campaign loop.

Generate -> deliver -> judge -> prune, with every step recorded.

The loop is the one place where the plan's five parts meet, so the ordering is
deliberate: a verdict is recorded *before* the next parent is chosen, because
the pruning rule can only bite if the ledger knows a node is closed before the
scheduler looks at it.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field

from .config import CampaignConfig, load_targets
from .grammar import GrammarPack, InputTree, Mutator, PlaceholderContext, load_packs
from .grammar.tree import DerivationError
from .lineage import LineageLedger, NodeStatus
from .oracle import analyse, judge
from .store import Store
from .transport import TargetEndpoint, broadcast


@dataclass
class CampaignResult:
    iterations: int = 0
    delivered: int = 0
    findings: int = 0
    new_signatures: int = 0
    pruned: int = 0
    failed: int = 0
    by_class: dict[str, int] = field(default_factory=dict)

    def summary(self) -> str:
        classes = ", ".join(f"{k}={v}" for k, v in sorted(self.by_class.items())) or "none"
        return (
            f"iterations={self.iterations} delivered={self.delivered} "
            f"findings={self.findings} distinct={self.new_signatures} "
            f"pruned={self.pruned} failed={self.failed}\n  classes: {classes}"
        )


class Campaign:
    def __init__(
        self,
        config: CampaignConfig,
        pack: GrammarPack | None = None,
        endpoints: list[TargetEndpoint] | None = None,
        store: Store | None = None,
    ) -> None:
        self.config = config
        self.pack = pack or load_packs(list(config.packs))
        problems = self.pack.validate()
        if problems:
            raise ValueError(
                "grammar pack is not valid:\n  " + "\n  ".join(problems)
            )

        self.endpoints = endpoints or load_targets(
            config.targets_file, config.only_targets, config.skip_targets
        )
        self.store = store or Store.open(config.db_path())
        self.ledger = LineageLedger(dedup_shapes=config.dedup_shapes)
        self.rng = random.Random(config.seed_start)
        self.mutator = Mutator(self.pack, self.rng)
        self.result = CampaignResult()

        self._preflight()

        self.store.init_campaign(
            name=config.name,
            pack_name=self.pack.name,
            pack_digest=config.digest(),
            config=config.as_dict(),
        )

    def _preflight(self, samples: int = 32) -> None:
        """Derive a handful of unmutated inputs and insist they render cleanly.

        Catches a misspelled placeholder in the grammar before a campaign spends
        hours generating inputs that cannot be sent -- the one grammar bug that
        is invisible in the summary, because it looks exactly like a run that
        found nothing.
        """
        for i in range(samples):
            seed = self.config.seed_start + i
            tree = InputTree.derive(self.pack, seed, self._context(seed))
            tree.render_checked()

    # ---- input construction ----------------------------------------------

    def _context(self, seed: int) -> PlaceholderContext:
        return PlaceholderContext(
            host=self.config.host_header,
            uri=self.config.uri,
            request_id=str(seed),
            canary_name=self.config.canary_name,
            canary_value=self.config.canary_value,
            length_policy=self.config.length_policy_enum(),
        )

    def _fresh(self, seed: int) -> InputTree:
        return InputTree.derive(self.pack, seed, self._context(seed))

    def _next_input(self, iteration: int) -> tuple[InputTree, str | None, list[str]]:
        """Either a fresh derivation or a mutation of an open ancestor.

        Falls back to a fresh derivation whenever the ledger has nothing open --
        which is precisely what happens late in a well-pruned campaign, and is
        the signal that the current grammar has been mined out.
        """
        seed = self.config.seed_start + iteration
        want_mutation = self.rng.random() < self.config.mutate_probability

        if want_mutation and self.config.prune_on_finding:
            parent_node = self.ledger.choose_parent(
                self.rng,
                max_generation=self.config.max_generation,
                depth_bias=self.config.depth_bias,
            )
            if parent_node is not None:
                parent_tree = self._rebuild(parent_node.input_id)
                if parent_tree is not None:
                    child, ops = self.mutator.mutate(parent_tree)
                    return child, parent_node.input_id, [str(o) for o in ops]

        if want_mutation:
            base = self._fresh(seed)
            child, ops = self.mutator.mutate(base)
            return child, None, [str(o) for o in ops]

        return self._fresh(seed), None, []

    def _rebuild(self, input_id: str) -> InputTree | None:
        """Re-derive an input from its lineage record.

        Trees are not kept in memory: a long campaign would hold hundreds of
        thousands of them. (seed, mutation log) is enough to reconstruct one,
        and reconstructing from the record also proves the record is sound.
        """
        node = self.ledger.nodes.get(input_id)
        if node is None:
            return None
        tree = self._fresh(node.seed)
        if not node.mutation_log:
            return tree
        replay = random.Random(f"{node.seed}:{input_id}")
        replay_mutator = Mutator(self.pack, replay)
        for _ in node.mutation_log:
            tree, _ops = replay_mutator.mutate(tree, count=1)
        return tree

    # ---- main loop --------------------------------------------------------

    async def run(self, progress=None) -> CampaignResult:
        transport = self.config.transport()
        reportable = self.config.reportable_classes()

        for iteration in range(self.config.iterations):
            self.result.iterations += 1
            try:
                tree, parent_id, ops = self._next_input(iteration)
                # render(), not render_checked(): a mutation may legitimately
                # produce bytes that look like a placeholder. Genuine grammar
                # typos are caught by _preflight() before the campaign starts.
                payload = tree.render()
            except DerivationError as exc:
                self.result.failed += 1
                if progress:
                    progress(self.result, f"derivation failed: {exc}")
                continue

            node = self.ledger.register(
                seed=tree.seed,
                shape_digest=tree.shape_digest(),
                parent_id=parent_id,
                mutation_log=ops,
            )

            if node.status is NodeStatus.PRUNED:
                self.result.pruned += 1
                self.store.add_input(
                    node.input_id, parent_id, tree.seed, node.generation,
                    node.shape_digest, tree.byte_digest(), ops, node.status.value,
                )
                continue

            responses = await broadcast(self.endpoints, payload, transport)
            self.result.delivered += 1

            verdicts = {
                name: judge(resp, self.config.canary_name, self.config.canary_value)
                for name, resp in responses.items()
            }
            diff = analyse(verdicts, reportable=reportable)

            self.store.add_input(
                node.input_id, parent_id, tree.seed, node.generation,
                node.shape_digest, tree.byte_digest(), ops, node.status.value,
            )
            self.store.add_verdicts(node.input_id, verdicts)

            if diff.is_finding:
                cluster, is_new = self.ledger.record_finding(
                    node.input_id, diff.signature, diff.finding_class.value
                )
                self.result.findings += 1
                self.result.by_class[diff.finding_class.value] = (
                    self.result.by_class.get(diff.finding_class.value, 0) + 1
                )
                if is_new:
                    self.result.new_signatures += 1
                if self.config.store_raw_for_findings:
                    self.store.attach_raw(node.input_id, payload)
                self.store.upsert_finding(
                    signature=diff.signature,
                    finding_class=diff.finding_class.value,
                    first_input=cluster.first_input_id,
                    witnesses=cluster.witness_count,
                    clusters=diff.clusters,
                    notes=diff.notes,
                )
            else:
                self.ledger.record_benign(node.input_id)

            self.store.set_input_status(node.input_id, node.status.value)

            if progress:
                progress(self.result, diff.summary() if diff.is_finding else None)

        return self.result

    def run_sync(self, progress=None) -> CampaignResult:
        return asyncio.run(self.run(progress))
