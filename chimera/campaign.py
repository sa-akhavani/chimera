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

from .config import CampaignConfig, load_witnesses
from .edges import load_edges
from .grammar import GrammarPack, InputTree, Mutator, PlaceholderContext, load_packs
from .grammar.tree import DerivationError
from .lineage import LineageLedger, NodeStatus
from .oracle import (
    analyse_fleet,
    judge,
    planted_canary,
    retest,
    stability_note,
)
from .store import Store
from .transport import WitnessEndpoint, broadcast


def _fleet_view(fleet_diff):
    """The differential a single-edge campaign would have produced.

    One edge: return that edge's own ``Differential`` untouched, so a campaign
    with no edges configured behaves exactly as before -- same classes, same
    signatures, comparable with every run recorded so far.

    Several edges: there is no single parser differential to return, because
    each edge ran its own experiment. The fleet result stands in, carrying the
    fleet signature and the fleet class.
    """
    from .oracle.compare import Differential

    if len(fleet_diff.per_edge) == 1:
        return next(iter(fleet_diff.per_edge.values()))

    merged: dict[str, list[str]] = {}
    verdicts: dict[str, object] = {}
    for edge, diff in sorted(fleet_diff.per_edge.items()):
        for key, members in diff.clusters.items():
            merged[f"{edge}|{key}"] = [f"{edge}/{m}" for m in members]
        for witness, verdict in diff.verdicts.items():
            verdicts[f"{edge}/{witness}"] = verdict

    # Independence across a multi-edge fleet is a property of the
    # (edge software, parser) combination, not of either alone: werkzeug behind
    # nginx and werkzeug behind haproxy are two observations, while werkzeug
    # behind two identically built nginx instances is one.
    parsers = {
        pair.pair_id: f"{fleet_diff.edge_software.get(pair.edge, pair.edge)}+{pair.parser or pair.witness}"
        for pair in fleet_diff.pair_classes.values()
    }
    return Differential(
        finding_class=fleet_diff.finding_class(),
        signature=fleet_diff.signature,
        verdicts=verdicts,
        clusters=merged,
        notes=list(fleet_diff.notes),
        parsers=parsers,
    )


@dataclass
class CampaignResult:
    iterations: int = 0
    delivered: int = 0
    findings: int = 0
    new_signatures: int = 0
    pruned: int = 0
    failed: int = 0
    spurious: int = 0
    flaky: int = 0
    kept_open: int = 0
    """Findings whose input stayed eligible to be mutated, because the prune
    scope judged that the fleet had not finished with it. See
    ``FleetDifferential.closes_lineage``."""
    escalations: int = 0
    exhausted: bool = False
    by_class: dict[str, int] = field(default_factory=dict)

    @property
    def delivery_rate(self) -> float:
        return self.delivered / self.iterations if self.iterations else 0.0

    def summary(self) -> str:
        classes = ", ".join(f"{k}={v}" for k, v in sorted(self.by_class.items())) or "none"
        lines = [
            f"iterations={self.iterations} delivered={self.delivered} "
            f"({self.delivery_rate:.0%}) findings={self.findings} "
            f"distinct={self.new_signatures} pruned={self.pruned} "
            f"failed={self.failed} escalations={self.escalations}",
            f"  stability: {self.flaky} flaky, {self.spurious} never reproduced",
            f"  classes: {classes}",
        ]
        if self.kept_open:
            lines.append(
                f"  lineage: {self.kept_open} finding(s) left open for descent "
                f"(prune scope did not close them)"
            )
        if self.exhausted:
            lines.append(
                "  EXHAUSTED: widening stopped producing new structures. The "
                "grammar is the bottleneck -- grow it (chimera brain refine) "
                "or set dedup_shapes: false."
            )
        return "\n".join(lines)


