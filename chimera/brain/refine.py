"""Feedback loop: oracle results -> new grammar.

Plan item 4's second half -- the oracle "gives feedback to the brain agent, and
brain agent can generate more grammar based on those".

What gets fed back is deliberately *not* raw logs. A campaign produces hundreds
of thousands of verdict rows, and dumping them would cost a fortune and bury the
signal. Three summaries go back instead:

* the per-witness verdict histogram -- which parsers are permissive, which strict;
* coverage gaps -- witnesses accepting almost nothing, which is a grammar failure
  rather than a result, and the single most common way a campaign wastes budget;
* one witness per distinct finding signature, with its raw bytes.

The last point is where the pruning rule pays off twice. Because descent below a
finding is closed, each signature has a small witness set and a clean first
example, so the feedback is one sharp instance per behaviour instead of a
thousand near-duplicates of the same one.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from ..grammar import GrammarPack
from ..store import Store
from .corpus import RfcEntry, load_index
from .provider import Brain
from .synthesize import SynthesisResult, synthesize

MAX_WITNESS_BYTES = 1400


@dataclass
class Feedback:
    """The oracle's view, rendered for the brain."""

    profile: str
    gaps: str
    findings: str
    totals: dict[str, int]

    def is_empty(self) -> bool:
        return self.totals.get("verdicts", 0) == 0


def collect(store: Store, max_findings: int = 15) -> Feedback:
    profile_rows = store.witness_profile()
    gap_rows = store.coverage_gaps()
    finding_rows = store.split_examples(limit=max_findings)

    return Feedback(
        profile=_render_profile(profile_rows),
        gaps=_render_gaps(gap_rows),
        findings=_render_findings(finding_rows),
        totals={
            "verdicts": sum(r["n"] for r in profile_rows),
            "witnesses": len({r["witness"] for r in profile_rows}),
            "findings": len(finding_rows),
        },
    )


def _render_profile(rows: list[sqlite3.Row]) -> str:
    if not rows:
        return "(no verdicts recorded yet)"
    by_witness: dict[str, list[str]] = {}
    for row in rows:
        by_witness.setdefault(row["witness"], []).append(f"{row['verdict']}={row['n']}")
    return "\n".join(f"{t:<18} {'  '.join(v)}" for t, v in sorted(by_witness.items()))


def _render_gaps(rows: list[sqlite3.Row]) -> str:
    if not rows:
        return "(no coverage data yet)"
    out = []
    for row in rows:
        total = row["total"] or 1
        pct = 100.0 * (row["accepted"] or 0) / total
        flag = "  <-- grammar never reaches this parser" if pct < 2.0 else ""
        out.append(f"{row['witness']:<18} accepted {row['accepted']}/{total} ({pct:.1f}%){flag}")
    return "\n".join(out)


def _render_findings(rows: list[sqlite3.Row]) -> str:
    if not rows:
        return "(no findings yet)"
    out = []
    for row in rows:
        raw = row["raw_request"] or b""
        shown = raw[:MAX_WITNESS_BYTES]
        truncated = " [truncated]" if len(raw) > MAX_WITNESS_BYTES else ""
        out.append(
            f"--- {row['signature']} ({row['finding_class']}, "
            f"{row['witnesses']} witness(es)){truncated}\n"
            f"notes: {row['notes'] or '(none)'}\n"
            f"mutations: {row['mutation_log']}\n"
            f"request bytes (escaped):\n{_escape(shown)}"
        )
    return "\n\n".join(out)


def _escape(data: bytes) -> str:
    """Render bytes so control characters are visible and unambiguous.

    A finding usually turns on a single CR or NUL; pasting raw bytes into a
    prompt would make exactly the interesting byte invisible.
    """
    out = []
    for byte in data:
        char = chr(byte)
        if char == "\r":
            out.append("\\r")
        elif char == "\n":
            out.append("\\n\n")
        elif char == "\t":
            out.append("\\t")
        elif 0x20 <= byte < 0x7F:
            out.append(char)
        else:
            out.append(f"\\x{byte:02x}")
    return "".join(out)


def refine(
    brain: Brain,
    store: Store,
    task: str,
    current: GrammarPack | None = None,
    topics: list[str] | None = None,
    entries: list[RfcEntry] | None = None,
    max_findings: int = 15,
    pack_name: str = "refined",
) -> tuple[SynthesisResult, Feedback]:
    """One refinement round: read the campaign, emit a follow-on pack.

    The returned pack is additive. Merge it onto the current one rather than
    replacing: rules that produced the findings still need to exist for a
    regression run to reproduce them.
    """
    feedback = collect(store, max_findings=max_findings)
    if feedback.is_empty():
        raise ValueError(
            "no verdicts in the store -- run a campaign before refining, "
            "otherwise the brain is being asked to generalise from nothing"
        )

    from .synthesize import _prompt

    focus_block = _prompt("refine.md").format(
        profile=feedback.profile,
        gaps=feedback.gaps,
        findings=feedback.findings,
        task=task,
    )

    result = synthesize(
        brain=brain,
        focus=focus_block,
        topics=topics,
        entries=entries or load_index(),
        existing=current,
        pack_name=pack_name,
    )
    return result, feedback
