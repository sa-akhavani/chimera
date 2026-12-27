"""Edges: what sits in front of a witness.

A witness on its own answers one question -- how does this parser read these
bytes. In a deployment nobody reaches the parser directly: there is a reverse
proxy, a load balancer, an ingress controller. Each of those reads the request
first, and each has its own idea of what a well-formed request is. It may
rewrite a header, re-frame a body, reject the request before the parser ever
sees it, or forward something subtly different from what arrived.

So the observation point is not a witness. It is an **(edge, witness) pair**,
and a result is only meaningful when scoped to one. The same twenty parsers
behind proxy A and behind proxy B are two different experiments, and the
difference between those two experiments is itself the finding.

Routing
-------
Every pair gets its own ``host:port``. The edge listens on one port per
witness and forwards to that witness, so addressing a pair means opening a
different socket -- it never means changing the request.

That constraint is not a convenience, it is what makes the comparison valid.
Routing by path prefix or by ``Host`` header would require rewriting the very
bytes under test, and then a difference between two pairs could come from the
edge, from the parser, or from the rewrite, with no way to tell which. With
port routing every pair receives byte-identical input, so a difference has
exactly two possible sources.

The cost is configuration: an edge serving twenty witnesses needs twenty
listeners. That is what ``scripts/gen_edge_config.py`` generates.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass, field

import yaml

DIRECT = "direct"
"""The control edge: no intermediary at all.

A campaign that configures no edges runs with this one alone, which is the
single-edge behaviour the rest of the system had before edges existed.
"""


@dataclass(frozen=True)
class Edge:
    """One deployment front-end.

    ``port_base`` plus a witness's ``offset`` gives the port this edge serves
    that witness on. The offset is the witness's own port minus the fleet's
    base, so the mapping is stable when witnesses are added.
    """

    name: str
    kind: str = "proxy"
    """proxy | lb | ingress | waf | none. Descriptive only -- the transport
    treats every edge the same way, because any of them may alter a request."""

    host: str = "127.0.0.1"
    port_base: int | None = None
    """First port of this edge's listener block. None means the edge is
    reached at each witness's own address, which is what DIRECT does."""

    software: str = ""
    """The implementation and version, e.g. 'nginx/1.27'. This is the unit of
    independent evidence among edges, exactly as `parser` is among witnesses:
    two edges running the same build are not two witnesses to anything."""

    version: str = ""
    notes: str = ""
    enabled: bool = True

    @property
    def is_direct(self) -> bool:
        return self.port_base is None

    def label(self) -> str:
        return self.software or self.name


@dataclass
class EdgeFleet:
    edges: list[Edge] = field(default_factory=list)
    witness_port_base: int = 10001

    def enabled(self) -> list[Edge]:
        return [e for e in self.edges if e.enabled]

    def by_name(self, name: str) -> Edge | None:
        for edge in self.edges:
            if edge.name == name:
                return edge
        return None

    def port_for(self, edge: Edge, witness_port: int) -> int:
        """Where ``edge`` serves the witness that listens on ``witness_port``."""
        if edge.port_base is None:
            return witness_port
        return edge.port_base + (witness_port - self.witness_port_base)

    def software_of(self, names: list[str]) -> list[str]:
        """Distinct edge software among the given edge names.

        Used by the oracle the same way witness parsers are: a split across
        four edges that are all nginx is one piece of evidence, not four.
        """
        out = {}
        for name in names:
            edge = self.by_name(name)
            out[edge.label() if edge else name] = None
        return sorted(out)


DEFAULT_FLEET = EdgeFleet(edges=[Edge(name=DIRECT, kind="none", notes="control")])


def load_edges(path: str | pathlib.Path | None) -> EdgeFleet:
    """Read an edge manifest. A missing file means the control edge alone.

    Running with no edges configured is a legitimate campaign -- it asks only
    about parsers -- so a missing manifest is not an error.
    """
    if path is None:
        return DEFAULT_FLEET
    p = pathlib.Path(path)
    if not p.exists():
        return DEFAULT_FLEET

    doc = yaml.safe_load(p.read_text()) or {}
    edges: list[Edge] = []
    for entry in doc.get("edges") or []:
        port_base = entry.get("port_base")
        edges.append(
            Edge(
                name=entry["name"],
                kind=entry.get("kind", "proxy"),
                host=entry.get("host", "127.0.0.1"),
                port_base=int(port_base) if port_base is not None else None,
                software=entry.get("software", ""),
                version=str(entry.get("version", "")),
                notes=entry.get("notes", ""),
                enabled=bool(entry.get("enabled", True)),
            )
        )
    if not edges:
        return DEFAULT_FLEET

    names = [e.name for e in edges]
    duplicates = {n for n in names if names.count(n) > 1}
    if duplicates:
        raise ValueError(f"duplicate edge names in {p}: {sorted(duplicates)}")

    return EdgeFleet(
        edges=edges,
        witness_port_base=int(doc.get("witness_port_base", 10001)),
    )
