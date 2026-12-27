"""The prune scope: how much of the fleet has to fire before an input is closed.

Reporting and pruning are different decisions. An input that produced a result
has not necessarily run out of things to say, and the distinction only becomes
visible once there is more than one edge: a finding at nginx alone is evidence
about nginx, not evidence that this structure is exhausted as a parser
discriminator. These tests hold that separation, and hold that a run with one
edge behaves identically under every scope -- so nothing recorded before the
edge layer existed is reinterpreted by this setting.
"""

from __future__ import annotations

import random

import pytest

from chimera.config import CampaignConfig
from chimera.lineage import LineageLedger, NodeStatus
from chimera.oracle import analyse_fleet
from chimera.oracle.fleet import PRUNE_SCOPES, PruneScope
from chimera.oracle.verdict import Verdict, WitnessVerdict, canonicalise

PARSERS = {"a": "pa", "b": "pb", "c": "pc"}
CANARY = ("chimera_f1", "chimera_v1")


def _v(edge, witness, verdict, first=None):
    canon = None
    if first:
        canon = (
            canonicalise(first[0], "chimera_f1", first[0]),
            canonicalise(first[1], "chimera_v1", first[1]),
        )
    return WitnessVerdict(
        witness=witness, edge=edge, verdict=verdict,
        first_field=first, canon_field=canon,
    )


def _reportable():
    return CampaignConfig().reportable_classes()


def _split(edge):
    """That edge's three witnesses disagree: one accepts, two reject."""
    return {
        f"{edge}/a": _v(edge, "a", Verdict.ACCEPT_CANARY, CANARY),
        f"{edge}/b": _v(edge, "b", Verdict.REJECT_APP),
        f"{edge}/c": _v(edge, "c", Verdict.REJECT_APP),
    }


def _unanimous(edge, verdict=Verdict.REJECT_APP):
    return {f"{edge}/{w}": _v(edge, w, verdict) for w in PARSERS}


def _analyse(verdicts):
    return analyse_fleet(verdicts, reportable=_reportable(), parsers=PARSERS)


# ---- the one-edge invariant ----------------------------------------------


@pytest.mark.parametrize("scope", PRUNE_SCOPES)
@pytest.mark.parametrize("verdicts", [_split("direct"), _unanimous("direct")])
def test_one_edge_behaves_the_same_under_every_scope(scope, verdicts):
    """No campaign recorded before edges existed is reinterpreted by this.

    With one edge that edge is the reference, and an edge effect needs two
    edges to exist, so all three rules collapse to 'did it fire'.
    """
    result = _analyse(verdicts)
    assert result.closes_lineage(scope) is result.is_finding


# ---- the three scopes ----------------------------------------------------


def test_reference_keeps_an_edge_only_finding_open():
    """The point of the policy.

    The parsers agree everywhere; what differs is that nginx admitted an input
    the control edge's witnesses refused. That is a fact about nginx. It is not
    a reason to stop asking what else this input's structure can do.
    """
    verdicts = dict(_unanimous("direct"))
    for w in PARSERS:
        verdicts[f"nginx/{w}"] = _v("nginx", w, Verdict.ACCEPT_CANARY, CANARY)

    result = _analyse(verdicts)
    assert result.has_edge_effect
    assert result.is_finding, "still reported"
    assert result.finding_edges() == [], "no edge's own parsers disagreed"

    assert result.closes_lineage(PruneScope.ANY) is True
    assert result.closes_lineage(PruneScope.REFERENCE) is False
    assert result.closes_lineage(PruneScope.ALL) is False


def test_reference_closes_when_the_control_edge_itself_splits():
    verdicts = {**_split("direct"), **_unanimous("nginx")}
    result = _analyse(verdicts)
    assert result.closes_lineage(PruneScope.REFERENCE) is True
    assert result.closes_lineage(PruneScope.ANY) is True


def test_reference_ignores_a_split_that_only_happened_behind_an_edge():
    """nginx's parsers split; the control edge's did not."""
    verdicts = {**_unanimous("direct"), **_split("nginx")}
    result = _analyse(verdicts)
    assert result.finding_edges() == ["nginx"]
    assert result.closes_lineage(PruneScope.ANY) is True
    assert result.closes_lineage(PruneScope.REFERENCE) is False


