#!/usr/bin/env python3
"""Walk the RFC obsoletion graph from the official index.

Chimera's corpus has to include superseded specifications, not just current
ones: a parser is written against whatever was current when it was written, so
the obsoleted text is often the better predictor of its behaviour than the text
that replaced it. That makes "did we miss anything?" a graph question, and
guessing at obsoletes/obsoleted-by chains from memory is how a corpus ends up
quietly incomplete.

Usage:
    python scripts/rfc_graph.py --index <rfc-index.xml> --seeds 9110 7578 8259 ...
    python scripts/rfc_graph.py --index <rfc-index.xml> --check rfcs/index.yaml

With --seeds it expands each seed over obsoletes/obsoleted-by/updates and
prints the closure, so nothing in a lineage is left out by accident.
With --check it reports which of an existing index's entries have relatives
that the index does not list.
"""

from __future__ import annotations

import argparse
import pathlib
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

NS = {"r": "https://www.rfc-editor.org/rfc-index"}


@dataclass
class Rfc:
    number: str
    title: str = ""
    status: str = ""
    date: str = ""
    obsoletes: list[str] = field(default_factory=list)
    obsoleted_by: list[str] = field(default_factory=list)
    updates: list[str] = field(default_factory=list)
    updated_by: list[str] = field(default_factory=list)

    @property
    def is_current(self) -> bool:
        return not self.obsoleted_by

    def label(self) -> str:
        state = "CURRENT" if self.is_current else f"obs-by {','.join(self.obsoleted_by)}"
        return f"RFC{self.number:<5} [{state:<22}] {self.status:<18} {self.title}"


def _num(doc_id: str) -> str:
    return doc_id.removeprefix("RFC").lstrip("0") or "0"


def load_index(path: pathlib.Path) -> dict[str, Rfc]:
    root = ET.parse(path).getroot()
    out: dict[str, Rfc] = {}
    for entry in root.findall("r:rfc-entry", NS):
        doc = entry.findtext("r:doc-id", default="", namespaces=NS)
        if not doc:
            continue
        number = _num(doc)
        date_el = entry.find("r:date", NS)
        date = ""
        if date_el is not None:
            date = " ".join(
                x for x in (
                    date_el.findtext("r:month", default="", namespaces=NS),
                    date_el.findtext("r:year", default="", namespaces=NS),
                ) if x
            )
        out[number] = Rfc(
            number=number,
            title=entry.findtext("r:title", default="", namespaces=NS),
            status=entry.findtext("r:current-status", default="", namespaces=NS),
            date=date,
            obsoletes=[_num(d.text or "") for d in entry.findall("r:obsoletes/r:doc-id", NS)],
            obsoleted_by=[_num(d.text or "") for d in entry.findall("r:obsoleted-by/r:doc-id", NS)],
            updates=[_num(d.text or "") for d in entry.findall("r:updates/r:doc-id", NS)],
            updated_by=[_num(d.text or "") for d in entry.findall("r:updated-by/r:doc-id", NS)],
        )
    return out


def closure(
    index: dict[str, Rfc],
    seeds: list[str],
    follow_updates: bool = False,
    depth: int = 3,
) -> dict[str, Rfc]:
    """RFCs reachable from the seeds over the obsoletion graph.

    Bounded on purpose, in two ways.

    ``follow_updates`` is off by default. "Updates" is a far looser relation
    than "obsoletes": following it transitively from RFC 2616 walks out through
    HTTP into URI syntax, MIME, and eventually 1970s TCP documents. Useful for
    one hop, ruinous as a closure.

    ``depth`` bounds even the obsoletion walk, because a long lineage
    (Assigned Numbers was superseded a dozen times) is not evidence about a
    body parser written in 2015.
    """
    seen: dict[str, Rfc] = {}
    frontier = [(n, 0) for n in seeds]
    while frontier:
        number, d = frontier.pop()
        if number in seen or d > depth:
            continue
        rfc = index.get(number)
        if rfc is None:
            print(f"  !! RFC{number} is not in the index", file=sys.stderr)
            continue
        seen[number] = rfc
        related = rfc.obsoletes + rfc.obsoleted_by
        if follow_updates and d == 0:
            # One hop only: a document that updates a seed may carry the clause
            # an implementation actually read.
            related = related + rfc.updates + rfc.updated_by
        frontier.extend((n, d + 1) for n in related)
    return seen


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--index", required=True, type=pathlib.Path)
    ap.add_argument("--seeds", nargs="*", default=[])
    ap.add_argument("--check", type=pathlib.Path)
    ap.add_argument("--updates", action="store_true",
                    help="Also follow updates/updated-by, one hop from each seed.")
    ap.add_argument("--depth", type=int, default=3,
                    help="Max hops along the obsoletion chain (default 3).")
    args = ap.parse_args()

    index = load_index(args.index)
    print(f"index: {len(index)} RFCs", file=sys.stderr)

    seeds = list(args.seeds)
    listed: set[str] = set()
    if args.check:
        import yaml
        doc = yaml.safe_load(args.check.read_text()) or {}
        listed = {str(e["number"]) for e in (doc.get("rfcs") or [])}
        # Documented exclusions count as accounted-for. Without them the audit
        # reports the same irrelevant relatives forever and stops being read.
        excluded = {str(k) for k in (doc.get("exclude") or {})}
        listed |= excluded
        seeds += sorted(listed)

    if not seeds:
        ap.error("give --seeds or --check")

    found = closure(index, seeds, follow_updates=args.updates, depth=args.depth)

    for number in sorted(found, key=int):
        rfc = found[number]
        mark = " " if not listed else ("+" if number in listed else "MISSING")
        print(f"{mark:>8} {rfc.label()}")

    if listed:
        missing = sorted(set(found) - listed, key=int)
        print(
            f"\n{len(listed)} accounted for, {len(found)} in closure, "
            f"{len(missing)} unexplained",
            file=sys.stderr,
        )
        if missing:
            print(
                "  Add each to rfcs/index.yaml, or to its `exclude:` map with a "
                "reason.",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
