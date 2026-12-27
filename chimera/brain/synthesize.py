"""RFC text -> grammar pack.

The pipeline, in order, because the order is the point:

1. ABNF is extracted mechanically (``extract.py``) -- normative syntax, verbatim.
2. The corpus and standing instructions go in a *cached* system prefix.
3. The model emits a pack under a strict JSON schema.
4. The pack is validated structurally (every reference defined, no left
   recursion) **and** for provenance (every cited ABNF name exists).
5. Only then is it written to disk.

Step 4 is what makes the output trustworthy enough to base a paper on. A model
writing fuzzer grammar will occasionally produce a rule that references a
nonterminal it forgot to define, or cite an ABNF rule from the wrong RFC; both
are caught here rather than six hours into a campaign.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass, field
from typing import Any

import yaml

from ..grammar import GrammarPack, pack_from_dict, pack_to_dict
from .corpus import RfcEntry, build_corpus_block, load_doc, load_index, select
from .extract import AbnfSet, extract_many, verify_citations
from .provider import Brain, BrainError, cached_system, digest, plain_system
from .schema import PACK_SCHEMA

PROMPT_DIR = pathlib.Path(__file__).parent / "prompts"


def _prompt(name: str) -> str:
    return (PROMPT_DIR / name).read_text()


@dataclass
class Hypothesis:
    claim: str
    symbols: list[str]
    expected_split: str


@dataclass
class SynthesisResult:
    pack: GrammarPack
    hypotheses: list[Hypothesis]
    abnf_cited: list[str]
    bad_citations: list[str] = field(default_factory=list)
    validation_problems: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    prompt_digest: str = ""

    @property
    def ok(self) -> bool:
        return not self.validation_problems

    def report(self) -> str:
        lines = [
            f"pack '{self.pack.name}': {len(self.pack.rules)} rules, "
            f"{len(self.hypotheses)} hypotheses",
        ]
        if self.bad_citations:
            lines.append(
                f"  !! {len(self.bad_citations)} unverifiable ABNF citations: "
                + ", ".join(self.bad_citations[:8])
            )
        if self.validation_problems:
            lines.append("  !! validation problems:")
            lines.extend(f"     - {p}" for p in self.validation_problems)
        return "\n".join(lines)


def synthesize(
    brain: Brain,
    focus: str,
    topics: list[str] | None = None,
    statuses: list[str] | None = None,
    entries: list[RfcEntry] | None = None,
    existing: GrammarPack | None = None,
    min_rules: int = 15,
    max_rules: int = 60,
    pack_name: str | None = None,
    ambiguities: list | None = None,
) -> SynthesisResult:
    """Ask the brain for a grammar pack covering ``focus``."""
    entries = entries or load_index()
    selected = select(entries, topics=topics, statuses=statuses)
    if not selected:
        raise BrainError(
            f"no RFCs match topics={topics} statuses={statuses}. Known topics: "
            + ", ".join(sorted({e.topic for e in entries}))
        )

    # Raises if the assembly is over budget, naming the filter to narrow with.
    corpus = build_corpus_block(entries, topics=topics, statuses=statuses)
    abnf = extract_many({e.number: load_doc(e).text for e in selected})

    existing_block = ""
    if existing:
        existing_block = (
            "## Existing symbols\n\n"
            "These nonterminals already exist and may be referenced without "
            "redefining them:\n\n```\n"
            + "\n".join(sorted(existing.rules))
            + "\n```\n"
        )

    ambiguity_block = ""
    if ambiguities:
        rendered = "\n\n".join(a.render() for a in ambiguities)
        ambiguity_block = (
            "## Recorded ambiguities\n\n"
            "Clauses quoted from this corpus that admit more than one "
            "implementation, each checked back against the source text. Cover "
            "these first.\n\n```\n" + rendered + "\n```\n\n"
        )

    user = _prompt("synthesize.md").format(
        focus=focus,
        existing_block=existing_block,
        ambiguity_block=ambiguity_block,
        abnf=abnf.render(limit=400) or "(no ABNF extracted -- work from the prose)",
        min_rules=min_rules,
        max_rules=max_rules,
    )

    # Cached prefix: standing instructions, then corpus. Both are byte-identical
    # across every call in a session, so the cache hits from the second call on.
    system_blocks = [
        plain_system(_prompt("standing.md")),
        cached_system(corpus),
    ]

    doc = brain.emit_json(system_blocks, user, PACK_SCHEMA)
    return _build_result(doc, abnf, pack_name or doc.get("name", "generated"), digest(user))


def _build_result(
    doc: dict[str, Any],
    abnf: AbnfSet,
    pack_name: str,
    prompt_digest: str,
) -> SynthesisResult:
    pack = pack_from_dict(
        _to_pack_dict(doc, pack_name), name=pack_name, source="<brain>"
    )
    problems = pack.validate()
    problems.extend(_left_recursion(pack))
    problems.extend(_canary_reachable(pack))

    hypotheses = [
        Hypothesis(
            claim=h.get("claim", ""),
            symbols=list(h.get("symbols") or []),
            expected_split=h.get("expected_split", ""),
        )
        for h in (doc.get("hypotheses") or [])
    ]
    cited = list(doc.get("abnf_cited") or [])

    return SynthesisResult(
        pack=pack,
        hypotheses=hypotheses,
        abnf_cited=cited,
        bad_citations=verify_citations(cited, abnf),
        validation_problems=problems,
        raw=doc,
        prompt_digest=prompt_digest,
    )


def _to_pack_dict(doc: dict[str, Any], pack_name: str) -> dict[str, Any]:
    """Model output shape -> loader shape.

    The schema uses arrays of objects (easier for a model to emit reliably);
    the loader wants maps. This is the only translation between them.
    """
    rules: dict[str, Any] = {}
    for rule in doc.get("rules") or []:
        entry: dict[str, Any] = {"alternatives": rule.get("alternatives") or []}
        if rule.get("rfc") and rule["rfc"].lower() != "none":
            entry["rfc"] = rule["rfc"]
        if rule.get("section"):
            entry["section"] = rule["section"]
        if rule.get("note"):
            entry["note"] = rule["note"]
        rules[rule["symbol"]] = entry

    mutation_in = doc.get("mutation") or {}
    symbols = {
        s["symbol"]: s["kind"] for s in (mutation_in.get("symbols") or []) if s.get("symbol")
    }

    return {
        "name": pack_name,
        "start": doc.get("start", "<start>"),
        "provenance": {"generator": "chimera-brain"},
        "mutation": {
            "min": mutation_in.get("min", 1),
            "max": mutation_in.get("max", 2),
            "symbols": symbols,
            "char_pool": mutation_in.get("char_pool", "framing"),
        },
        "rules": rules,
    }


def _left_recursion(pack: GrammarPack) -> list[str]:
    """Detect cycles reachable without consuming a literal.

    A left-recursive rule makes derivation hang or blow the depth limit on every
    input, which looks like a dead campaign rather than a grammar bug.
    """
    problems: list[str] = []
    for symbol in pack.rules:
        seen: set[str] = set()
        stack = [symbol]
        while stack:
            current = stack.pop()
            rule = pack.rules.get(current)
            if rule is None:
                continue
            for alt in rule.alternatives:
                head = alt.symbols[0] if alt.symbols else None
                if head is None or not alt.template.startswith(head):
                    continue  # a literal is consumed first -- safe
                if head == symbol:
                    problems.append(f"left recursion: {symbol} -> {current} -> {head}")
                    stack = []
                    break
                if head not in seen:
                    seen.add(head)
                    stack.append(head)
    return sorted(set(problems))


def _canary_reachable(pack: GrammarPack) -> list[str]:
    """Check that some derivation can place the canary.

    A pack that can never emit the canary scores 20 identical rejections and
    looks, from the summary, exactly like a pack that found nothing interesting.
    """
    for rule in pack.rules.values():
        for alt in rule.alternatives:
            if "_CANARY_NAME_" in alt.template:
                return []
    return [
        "no rule can emit _CANARY_NAME_ -- the oracle would have nothing to "
        "look for and every witness would score accept_empty or reject"
    ]


def write_pack(
    result: SynthesisResult,
    directory: str | pathlib.Path = "grammars/generated",
) -> pathlib.Path:
    """Persist a validated pack, with its hypotheses, as YAML."""
    directory = pathlib.Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{result.pack.name}.yaml"

    doc = pack_to_dict(result.pack)
    doc["provenance"]["prompt_digest"] = result.prompt_digest
    doc["hypotheses"] = [
        {"claim": h.claim, "symbols": h.symbols, "expected_split": h.expected_split}
        for h in result.hypotheses
    ]
    doc["abnf_cited"] = result.abnf_cited
    if result.bad_citations:
        doc["provenance"]["unverified_citations"] = ", ".join(result.bad_citations)

    path.write_text(yaml.safe_dump(doc, sort_keys=False, width=100, allow_unicode=True))
    return path
