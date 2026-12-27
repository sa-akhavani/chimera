"""The edge layer: an observation is an (edge, witness) pair.

These tests hold the two properties the layer exists for:

* every pair receives byte-identical input, because routing is by port;
* a result is attributed to a pair, so "behind this proxy the fleet did X" is
  recoverable and never averaged with "behind that one it did Y".
"""

from __future__ import annotations

import pathlib

import pytest
import yaml

from chimera.config import CampaignConfig, load_witnesses
from chimera.edges import DEFAULT_FLEET, DIRECT, Edge, EdgeFleet, load_edges
from chimera.oracle import analyse_fleet
from chimera.oracle.compare import FindingClass
from chimera.oracle.verdict import Verdict, WitnessVerdict, canonicalise

WITNESSES = "witnesses/witnesses.yaml"
EDGES = "witnesses/edges.yaml"


# ---- configuration -------------------------------------------------------


def test_no_manifest_means_the_control_edge_alone():
    fleet = load_edges(None)
    assert [e.name for e in fleet.edges] == [DIRECT]
    assert fleet.edges[0].is_direct


def test_missing_file_is_not_an_error(tmp_path):
    """Running with no edges is a legitimate campaign: it asks about parsers."""
    assert load_edges(tmp_path / "nope.yaml") is DEFAULT_FLEET


def test_shipped_manifest_parses_and_declares_software():
    fleet = load_edges(EDGES)
    assert DIRECT in [e.name for e in fleet.edges]
    for edge in fleet.edges:
        if edge.is_direct:
            continue
        assert edge.software, f"{edge.name} must name its software"
        assert edge.version, f"{edge.name} must pin a version -- 'nginx' is not a result"


def test_duplicate_edge_names_are_rejected(tmp_path):
    path = tmp_path / "edges.yaml"
    path.write_text(yaml.safe_dump({"edges": [{"name": "a"}, {"name": "a"}]}))
    with pytest.raises(ValueError, match="duplicate edge"):
        load_edges(path)


def test_port_mapping_is_offset_from_the_witness_port():
    edge = Edge(name="nginx", port_base=11001, software="nginx")
    fleet = EdgeFleet(edges=[edge], witness_port_base=10001)
    assert fleet.port_for(edge, 10001) == 11001
    assert fleet.port_for(edge, 10020) == 11020


def test_direct_edge_uses_the_witness_own_port():
    edge = Edge(name=DIRECT, kind="none")
    fleet = EdgeFleet(edges=[edge])
    assert fleet.port_for(edge, 10007) == 10007


# ---- the cross product ---------------------------------------------------


def test_fleet_is_the_cross_product_of_edges_and_witnesses():
    fleet = EdgeFleet(
        edges=[Edge(name=DIRECT, kind="none"), Edge(name="nginx", port_base=11001)]
    )
    endpoints = load_witnesses(WITNESSES, edges=fleet)
    witnesses = {e.name for e in endpoints}
    assert len(endpoints) == 2 * len(witnesses)
    assert {e.edge for e in endpoints} == {DIRECT, "nginx"}


def test_every_pair_has_a_distinct_address():
    """Byte-identical input is only possible if the pair is addressed by port.

    Two pairs sharing an address would mean routing had to come from the
    request itself, which is the thing under test.
    """
    fleet = load_edges(EDGES)
    enabled = EdgeFleet(
        edges=[Edge(name=DIRECT, kind="none"), Edge(name="nginx", port_base=11001),
               Edge(name="haproxy", port_base=12001)],
        witness_port_base=fleet.witness_port_base,
    )
    endpoints = load_witnesses(WITNESSES, edges=enabled)
    addresses = [(e.host, e.port) for e in endpoints]
    assert len(set(addresses)) == len(addresses)


def test_pair_id_identifies_the_observation():
    fleet = EdgeFleet(edges=[Edge(name="nginx", port_base=11001)])
    endpoint = load_witnesses(WITNESSES, only=["py-flask"], edges=fleet)[0]
    assert endpoint.pair_id == "nginx/py-flask"


def test_only_edges_filters():
    fleet = load_edges(EDGES)
    endpoints = load_witnesses(WITNESSES, edges=fleet, only_edges=[DIRECT])
    assert {e.edge for e in endpoints} == {DIRECT}


def test_selecting_no_edges_is_an_error():
    with pytest.raises(ValueError, match="no edges selected"):
        load_witnesses(WITNESSES, edges=load_edges(EDGES), only_edges=["nope"])


# ---- analysis ------------------------------------------------------------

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


def test_single_edge_analysis_matches_the_plain_differential():
    verdicts = {
        "direct/a": _v("direct", "a", Verdict.ACCEPT_CANARY, CANARY),
        "direct/b": _v("direct", "b", Verdict.REJECT_APP),
        "direct/c": _v("direct", "c", Verdict.REJECT_APP),
    }
    result = analyse_fleet(verdicts, reportable=_reportable(), parsers=PARSERS)
    assert list(result.per_edge) == ["direct"]
    assert not result.has_edge_effect
    assert result.per_edge["direct"].finding_class is FindingClass.SPLIT_ACCEPT


def test_each_edge_keeps_its_own_class():
    """CLOUD1 splitting and CLOUD2 agreeing are two results, not an average."""
    verdicts = {}
    for w, v in [("a", Verdict.ACCEPT_CANARY), ("b", Verdict.REJECT_APP),
                 ("c", Verdict.REJECT_APP)]:
        verdicts[f"direct/{w}"] = _v("direct", w, v, CANARY if v.accepted else None)
    for w in PARSERS:
        verdicts[f"quiet/{w}"] = _v("quiet", w, Verdict.REJECT_SERVER)

    result = analyse_fleet(verdicts, reportable=_reportable(), parsers=PARSERS)
    assert result.classes_by_edge() == {
        "direct": "split_accept",
        "quiet": "none",
    }
    assert result.story_changed()


