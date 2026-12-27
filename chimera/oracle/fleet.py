"""Analysis across edges: one differential per edge, plus the edge's own effect.

`compare.analyse` answers one question -- do these parsers disagree -- and it
answers it for one edge at a time. With a fleet deployed behind several edges
there are two further questions, and they are the ones a deployment actually
cares about:

1. **Does the story change per edge?** Twenty parsers behind proxy A may split
   12-against-8; behind proxy B the same twenty may be unanimous, because B
   rejected the request at the door or re-framed the body before forwarding it.
   Those are different results and must be reported separately. A single
   fleet-wide verdict vector would average them into something true of no
   deployment.

2. **Does the edge change what a parser sees?** When one witness answers
   differently depending only on what fronts it, the bytes that reached the
   parser were not the bytes that were sent. That is the edge rewriting the
   request, and it is a finding about the edge rather than about the parser.

So the reportable unit is an ``(edge, witness)`` pair, and every pair carries
the class it participates in. ``pair_classes`` is that mapping.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import Enum

from ..edges import DIRECT, EdgeFleet
from .compare import DEFAULT_REPORTABLE, Differential, FindingClass, analyse
from .verdict import Verdict, WitnessVerdict


class PruneScope(str, Enum):
    """How much of the fleet has to fire before an input stops being mutated.

    See ``FleetDifferential.closes_lineage`` for what each one means and why
    the choice matters only once there is more than one edge.
    """

    ANY = "any"
    REFERENCE = "reference"
    ALL = "all"


PRUNE_SCOPES = tuple(s.value for s in PruneScope)


@dataclass
class PairClass:
    """What one ``(edge, witness)`` pair contributed, and to which finding."""

    edge: str
    witness: str
    parser: str
    verdict: str
    key: str
    """The clustering key: verdict plus canonicalised first field."""

    within_edge_class: str
    """The differential class its own edge produced. This is the sense in
    which 'a class belongs to a pair': the pair is one observation inside that
    edge's experiment."""

    side: str
    """accept | reject | other -- which side of its edge's split it fell on."""

    edge_effect: bool = False
    """True when this pair's key differs from the same witness's key on the
    reference edge, i.e. the edge changed this parser's answer."""

    effect_kind: str = ""
    """How it changed, which is not one finding but three:

    * ``blocked``  -- the edge answered instead of the parser. The parser never
      saw the request, so this says nothing about the parser and everything
      about the edge's own acceptance rules.
    * ``admitted`` -- the parser accepted here but not on the reference edge.
      The edge made an input palatable that the parser would otherwise have
      refused, usually by re-framing it.
    * ``altered``  -- both accepted and both parsed, but the parser reported
      different content. This is the serious one: the bytes that reached the
      parser were not the bytes that were sent.
    """

    @property
    def pair_id(self) -> str:
        return f"{self.edge}/{self.witness}"


