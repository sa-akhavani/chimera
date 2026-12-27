"""Campaign configuration.

A campaign is fully described by this object plus the grammar packs it names.
Everything that affects results is here and gets written into the run database,
so a result can be reproduced from the database alone.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
from dataclasses import asdict, dataclass, field

import yaml

from .edges import EdgeFleet, load_edges
from .grammar.placeholders import LengthPolicy
from .oracle.compare import DEFAULT_REPORTABLE, FindingClass
from .oracle.fleet import PRUNE_SCOPES, PruneScope
from .transport.raw import TransportConfig, WitnessEndpoint

DEFAULT_WITNESSES_FILE = "witnesses/witnesses.yaml"
DEFAULT_EDGES_FILE = "witnesses/edges.yaml"


@dataclass
class CampaignConfig:
    name: str = "chimera-run"
    packs: list[str] = field(default_factory=lambda: ["grammars/multipart-core.yaml"])
    witnesses_file: str = DEFAULT_WITNESSES_FILE
    only_witnesses: list[str] = field(default_factory=list)
    skip_witnesses: list[str] = field(default_factory=list)

    edges_file: str = DEFAULT_EDGES_FILE
    """Edge manifest. A missing file means the control edge alone, which is a
    valid campaign: it asks only about parsers."""

    only_edges: list[str] = field(default_factory=list)
    reference_edge: str = ""
    """Edge that others are compared against when deciding whether an edge
    changed a parser's answer. Empty means the control edge if configured,
    otherwise the first alphabetically."""

    seed_start: int = 0
    iterations: int = 1000
    mutate_probability: float = 0.8
    """Share of iterations that descend from an existing input rather than
    deriving a fresh one. Fresh derivations keep structural diversity; descent
    reaches deeper, stranger inputs. 0.8 favours descent while guaranteeing a
    steady trickle of new structures."""

    max_generation: int = 12
    depth_bias: float = 0.5

    exhaustion_patience: int = 40
    """Consecutive pruned iterations before the scheduler widens its search.

    Without this the loop spins: the ledger keeps refusing structures it has
    already covered and the loop keeps asking for more of the same. A 400-input
    run against a 16-rule pack delivered 44 and produced nothing from the other
    356."""

    escalation_steps: int = 3
    """How many times to widen (adding mutations per step) before giving up."""

    stop_when_exhausted: bool = True
    """Stop the campaign once widening stops helping, rather than burn the
    remaining budget. The grammar is the bottleneck at that point, and that is
    exactly the signal the brain's refinement step consumes."""
    dedup_shapes: bool = True
    prune_on_finding: bool = True
    """Whether the scheduler descends the lineage at all. Off only for an
    ablation measuring what descent buys: the campaign then mutates a fresh
    derivation every time."""

    prune_scope: str = PruneScope.REFERENCE.value
    """How much of the fleet has to fire before an input stops being mutated.

    ``any`` closes on the first pair that fires anywhere; ``reference`` closes
    only when the reference edge fires, so an input that moved only an edge
    stays open; ``all`` waits for every edge. Identical for a run with one edge
    -- see ``FleetDifferential.closes_lineage``."""

    canary_name: str = "chimera_f1"
    canary_value: str = "chimera_v1"
    host_header: str = "localhost"
    uri: str = "/chimera"
    length_policy: str = LengthPolicy.HONEST.value

    reportable: list[str] = field(default_factory=lambda: [c.value for c in DEFAULT_REPORTABLE])
    store_raw_for_findings: bool = True

    retest_attempts: int = 3
    """How many times a finding is re-sent before it is recorded.

    0 disables. Cost is bounded: only inputs that already produced a finding are
    re-tested, which after dedup and pruning is a small fraction of a campaign.
    A single observation cannot distinguish a parser that hangs on malformed
    framing from a JVM pausing for GC while nineteen containers compete for
    cores."""

    drop_spurious: bool = False
    """Discard a finding that never reproduces, rather than recording it as
    spurious. Off by default: 'it did not reproduce' is itself worth keeping in
    the database, and silently dropping results makes a campaign's counts
    unauditable."""

    connect_timeout: float = 3.0
    read_timeout: float = 5.0
    settle_ms: int = 0

    run_dir: str = "runs"

    # ---- derived ----------------------------------------------------------

    def transport(self) -> TransportConfig:
        return TransportConfig(
            connect_timeout=self.connect_timeout,
            read_timeout=self.read_timeout,
            settle_ms=self.settle_ms,
        )

    def reportable_classes(self) -> tuple[FindingClass, ...]:
        return tuple(FindingClass(c) for c in self.reportable)

    def __post_init__(self) -> None:
        # Checked here rather than where it is used: a typo in the scope silently
        # changes how much of the search is thrown away, and a campaign that
        # discovers that on iteration 900 has already lost the run.
        if self.prune_scope not in PRUNE_SCOPES:
            raise ValueError(
                f"unknown prune_scope {self.prune_scope!r}; "
                f"expected one of {', '.join(PRUNE_SCOPES)}"
            )

    def length_policy_enum(self) -> LengthPolicy:
        return LengthPolicy(self.length_policy)

    def digest(self) -> str:
        blob = json.dumps(asdict(self), sort_keys=True).encode()
        return hashlib.sha256(blob).hexdigest()[:16]

    def db_path(self) -> pathlib.Path:
        return pathlib.Path(self.run_dir) / f"{self.name}.sqlite"

    # ---- io ----------------------------------------------------------------

    @classmethod
    def load(cls, path: str | pathlib.Path) -> CampaignConfig:
        doc = yaml.safe_load(pathlib.Path(path).read_text()) or {}
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(doc) - known
        if unknown:
            raise ValueError(
                f"unknown campaign config keys: {', '.join(sorted(unknown))}. "
                f"Known keys: {', '.join(sorted(known))}"
            )
        return cls(**doc)

    def dump(self, path: str | pathlib.Path) -> None:
        pathlib.Path(path).write_text(yaml.safe_dump(asdict(self), sort_keys=True))

    def as_dict(self) -> dict:
        return asdict(self)