class Campaign:
    def __init__(
        self,
        config: CampaignConfig,
        pack: GrammarPack | None = None,
        endpoints: list[WitnessEndpoint] | None = None,
        store: Store | None = None,
    ) -> None:
        self.config = config
        self.pack = pack or load_packs(list(config.packs))
        problems = self.pack.validate()
        if problems:
            raise ValueError(
                "grammar pack is not valid:\n  " + "\n  ".join(problems)
            )

        self.edge_fleet = load_edges(config.edges_file)
        self.endpoints = endpoints or load_witnesses(
            config.witnesses_file,
            config.only_witnesses,
            config.skip_witnesses,
            edges=self.edge_fleet,
            only_edges=config.only_edges or None,
        )
        self.store = store or Store.open(config.db_path())
        self.ledger = LineageLedger(dedup_shapes=config.dedup_shapes)
        self.rng = random.Random(config.seed_start)
        self.mutator = Mutator(self.pack, self.rng)
        self.result = CampaignResult()
        # witness -> parser, for the oracle's independence correction. Keyed on
        # the witness, not the pair: the parser is a property of the witness and
        # is the same behind every edge.
        self.parsers = {ep.name: ep.parser for ep in self.endpoints if ep.parser}
        self.edges = sorted({ep.edge for ep in self.endpoints})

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

    def _next_input(
        self, iteration: int, extra_mutations: int = 0
    ) -> tuple[InputTree, str | None, list[str], str, int | None]:
        """Either a fresh derivation or a mutation of an open ancestor.

        Returns the tree, its parent id, the mutation log, the id reserved for
        it, and the mutation count requested (None when the step derived its
        own). The id is reserved *before* mutating because the mutation key is
        ``(parent_id, child_id)`` -- without that, the log cannot be replayed.

        Falls back to a fresh derivation whenever the ledger has nothing open,
        which is what happens late in a well-pruned campaign and is the signal
        that the grammar has been mined out.
        """
        seed = self.config.seed_start + iteration
        want_mutation = self.rng.random() < self.config.mutate_probability
        child_id = self.ledger.next_id()

        count = None
        if extra_mutations:
            lo = max(1, self.pack.policy.min_mutations)
            hi = max(lo, self.pack.policy.max_mutations)
            count = hi + extra_mutations

        if want_mutation and self.config.prune_on_finding:
            parent_node = self.ledger.choose_parent(
                self.rng,
                max_generation=self.config.max_generation,
                depth_bias=self.config.depth_bias,
            )
            if parent_node is not None:
                parent_tree = self._rebuild(parent_node.input_id)
                if parent_tree is not None:
                    key = self.ledger.mutation_key(parent_node.input_id, child_id)
                    child, ops = self.mutator.mutate(parent_tree, count=count, key=key)
                    return (
                        child,
                        parent_node.input_id,
                        [str(o) for o in ops],
                        child_id,
                        count,
                    )

        if want_mutation:
            base = self._fresh(seed)
            key = self.ledger.mutation_key(None, child_id)
            child, ops = self.mutator.mutate(base, count=count, key=key)
            return child, None, [str(o) for o in ops], child_id, count

        return self._fresh(seed), None, [], child_id, None

    def _rebuild(self, input_id: str) -> InputTree | None:
        """Reconstruct an input exactly, by replaying its lineage from the root.

        Trees are not kept in memory -- a long campaign would hold hundreds of
        thousands of them -- so a parent chosen for descent has to be rebuilt.
        Replay is exact because each step's operators are a pure function of
        ``(tree, count, key)`` and the key is derived from ids the node already
        stores. Reconstructing from the record is also what proves the record
        is sound.
        """
        chain = self.ledger.chain_to_root(input_id)
        if not chain:
            return None

        root = chain[0]
        tree = self._fresh(root.seed)

        for node in chain:
            if not node.mutation_log and node.mutation_count is None:
                continue
            key = self.ledger.mutation_key(node.parent_id, node.input_id)
            # node.mutation_count, never len(mutation_log): see LineageNode.
            tree, _ops = self.mutator.mutate(
                tree, count=node.mutation_count, key=key
            )
        return tree

    # ---- main loop --------------------------------------------------------

    async def run(self, progress=None) -> CampaignResult:
        transport = self.config.transport()
        reportable = self.config.reportable_classes()

        consecutive_pruned = 0
        escalation = 0

        for iteration in range(self.config.iterations):
            self.result.iterations += 1

            # Widen before asking again, rather than re-requesting a structure
            # the ledger has already refused.
            if consecutive_pruned >= self.config.exhaustion_patience:
                consecutive_pruned = 0
                escalation += 1
                if escalation > self.config.escalation_steps:
                    self.result.exhausted = True
                    if progress:
                        progress(
                            self.result,
                            "exhausted: widening no longer yields new structures",
                        )
                    if self.config.stop_when_exhausted:
                        break
                    escalation = 0
                else:
                    self.result.escalations += 1
                    if progress:
                        progress(
                            self.result,
                            f"widening: +{escalation} mutations per step "
                            f"(shape space looks mined out)",
                        )

            extra = escalation if escalation <= self.config.escalation_steps else 0
            try:
                tree, parent_id, ops, child_id, mut_count = self._next_input(
                    iteration, extra_mutations=extra
                )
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
                input_id=child_id,
                mutation_count=mut_count,
            )

            if node.status is NodeStatus.PRUNED:
                self.result.pruned += 1
                consecutive_pruned += 1
                self.store.add_input(
                    node.input_id, parent_id, tree.seed, node.generation,
                    node.shape_digest, tree.byte_digest(), ops, node.status.value,
                    mutation_count=mut_count,
                )
                continue

            responses = await broadcast(self.endpoints, payload, transport)
            self.result.delivered += 1
            consecutive_pruned = 0

            # Resolve the canary's on-the-wire form once per input, not once
            # per witness: see `planted_canary`.
            planted = planted_canary(
                payload, self.config.canary_name, self.config.canary_value
            )
            verdicts = {
                name: judge(
                    resp, self.config.canary_name, self.config.canary_value, planted
                )
                for name, resp in responses.items()
            }
            fleet_diff = analyse_fleet(
                verdicts,
                reportable=reportable,
                parsers=self.parsers,
                fleet=self.edge_fleet,
                reference=self.config.reference_edge or None,
            )
            # With one edge configured the fleet result is that edge's result,
            # so single-edge campaigns keep their existing signatures and
            # classes exactly. Only a multi-edge run gets a fleet signature.
            diff = _fleet_view(fleet_diff)

            self.store.add_input(
                node.input_id, parent_id, tree.seed, node.generation,
                node.shape_digest, tree.byte_digest(), ops, node.status.value,
                mutation_count=mut_count,
            )
            self.store.add_verdicts(node.input_id, verdicts)
            # Written for every delivered input, findings included or not: "edge
            # B was quiet where edge A split" is only readable if the quiet edge
            # was recorded too.
            self.store.add_fleet_result(node.input_id, fleet_diff)

            stability_label = None
            if diff.is_finding:
                stability = None
                if self.config.retest_attempts:
                    # Re-send before recording. A finding that never comes back
                    # is load or timing; one that comes back sometimes is a
                    # nondeterministic parser, which is a different claim.
                    result = await retest(
                        self.endpoints,
                        payload,
                        diff.signature,
                        self.config.canary_name,
                        self.config.canary_value,
                        attempts=self.config.retest_attempts,
                        transport=transport,
                        reportable=reportable,
                        parsers=self.parsers,
                        planted=planted,
                        # The re-test must compute the signature the same way
                        # this iteration did, or a fleet finding can never
                        # reproduce itself.
                        analyser=lambda v: _fleet_view(
                            analyse_fleet(
                                v,
                                reportable=reportable,
                                parsers=self.parsers,
                                fleet=self.edge_fleet,
                                reference=self.config.reference_edge or None,
                            )
                        ),
                    )
                    stability = result.label()
                    stability_label = stability
                    diff.notes.append(stability_note(result, diff.signature))
                    if result.is_flaky:
                        self.result.flaky += 1
                    if result.is_spurious:
                        self.result.spurious += 1
                        if self.config.drop_spurious:
                            self.ledger.record_benign(node.input_id)
                            self.store.set_input_status(
                                node.input_id, node.status.value
                            )
                            if progress:
                                progress(
                                    self.result,
                                    f"dropped (never reproduced): {diff.signature}",
                                )
                            continue

                # Reporting and pruning are different decisions: this is a
                # finding either way, but only the prune scope decides whether
                # the input has anything left to give.
                closes = fleet_diff.closes_lineage(self.config.prune_scope)
                cluster, is_new = self.ledger.record_finding(
                    node.input_id,
                    diff.signature,
                    diff.finding_class.value,
                    keep_open=not closes,
                )
                if not closes:
                    self.result.kept_open += 1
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
                    occurrences=cluster.occurrence_count,
                    clusters=diff.clusters,
                    notes=diff.notes,
                    stability=stability,
                    parser_split=(
                        f"{len(diff.accepting_parsers())}v"
                        f"{len(diff.rejecting_parsers())}: "
                        f"[{', '.join(diff.accepting_parsers())}] vs "
                        f"[{', '.join(diff.rejecting_parsers())}]"
                    ),
                )
            else:
                self.ledger.record_benign(node.input_id)

            self.store.set_input_status(node.input_id, node.status.value)

            if progress:
                summary = diff.summary() if diff.is_finding else None
                if summary and stability_label:
                    summary = f"{summary} [{stability_label}]"
                progress(self.result, summary)

        return self.result

    def run_sync(self, progress=None) -> CampaignResult:
        return asyncio.run(self.run(progress))