@dataclass
class FleetDifferential:
    """Every edge's differential, plus what the edges did to each other."""

    per_edge: dict[str, Differential] = field(default_factory=dict)
    pair_classes: dict[str, PairClass] = field(default_factory=dict)
    edge_effects: dict[str, dict[str, str]] = field(default_factory=dict)
    """witness -> {edge: key}, for witnesses whose answer was not the same on
    every edge."""

    reference: str = DIRECT
    notes: list[str] = field(default_factory=list)
    edge_software: dict[str, str] = field(default_factory=dict)

    # ---- identity --------------------------------------------------------

    @property
    def signature(self) -> str:
        """One signature for the whole fleet observation.

        Keyed on the full ``(edge, witness) -> key`` map, so a result obtained
        behind one set of edges is never confused with the same parser split
        obtained behind another.
        """
        parts = [f"{p.pair_id}={p.key}" for p in sorted(self.pair_classes.values(), key=lambda x: x.pair_id)]
        digest = hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]
        return f"fleet-{digest}"

    # ---- questions -------------------------------------------------------

    def edges(self) -> list[str]:
        return sorted(self.per_edge)

    def finding_edges(self) -> list[str]:
        return sorted(e for e, d in self.per_edge.items() if d.is_finding)

    @property
    def has_edge_effect(self) -> bool:
        return bool(self.edge_effects)

    @property
    def is_finding(self) -> bool:
        return bool(self.finding_edges()) or self.has_edge_effect

    def closes_lineage(self, scope: str = PruneScope.REFERENCE) -> bool:
        """Should this result stop the input from being mutated further?

        Reporting and pruning are separate decisions, and conflating them costs
        search depth. The pruning rule exists because an input whose *structure*
        discriminates parsers will mostly re-discriminate them in its children,
        so descending it re-finds what is already known. That argument is about
        the input. It is not an argument about an edge.

        ``any``        -- close if any pair fired at all. Conservative, and what
                          a single-edge campaign has always done.
        ``reference``  -- close only if the reference edge fired. An edge effect
                          alone keeps the input open, because "haproxy stripped
                          a trailing space" is a fact about haproxy and says
                          nothing about whether this structure is mined out as a
                          parser discriminator.
        ``all``        -- close only once every edge has fired. The most
                          permissive; expect repeat signatures.

        With one edge configured all three are the same rule, because that edge
        is the reference and an edge effect needs two edges to exist. Runs with
        no edge layer are therefore unaffected by this setting.
        """
        if scope not in PRUNE_SCOPES:
            raise ValueError(
                f"unknown prune scope {scope!r}; expected one of {', '.join(PRUNE_SCOPES)}"
            )
        firing = set(self.finding_edges())
        if scope == PruneScope.ANY:
            return bool(firing) or self.has_edge_effect
        if scope == PruneScope.ALL:
            return bool(self.per_edge) and firing == set(self.per_edge)
        return self.reference in firing

    SEVERITY = (
        FindingClass.NONE,
        FindingClass.LONE_REJECT,
        FindingClass.LONE_ACCEPT,
        FindingClass.SPLIT_ACCEPT,
        FindingClass.LIVENESS,
        FindingClass.CONTENT_DISAGREEMENT,
        FindingClass.EDGE_EFFECT,
    )

    def finding_class(self) -> FindingClass:
        """One class for the whole fleet observation.

        ``EDGE_EFFECT`` wins whenever an edge changed a parser's answer: the
        parser classes measured behind that edge are describing input nobody
        sent, so the edge is the thing to report first. Otherwise the most
        severe class any single edge produced.
        """
        if self.has_edge_effect:
            return FindingClass.EDGE_EFFECT
        ranked = [
            d.finding_class for d in self.per_edge.values()
        ]
        if not ranked:
            return FindingClass.NONE
        return max(ranked, key=lambda c: self.SEVERITY.index(c))

    def classes_by_edge(self) -> dict[str, str]:
        return {e: d.finding_class.value for e, d in sorted(self.per_edge.items())}

    def story_changed(self) -> bool:
        """Do the edges disagree about what the fleet did?

        This is the 'CLOUD1 is a different story from CLOUD2' test: not whether
        a single witness moved, but whether the *shape* of the result differs.
        """
        shapes = {
            (d.finding_class.value, tuple(sorted(d.clusters)))
            for d in self.per_edge.values()
        }
        return len(shapes) > 1

    def independent_edges(self) -> int:
        """Distinct edge software among edges that produced a finding.

        Four edges that are all the same nginx build are one witness to an
        edge-induced effect, not four -- the same correction `parsers` applies
        among witnesses.
        """
        return len({self.edge_software.get(e, e) for e in self.finding_edges()})

    # ---- rendering -------------------------------------------------------

    def summary(self) -> str:
        bits = []
        for edge, diff in sorted(self.per_edge.items()):
            bits.append(f"{edge}={diff.finding_class.value}({len(diff.clusters)}c)")
        line = "  ".join(bits)
        tail = ""
        if self.has_edge_effect:
            counts = ", ".join(f"{n} {k}" for k, n in self.effect_counts().items())
            tail = f" | edge-effect: {counts}"
        return f"[{self.signature}] {line}{tail}"

    def effect_counts(self) -> dict[str, int]:
        """How many pairs showed each kind of edge effect."""
        out: dict[str, int] = {}
        for pair in self.pair_classes.values():
            if pair.effect_kind:
                out[pair.effect_kind] = out.get(pair.effect_kind, 0) + 1
        return dict(sorted(out.items()))

    def altered_pairs(self) -> list[str]:
        """Pairs where a parser read different content behind this edge.

        The most serious category and the one to triage first.
        """
        return sorted(
            p.pair_id for p in self.pair_classes.values() if p.effect_kind == "altered"
        )

    def pair_table(self) -> list[tuple[str, str, str, str, str, str]]:
        """Rows of (edge, witness, parser, verdict, within-edge class, effect)."""
        rows = []
        for pair in sorted(self.pair_classes.values(), key=lambda p: (p.edge, p.witness)):
            rows.append(
                (
                    pair.edge,
                    pair.witness,
                    pair.parser,
                    pair.verdict,
                    pair.within_edge_class,
                    pair.effect_kind,
                )
            )
        return rows


BLOCKING = (Verdict.REJECT_SERVER, Verdict.NO_RESPONSE, Verdict.HANG)


def _effect_kind(observed: Verdict, reference: WitnessVerdict | None) -> str:
    """Name the kind of edge effect; see ``PairClass.effect_kind``."""
    if observed in BLOCKING:
        return "blocked"
    if reference is None:
        return "altered"
    if observed.accepted and not reference.verdict.accepted:
        return "admitted"
    if observed.accepted and reference.verdict.accepted:
        return "altered"
    return "blocked" if not observed.accepted else "altered"


