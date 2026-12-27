"""Finding underspecification, not just syntax.

A grammar derived only from ABNF produces *valid* requests, and valid requests
mostly agree. The disagreements live where the prose is vague: a SHOULD nobody
enforces, a behaviour declared undefined, a clause kept "for historical
reasons", an instruction to be tolerant of malformed input.

So this module hunts those clauses first, mechanically, and only then asks the
model what each one means. The order matters for the same reason ABNF is
extracted before synthesis: the model is asked to *interpret* text that is
quoted in front of it, not to recall which parts of a specification are vague.
A candidate carries its RFC, section and line, so every ambiguity record can be
checked against the document.

Two kinds of ambiguity are worth separating:

* **within one clause** -- the text admits more than one reading.
* **between two specifications** -- a current and a superseded document give
  different answers for the same bytes. RFC 3023 says the charset parameter
  wins over the XML declaration; RFC 7303 obsoletes it and resolves the same
  question differently. A parser written against each reads the same body as
  different text, with no error on either side.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .corpus import RfcDoc, RfcEntry, load_doc, select

# RFC 2119 keywords that leave room. MUST and MUST NOT do not: they are the
# clauses implementations are most likely to agree on, so they are not scanned.
PERMISSIVE_KEYWORDS = (
    "SHOULD NOT",
    "SHOULD",
    "MAY",
    "OPTIONAL",
    "RECOMMENDED",
    "NOT RECOMMENDED",
)

# Phrases that mark a question the specification declines to settle. Each one
# is a place two implementations can both be conformant and disagree.
VAGUE_PHRASES = (
    r"undefined",
    r"unspecified",
    r"not specified",
    r"implementation[- ](?:defined|specific|dependent)",
    r"at the discretion",
    r"left to the implementation",
    r"no (?:specific )?requirement",
    r"arbitrary",
    r"may vary",
    r"best[- ]effort",
    r"for historical reasons",
    r"for (?:backward[s]? )?compatibility",
    r"legacy",
    r"deprecated",
    r"obsolete",
    r"tolerant",
    r"liberal in what",
    r"robustness",
    r"silently",
    r"ignore[sd]? ",
    r"undetermined",
    r"is not defined",
    r"out of scope",
    r"ought to",
    r"where possible",
    r"if possible",
    r"typically",
    r"usually",
    r"generally",
)

KEYWORD_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in PERMISSIVE_KEYWORDS) + r")\b"
)
VAGUE_RE = re.compile(r"(" + "|".join(VAGUE_PHRASES) + r")", re.IGNORECASE)
SECTION_RE = re.compile(r"^(?P<num>\d+(?:\.\d+)*|Appendix\s+[A-Z](?:\.\d+)*)\.?\s+\S")


@dataclass
class Candidate:
    """One clause worth asking about, with enough context to verify it."""

    rfc: str
    status: str
    section: str
    line: int
    keyword: str
    kind: str
    """'permissive' (an RFC 2119 keyword) or 'vague' (a hedging phrase)."""
    text: str

    def render(self) -> str:
        return (
            f"[RFC{self.rfc} §{self.section} L{self.line} {self.kind}:{self.keyword}"
            f" status={self.status}]\n{self.text}"
        )


@dataclass
class ScanReport:
    candidates: list[Candidate] = field(default_factory=list)

    def by_rfc(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for c in self.candidates:
            out[c.rfc] = out.get(c.rfc, 0) + 1
        return out

    def by_kind(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for c in self.candidates:
            out[c.kind] = out.get(c.kind, 0) + 1
        return out

    def render(self, limit: int | None = None) -> str:
        shown = self.candidates[:limit] if limit else self.candidates
        return "\n\n".join(c.render() for c in shown)

    def __len__(self) -> int:
        return len(self.candidates)


def _paragraphs(text: str) -> list[tuple[int, str, str]]:
    """Split RFC text into (start_line, section, paragraph).

    RFC body text is wrapped at ~72 columns with blank lines between
    paragraphs, so a paragraph is the right unit: a sentence alone loses the
    antecedent of "it", and a whole section is too much to quote per candidate.
    """
    out: list[tuple[int, str, str]] = []
    section = "?"
    buf: list[str] = []
    start = 1

    for i, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        match = SECTION_RE.match(line)
        if match:
            if buf:
                out.append((start, section, " ".join(buf)))
                buf = []
            section = match.group("num").replace("Appendix ", "")
            start = i
            continue
        if not stripped or stripped.startswith("\f"):
            if buf:
                out.append((start, section, " ".join(buf)))
                buf = []
            continue
        # Page furniture: RFC pages carry running headers and footers.
        if re.match(r"^(RFC \d+|\s*\[Page \d+\]|.*\[Page \d+\]$)", stripped):
            continue
        if not buf:
            start = i
        buf.append(stripped)

    if buf:
        out.append((start, section, " ".join(buf)))
    return out


def scan(doc: RfcDoc, max_per_rfc: int | None = None) -> list[Candidate]:
    """Deterministically find clauses that leave room for divergence."""
    found: list[Candidate] = []

    for start, section, para in _paragraphs(doc.text):
        if len(para) < 40:
            continue

        keyword_hit = KEYWORD_RE.search(para)
        vague_hit = VAGUE_RE.search(para)
        if not keyword_hit and not vague_hit:
            continue

        # A paragraph with a permissive keyword AND a hedging phrase is the
        # richest kind, so prefer that label.
        if keyword_hit and vague_hit:
            kind, keyword = "permissive+vague", keyword_hit.group(1)
        elif keyword_hit:
            kind, keyword = "permissive", keyword_hit.group(1)
        else:
            kind, keyword = "vague", vague_hit.group(1).lower()

        found.append(
            Candidate(
                rfc=doc.number,
                status=doc.status,
                section=section,
                line=start,
                keyword=keyword,
                kind=kind,
                text=para,
            )
        )
        if max_per_rfc and len(found) >= max_per_rfc:
            break

    return found


def scan_corpus(
    entries: list[RfcEntry],
    topics: list[str] | None = None,
    statuses: list[str] | None = None,
    max_per_rfc: int | None = 40,
    sections_only: bool = True,
) -> ScanReport:
    """Scan the selected corpus. No API call.

    ``sections_only`` restricts the scan to the sections the index names, which
    is where the grammar-relevant prose is; scanning whole documents surfaces a
    great deal of true-but-irrelevant hedging about caching and connections.
    """
    from .corpus import slice_sections

    report = ScanReport()
    for entry in select(entries, topics, statuses):
        if not entry.cache_path().exists():
            continue
        doc = load_doc(entry)
        if sections_only and entry.sections:
            doc = RfcDoc(
                number=doc.number,
                title=doc.title,
                topic=doc.topic,
                status=doc.status,
                text=slice_sections(doc, entry.sections),
                sections=entry.sections,
            )
        report.candidates.extend(scan(doc, max_per_rfc=max_per_rfc))
    return report


def rank(candidates: list[Candidate], limit: int) -> list[Candidate]:
    """Pick the candidates most likely to yield a parser split.

    Ranked, not truncated: an arbitrary first-N would be dominated by whichever
    RFC happens to be first in the index. Preference order:

    1. permissive+vague clauses -- a SHOULD that is also hedged
    2. superseded documents -- where the text differs from what replaced it,
       which is itself a prediction about older implementations
    3. spread across RFCs, so one verbose document cannot crowd out the rest
    """
    kind_rank = {"permissive+vague": 0, "vague": 1, "permissive": 2}

    def key(c: Candidate) -> tuple:
        return (kind_rank.get(c.kind, 3), 0 if c.status != "current" else 1)

    ordered = sorted(candidates, key=key)

    out: list[Candidate] = []
    seen: dict[str, int] = {}
    per_rfc_cap = max(2, limit // max(1, len({c.rfc for c in candidates})))
    for c in ordered:
        if seen.get(c.rfc, 0) >= per_rfc_cap:
            continue
        out.append(c)
        seen[c.rfc] = seen.get(c.rfc, 0) + 1
        if len(out) >= limit:
            break

    # Backfill if the per-RFC cap left room.
    if len(out) < limit:
        for c in ordered:
            if c not in out:
                out.append(c)
            if len(out) >= limit:
                break
    return out


def conflict_pairs(entries: list[RfcEntry]) -> list[tuple[RfcEntry, RfcEntry]]:
    """Current/superseded pairs on the same topic, for cross-spec comparison.

    Pairing by topic rather than by the obsoletion edge is deliberate: RFC 3023
    and RFC 7303 are an obsoletion pair, but so are RFC 2616 and RFC 9112 only
    transitively, and the interesting comparison is between documents an
    implementer might plausibly have followed -- which is a topic question.
    """
    pairs: list[tuple[RfcEntry, RfcEntry]] = []
    by_topic: dict[str, list[RfcEntry]] = {}
    for entry in entries:
        by_topic.setdefault(entry.topic, []).append(entry)

    for topic_entries in by_topic.values():
        current = [e for e in topic_entries if e.status == "current"]
        old = [e for e in topic_entries if e.status != "current"]
        for c in current:
            for o in old:
                pairs.append((c, o))
    return pairs


# ---------------------------------------------------------------------------
# The model-driven half. Everything above is deterministic and free.
# ---------------------------------------------------------------------------


@dataclass
class Reading:
    interpretation: str
    consequence: str
    likely_implementations: str


@dataclass
class Ambiguity:
    rfc: str
    section: str
    clause: str
    why_ambiguous: str
    readings: list[Reading]
    discriminating_input: str
    affects_first_field: bool
    confidence: str
    quote_verified: bool = False
    """Whether ``clause`` was found in the text actually supplied.

    A fabricated quote is the failure mode that would quietly corrupt a paper:
    an ambiguity that reads plausibly, cites a section, and is invented. So the
    quote is checked against the corpus rather than trusted."""

    def render(self) -> str:
        mark = "" if self.quote_verified else "  [!! QUOTE NOT FOUND IN CORPUS]"
        lines = [
            f"RFC{self.rfc} §{self.section} ({self.confidence} confidence"
            f"{', reaches first field' if self.affects_first_field else ''}){mark}",
            f"  clause: {self.clause[:200]}",
            f"  why:    {self.why_ambiguous}",
        ]
        for i, r in enumerate(self.readings, 1):
            lines.append(f"  reading {i}: {r.interpretation}")
            lines.append(f"             -> {r.consequence}")
        lines.append(f"  input:  {self.discriminating_input[:160]}")
        return "\n".join(lines)


@dataclass
class Conflict:
    question: str
    newer_rfc: str
    newer_says: str
    older_rfc: str
    older_says: str
    same_bytes_differ: bool
    discriminating_input: str
    confidence: str

    def render(self) -> str:
        return (
            f"{self.question} ({self.confidence} confidence)\n"
            f"  RFC{self.newer_rfc}: {self.newer_says}\n"
            f"  RFC{self.older_rfc}: {self.older_says}\n"
            f"  input: {self.discriminating_input[:160]}"
        )


@dataclass
class AmbiguityReport:
    ambiguities: list[Ambiguity] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    scanned: int = 0
    asked: int = 0

    @property
    def unverified_quotes(self) -> list[Ambiguity]:
        return [a for a in self.ambiguities if not a.quote_verified]

    def reportable(self) -> list[Ambiguity]:
        """High- and medium-confidence ambiguities that can reach the first field."""
        return [
            a
            for a in self.ambiguities
            if a.affects_first_field
            and a.confidence in ("high", "medium")
            and a.quote_verified
        ]

    def summary(self) -> str:
        lines = [
            f"scanned {self.scanned} candidate clauses, asked about {self.asked}",
            f"  {len(self.ambiguities)} ambiguities "
            f"({len(self.reportable())} reach the first field at medium+ confidence)",
            f"  {len([c for c in self.conflicts if c.same_bytes_differ])} "
            f"cross-specification conflicts affecting the same bytes",
        ]
        if self.unverified_quotes:
            lines.append(
                f"  !! {len(self.unverified_quotes)} quote(s) not found in the "
                "corpus -- treat those entries as unsourced"
            )
        return "\n".join(lines)

    def as_dict(self) -> dict:
        return {
            "ambiguities": [
                {
                    "rfc": a.rfc,
                    "section": a.section,
                    "clause": a.clause,
                    "why_ambiguous": a.why_ambiguous,
                    "readings": [
                        {
                            "interpretation": r.interpretation,
                            "consequence": r.consequence,
                            "likely_implementations": r.likely_implementations,
                        }
                        for r in a.readings
                    ],
                    "discriminating_input": a.discriminating_input,
                    "affects_first_field": a.affects_first_field,
                    "confidence": a.confidence,
                    "quote_verified": a.quote_verified,
                }
                for a in self.ambiguities
            ],
            "conflicts": [
                {
                    "question": c.question,
                    "newer_rfc": c.newer_rfc,
                    "newer_says": c.newer_says,
                    "older_rfc": c.older_rfc,
                    "older_says": c.older_says,
                    "same_bytes_differ": c.same_bytes_differ,
                    "discriminating_input": c.discriminating_input,
                    "confidence": c.confidence,
                }
                for c in self.conflicts
            ],
        }


def _normalise(text: str) -> str:
    """Collapse whitespace for quote matching.

    RFC text is hard-wrapped at ~72 columns, so a quoted sentence will not match
    the source byte-for-byte; the paragraph reconstruction in `_paragraphs`
    already rejoined lines, but the model may re-wrap or re-space. Collapsing
    whitespace is enough to catch a fabricated quote without rejecting a
    faithful one.
    """
    return re.sub(r"\s+", " ", text).strip().lower()


def verify_quotes(ambiguities: list[Ambiguity], supplied_text: str) -> None:
    """Mark each ambiguity according to whether its clause is in the text."""
    haystack = _normalise(supplied_text)
    for a in ambiguities:
        needle = _normalise(a.clause)
        # A short fragment matches too easily to be evidence of anything.
        a.quote_verified = len(needle) >= 30 and needle in haystack


def find_ambiguities(
    brain,
    entries: list[RfcEntry],
    topics: list[str] | None = None,
    statuses: list[str] | None = None,
    batch: int = 25,
    max_candidates: int = 50,
) -> AmbiguityReport:
    """Scan, rank, then ask what the surviving clauses actually mean.

    Batched because a single request carrying every candidate produces a
    shallow pass over all of them; ~25 clauses is enough context to compare
    them against each other and few enough to reason about individually.
    """
    from .provider import cached_system, plain_system
    from .schema import AMBIGUITY_SCHEMA
    from .synthesize import _prompt

    scan_report = scan_corpus(entries, topics=topics, statuses=statuses)
    chosen = rank(scan_report.candidates, max_candidates)

    report = AmbiguityReport(scanned=len(scan_report), asked=len(chosen))
    standing = plain_system(_prompt("standing.md"))

    for start in range(0, len(chosen), batch):
        chunk = chosen[start : start + batch]
        rendered = "\n\n".join(c.render() for c in chunk)
        user = _prompt("ambiguity.md").format(candidates=rendered)

        # The clauses go in the cached block: a refine loop comes back to the
        # same batch, and the quoted text is the bulk of the request.
        doc = brain.emit_json(
            [standing, cached_system(rendered)], user, AMBIGUITY_SCHEMA
        )

        found = [
            Ambiguity(
                rfc=str(a.get("rfc", "")),
                section=str(a.get("section", "")),
                clause=a.get("clause", ""),
                why_ambiguous=a.get("why_ambiguous", ""),
                readings=[
                    Reading(
                        interpretation=r.get("interpretation", ""),
                        consequence=r.get("consequence", ""),
                        likely_implementations=r.get("likely_implementations", ""),
                    )
                    for r in (a.get("readings") or [])
                ],
                discriminating_input=a.get("discriminating_input", ""),
                affects_first_field=bool(a.get("affects_first_field")),
                confidence=str(a.get("confidence", "low")),
            )
            for a in (doc.get("ambiguities") or [])
        ]
        verify_quotes(found, rendered)
        report.ambiguities.extend(found)

    return report


def find_conflicts(
    brain,
    entries: list[RfcEntry],
    topics: list[str] | None = None,
    max_pairs: int = 6,
) -> list[Conflict]:
    """Compare current/superseded pairs for answers that differ on the same bytes."""
    from .corpus import load_doc, slice_sections
    from .provider import cached_system, plain_system
    from .schema import CONFLICT_SCHEMA
    from .synthesize import _prompt

    selected = select(entries, topics=topics)
    pairs = conflict_pairs(selected)[:max_pairs]
    standing = plain_system(_prompt("standing.md"))
    out: list[Conflict] = []

    for newer, older in pairs:
        if not (newer.cache_path().exists() and older.cache_path().exists()):
            continue
        newer_doc, older_doc = load_doc(newer), load_doc(older)
        text = (
            f"=== RFC {newer.number} ({newer.status}) ===\n"
            + slice_sections(newer_doc, newer.sections)
            + f"\n\n=== RFC {older.number} ({older.status}) ===\n"
            + slice_sections(older_doc, older.sections)
        )
        user = _prompt("conflict.md").format(
            newer_rfc=newer.number,
            newer_title=newer.title,
            older_rfc=older.number,
            older_title=older.title,
            older_status=older.status,
            text=text,
        )
        doc = brain.emit_json([standing, cached_system(text)], user, CONFLICT_SCHEMA)
        out.extend(
            Conflict(
                question=c.get("question", ""),
                newer_rfc=str(c.get("newer_rfc", newer.number)),
                newer_says=c.get("newer_says", ""),
                older_rfc=str(c.get("older_rfc", older.number)),
                older_says=c.get("older_says", ""),
                same_bytes_differ=bool(c.get("same_bytes_differ")),
                discriminating_input=c.get("discriminating_input", ""),
                confidence=str(c.get("confidence", "low")),
            )
            for c in (doc.get("conflicts") or [])
        )
    return out