def test_every_pair_carries_the_class_it_participated_in():
    verdicts = {
        "direct/a": _v("direct", "a", Verdict.ACCEPT_CANARY, CANARY),
        "direct/b": _v("direct", "b", Verdict.REJECT_APP),
        "direct/c": _v("direct", "c", Verdict.REJECT_APP),
        "nginx/a": _v("nginx", "a", Verdict.ACCEPT_CANARY, CANARY),
        "nginx/b": _v("nginx", "b", Verdict.REJECT_APP),
        "nginx/c": _v("nginx", "c", Verdict.REJECT_APP),
    }
    result = analyse_fleet(verdicts, reportable=_reportable(), parsers=PARSERS)
    assert set(result.pair_classes) == set(verdicts)
    for pair_id, pair in result.pair_classes.items():
        edge, witness = pair_id.split("/")
        assert pair.edge == edge and pair.witness == witness
        assert pair.parser == PARSERS[witness]
        assert pair.within_edge_class == result.per_edge[edge].finding_class.value


def test_blocked_admitted_and_altered_are_distinguished():
    """Three different claims that must not be collapsed into 'differs'."""
    verdicts = {
        "direct/a": _v("direct", "a", Verdict.ACCEPT_CANARY, CANARY),
        "direct/b": _v("direct", "b", Verdict.REJECT_APP),
        "direct/c": _v("direct", "c", Verdict.ACCEPT_CANARY, CANARY),
        # edge answered instead of the parser
        "proxy/a": _v("proxy", "a", Verdict.REJECT_SERVER),
        # parser accepted here but refused on the reference edge
        "proxy/b": _v("proxy", "b", Verdict.ACCEPT_CANARY, CANARY),
        # parsed on both, but read different content here
        "proxy/c": _v("proxy", "c", Verdict.ACCEPT_MANGLED,
                      ("chimera_f1", "chimera_v1--boundary")),
    }
    result = analyse_fleet(verdicts, reportable=_reportable(), parsers=PARSERS)
    kinds = {p.pair_id: p.effect_kind for p in result.pair_classes.values() if p.effect_kind}
    assert kinds == {"proxy/a": "blocked", "proxy/b": "admitted", "proxy/c": "altered"}
    assert result.altered_pairs() == ["proxy/c"]
    assert result.finding_class() is FindingClass.EDGE_EFFECT


def test_an_edge_that_changes_nothing_produces_no_effect():
    verdicts = {}
    for edge in ("direct", "nginx"):
        for w in PARSERS:
            verdicts[f"{edge}/{w}"] = _v(edge, w, Verdict.ACCEPT_CANARY, CANARY)
    result = analyse_fleet(verdicts, reportable=_reportable(), parsers=PARSERS)
    assert not result.has_edge_effect
    assert not result.story_changed()
    assert result.finding_class() is FindingClass.NONE


def test_identical_edge_software_is_not_independent_evidence():
    """Two identically built proxies are one witness to an edge effect."""
    fleet = EdgeFleet(edges=[
        Edge(name="direct", kind="none"),
        Edge(name="n1", port_base=11001, software="nginx", version="1.27"),
        Edge(name="n2", port_base=12001, software="nginx", version="1.27"),
    ])
    verdicts = {}
    for w in PARSERS:
        verdicts[f"direct/{w}"] = _v("direct", w, Verdict.ACCEPT_CANARY, CANARY)
    for edge in ("n1", "n2"):
        verdicts[f"{edge}/a"] = _v(edge, "a", Verdict.ACCEPT_CANARY, CANARY)
        verdicts[f"{edge}/b"] = _v(edge, "b", Verdict.REJECT_APP)
        verdicts[f"{edge}/c"] = _v(edge, "c", Verdict.REJECT_APP)
    result = analyse_fleet(
        verdicts, reportable=_reportable(), parsers=PARSERS, fleet=fleet
    )
    assert sorted(result.finding_edges()) == ["n1", "n2"]
    assert result.independent_edges() == 1


def test_signature_is_scoped_to_the_edge_set():
    """The same parser split behind different edges is not the same result."""
    base = {f"direct/{w}": _v("direct", w, Verdict.ACCEPT_CANARY, CANARY) for w in PARSERS}
    one = dict(base)
    one.update({f"nginx/{w}": _v("nginx", w, Verdict.ACCEPT_CANARY, CANARY) for w in PARSERS})
    a = analyse_fleet(base, reportable=_reportable(), parsers=PARSERS)
    b = analyse_fleet(one, reportable=_reportable(), parsers=PARSERS)
    assert a.signature != b.signature


# ---- generated configuration --------------------------------------------


def test_generated_edge_configs_cover_every_witness():
    """One listener per witness, or a pair is unreachable and scores as down."""
    generated = pathlib.Path("witnesses/_edges")
    if not generated.exists():
        pytest.skip("run `make edge-config` first")
    doc = yaml.safe_load(pathlib.Path(WITNESSES).read_text())
    witnesses = [w["name"] for w in doc["witnesses"]]
    fleet = load_edges(EDGES)
    for edge in fleet.edges:
        if edge.is_direct:
            continue
        directory = generated / edge.name
        if not directory.exists():
            continue
        text = "\n".join(f.read_text() for f in directory.iterdir())
        for witness in witnesses:
            port = fleet.port_for(edge, doc["witnesses"][witnesses.index(witness)]["port"])
            assert str(port) in text, f"{edge.name}: no listener for {witness} ({port})"