def _side(verdict: Verdict) -> str:
    if verdict.accepted:
        return "accept"
    if verdict in (Verdict.REJECT_APP, Verdict.REJECT_SERVER, Verdict.NO_RESPONSE):
        return "reject"
    return "other"


def analyse_fleet(
    verdicts: dict[str, WitnessVerdict],
    reportable: tuple[FindingClass, ...] = DEFAULT_REPORTABLE,
    parsers: dict[str, str] | None = None,
    fleet: EdgeFleet | None = None,
    reference: str | None = None,
) -> FleetDifferential:
    """Analyse one input's results across every ``(edge, witness)`` pair.

    ``verdicts`` is keyed by ``pair_id``. ``parsers`` maps witness -> parser,
    as before: parser independence is a property of the witness, not of the
    pair, so one map serves every edge.

    ``reference`` is the edge that other edges are compared against when
    deciding whether an edge changed a parser's answer. It defaults to the
    control edge when present, and otherwise to the alphabetically first edge,
    so a fleet with no control still reports relative effects rather than
    nothing.
    """
    parsers = parsers or {}

    by_edge: dict[str, dict[str, WitnessVerdict]] = {}
    for verdict in verdicts.values():
        by_edge.setdefault(verdict.edge, {})[verdict.witness] = verdict

    if not by_edge:
        return FleetDifferential(notes=["no verdicts"])

    if reference is None:
        reference = DIRECT if DIRECT in by_edge else sorted(by_edge)[0]

    per_edge = {
        edge: analyse(witness_verdicts, reportable=reportable, parsers=parsers)
        for edge, witness_verdicts in by_edge.items()
    }

    # Which witnesses answered differently depending on the edge.
    keys_by_witness: dict[str, dict[str, str]] = {}
    for edge, witness_verdicts in by_edge.items():
        for witness, verdict in witness_verdicts.items():
            keys_by_witness.setdefault(witness, {})[edge] = verdict.key()

    edge_effects = {
        witness: dict(sorted(per_edge_keys.items()))
        for witness, per_edge_keys in keys_by_witness.items()
        if len(set(per_edge_keys.values())) > 1
    }

    pair_classes: dict[str, PairClass] = {}
    for edge, witness_verdicts in by_edge.items():
        within = per_edge[edge].finding_class.value
        for witness, verdict in witness_verdicts.items():
            reference_key = keys_by_witness.get(witness, {}).get(reference)
            pair = PairClass(
                edge=edge,
                witness=witness,
                parser=parsers.get(witness, ""),
                verdict=verdict.verdict.value,
                key=verdict.key(),
                within_edge_class=within,
                side=_side(verdict.verdict),
                edge_effect=(
                    edge != reference
                    and reference_key is not None
                    and verdict.key() != reference_key
                ),
            )
            if pair.edge_effect:
                pair.effect_kind = _effect_kind(
                    verdict.verdict,
                    by_edge.get(reference, {}).get(witness),
                )
            pair_classes[pair.pair_id] = pair

    notes: list[str] = []
    software = {}
    if fleet is not None:
        for edge in by_edge:
            found = fleet.by_name(edge)
            software[edge] = found.label() if found else edge

    result = FleetDifferential(
        per_edge=per_edge,
        pair_classes=pair_classes,
        edge_effects=edge_effects,
        reference=reference,
        notes=notes,
        edge_software=software,
    )

    if edge_effects:
        kinds: dict[str, int] = {}
        for pair in pair_classes.values():
            if pair.effect_kind:
                kinds[pair.effect_kind] = kinds.get(pair.effect_kind, 0) + 1
        detail = ", ".join(f"{n} {k}" for k, n in sorted(kinds.items()))
        notes.append(
            f"edge effect ({detail}; reference: {reference}): "
            f"{len(edge_effects)} witness(es) answered differently depending on "
            f"the edge"
        )
        if kinds.get("altered"):
            notes.append(
                f"{kinds['altered']} pair(s) parsed the body and reported "
                f"different content than on {reference} -- the bytes that "
                f"reached the parser were not the bytes that were sent"
            )
    if result.story_changed():
        notes.append(
            "the edges do not agree on the fleet's result: "
            + ", ".join(f"{e}={c}" for e, c in result.classes_by_edge().items())
        )
    if result.finding_edges() and software:
        independent = result.independent_edges()
        if independent < len(result.finding_edges()):
            notes.append(
                f"edge independence: {len(result.finding_edges())} edges but only "
                f"{independent} distinct implementations -- read the software, "
                f"not the edge count"
            )
    return result