def test_all_waits_for_every_edge():
    both = {**_split("direct"), **_split("nginx")}
    one = {**_split("direct"), **_unanimous("nginx")}
    assert _analyse(both).closes_lineage(PruneScope.ALL) is True
    assert _analyse(one).closes_lineage(PruneScope.ALL) is False


def test_all_does_not_close_on_an_empty_fleet():
    assert _analyse({}).closes_lineage(PruneScope.ALL) is False


def test_a_quiet_fleet_closes_nothing():
    verdicts = {**_unanimous("direct"), **_unanimous("nginx")}
    result = _analyse(verdicts)
    assert not result.is_finding
    for scope in PRUNE_SCOPES:
        assert result.closes_lineage(scope) is False


def test_unknown_scope_is_refused_rather_than_guessed():
    result = _analyse(_split("direct"))
    with pytest.raises(ValueError, match="unknown prune scope"):
        result.closes_lineage("most")


def test_config_refuses_an_unknown_scope_before_the_run_starts():
    """Caught at construction: discovering it on iteration 900 is too late."""
    with pytest.raises(ValueError, match="unknown prune_scope"):
        CampaignConfig(prune_scope="refrence")


def test_the_default_scope_is_reference():
    assert CampaignConfig().prune_scope == PruneScope.REFERENCE.value


# ---- what the ledger does with it ----------------------------------------


def _node(ledger, parent=None, shape="s"):
    return ledger.register(seed=1, shape_digest=shape, parent_id=parent)


def test_a_kept_open_finding_is_still_a_finding():
    ledger = LineageLedger()
    node = _node(ledger)
    cluster, is_new = ledger.record_finding(node.input_id, "sig-1", "split_accept",
                                            keep_open=True)
    assert is_new
    assert cluster.occurrences == [node.input_id]
    assert node.status is NodeStatus.FINDING
    assert node.signature == "sig-1"


def test_a_kept_open_finding_may_still_be_a_parent():
    ledger = LineageLedger()
    node = _node(ledger)
    ledger.record_finding(node.input_id, "sig-1", "edge_effect", keep_open=True)
    assert node.open_for_descent
    assert [n.input_id for n in ledger.descent_candidates()] == [node.input_id]
    assert ledger.choose_parent(random.Random(0)) is node


def test_a_closed_finding_may_not():
    ledger = LineageLedger()
    node = _node(ledger)
    ledger.record_finding(node.input_id, "sig-1", "split_accept")
    assert not node.open_for_descent
    assert ledger.descent_candidates() == []


def test_keeping_a_node_open_keeps_its_subtree():
    ledger = LineageLedger()
    parent = _node(ledger, shape="p")
    ledger.record_benign(parent.input_id)
    child = _node(ledger, parent=parent.input_id, shape="c")

    ledger.record_finding(parent.input_id, "sig-1", "edge_effect", keep_open=True)
    assert child.status is not NodeStatus.PRUNED


def test_closing_a_node_still_prunes_its_subtree():
    ledger = LineageLedger()
    parent = _node(ledger, shape="p")
    ledger.record_benign(parent.input_id)
    child = _node(ledger, parent=parent.input_id, shape="c")

    ledger.record_finding(parent.input_id, "sig-1", "split_accept")
    assert child.status is NodeStatus.PRUNED


def test_a_child_of_a_kept_open_finding_is_not_pre_pruned():
    ledger = LineageLedger()
    parent = _node(ledger, shape="p")
    ledger.record_finding(parent.input_id, "sig-1", "edge_effect", keep_open=True)
    child = _node(ledger, parent=parent.input_id, shape="c")
    assert child.status is NodeStatus.PENDING


def test_a_later_benign_verdict_clears_the_flag():
    """The spurious-drop path: a finding that never reproduced is not one."""
    ledger = LineageLedger()
    node = _node(ledger)
    ledger.record_finding(node.input_id, "sig-1", "edge_effect", keep_open=True)
    ledger.record_benign(node.input_id)
    assert node.keep_open is False
    assert node.status is NodeStatus.BENIGN
    assert node.open_for_descent


def test_stats_counts_what_was_left_open():
    ledger = LineageLedger()
    kept = _node(ledger, shape="k")
    closed = _node(ledger, shape="c")
    ledger.record_finding(kept.input_id, "sig-1", "edge_effect", keep_open=True)
    ledger.record_finding(closed.input_id, "sig-2", "split_accept")
    stats = ledger.stats()
    assert stats["kept_open"] == 1
    assert stats["finding"] == 2