def load_witnesses(
    path: str | pathlib.Path,
    only: list[str] | None = None,
    skip: list[str] | None = None,
    edges: str | pathlib.Path | EdgeFleet | None = None,
    only_edges: list[str] | None = None,
) -> list[WitnessEndpoint]:
    """Read the fleet as the cross product of witnesses and edges.

    With no edge manifest this returns one endpoint per witness on the control
    edge, which is what the fleet was before edges existed. With edges
    configured it returns one endpoint per ``(edge, witness)`` pair, because
    that pair -- not the witness -- is the observation point.

    Every pair is addressed by its own ``host:port``, so each receives
    byte-identical input; see ``chimera.edges``.
    """
    doc = yaml.safe_load(pathlib.Path(path).read_text()) or {}

    fleet = edges if isinstance(edges, EdgeFleet) else load_edges(edges)
    active = [e for e in fleet.enabled() if not only_edges or e.name in only_edges]
    if not active:
        raise ValueError(
            f"no edges selected (configured: {[e.name for e in fleet.edges]})"
        )

    endpoints: list[WitnessEndpoint] = []
    for entry in doc.get("witnesses") or []:
        name = entry["name"]
        if only and name not in only:
            continue
        if skip and name in skip:
            continue
        witness_port = int(entry["port"])
        for edge in active:
            endpoints.append(
                WitnessEndpoint(
                    name=name,
                    host=edge.host if not edge.is_direct else entry.get("host", "127.0.0.1"),
                    port=fleet.port_for(edge, witness_port),
                    edge=edge.name,
                    lang=entry.get("lang", ""),
                    framework=entry.get("framework", ""),
                    parser=entry.get("parser", ""),
                )
            )
    if not endpoints:
        raise ValueError(f"no witnesses selected from {path}")
    return endpoints


# ---------------------------------------------------------------------------
# Canary validity per body format.
#
# The canary is a field NAME in four different grammars, and they do not accept
# the same names. An XML element name may not contain '[', ']', '@' or a space
# (W3C XML 1.0 NameStartChar/NameChar); a multipart part name goes inside a
# quoted-string, so a bare '"' terminates it early.
#
# Getting this wrong is quiet rather than loud: the probe emits malformed
# bodies, most parsers reject them, and the coverage table shows "xml: 5/20" --
# which reads exactly like fourteen witnesses lacking an XML parser. So it is
# checked and explained instead of discovered.
# ---------------------------------------------------------------------------

_XML_NAME_START = re.compile(r"[A-Za-z_:]")
_XML_NAME_CHARS = re.compile(r"^[A-Za-z0-9_:.\-]*$")


def canary_format_problems(name: str, value: str) -> dict[str, str]:
    """Body formats in which this canary cannot be expressed, with the reason."""
    problems: dict[str, str] = {}

    if not name:
        problems["all"] = "the canary name is empty"
        return problems

    if not _XML_NAME_START.match(name[0]) or not _XML_NAME_CHARS.match(name[1:]):
        problems["xml"] = (
            f"{name!r} is not a legal XML element name (W3C XML 1.0 Name: must "
            "start with a letter, '_' or ':', then letters, digits, '_', ':', "
            "'.' or '-'). The probe would emit malformed XML and most parsers "
            "would reject it, which looks like missing XML support."
        )

    if '"' in name:
        problems["multipart"] = (
            f"{name!r} contains a double quote, which terminates the "
            'Content-Disposition name="..." parameter early.'
        )

    if "\r" in name or "\n" in name or "\r" in value or "\n" in value:
        problems.setdefault(
            "all",
            "the canary contains CR or LF, which would be framing rather than "
            "a field name. Put those in the grammar, where they are the point.",
        )

    return problems
