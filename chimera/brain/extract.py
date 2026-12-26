"""Deterministic ABNF extraction.

Before the model sees anything, pull the ABNF out mechanically. Two reasons:

1. ABNF is the normative part. Having it verbatim means the model is asked to
   *translate and extend* a known-correct rule set, not to recall one -- which
   is where a language model would otherwise invent a plausible-looking
   production that no RFC contains.
2. It is a check. Every rule the model emits that claims an ABNF basis can be
   matched against the extracted set, and one that cites a rule name appearing
   in no RFC is rejected before it reaches a campaign.

RFC ABNF appears as indented blocks of ``name = elements`` with continuation
lines, usually inside a figure. The grammar is loose across RFC vintages, so the
extraction is conservative: it keeps what is unambiguously a rule definition.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 'rule-name = definition' or 'rule-name =/ incremental-alternative'
RULE_START = re.compile(
    r"^(?P<indent>\s*)(?P<name>[A-Za-z][A-Za-z0-9-]*)\s*=(?P<inc>/?)\s*(?P<body>.*)$"
)
# Lines that look like prose rather than ABNF continuation.
PROSE_HINT = re.compile(r"[.;]\s*$|^\s*(?:Note|For example|See|where)\b", re.IGNORECASE)


@dataclass
class AbnfRule:
    name: str
    body: str
    rfc: str
    line: int
    incremental: bool = False

    def render(self) -> str:
        op = "=/" if self.incremental else "="
        return f"{self.name} {op} {self.body}"


@dataclass
class AbnfSet:
    rules: dict[str, list[AbnfRule]] = field(default_factory=dict)

    def add(self, rule: AbnfRule) -> None:
        self.rules.setdefault(rule.name, []).append(rule)

    def names(self) -> set[str]:
        return set(self.rules)

    def render(self, limit: int | None = None) -> str:
        out: list[str] = []
        for name in sorted(self.rules):
            for rule in self.rules[name]:
                out.append(f"[RFC{rule.rfc}:{rule.line}] {rule.render()}")
        if limit is not None:
            out = out[:limit]
        return "\n".join(out)

    def __len__(self) -> int:
        return sum(len(v) for v in self.rules.values())


def extract(text: str, rfc: str) -> AbnfSet:
    """Pull ABNF rule definitions out of RFC plain text."""
    result = AbnfSet()
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        match = RULE_START.match(lines[i])
        if not match or not match.group("indent"):
            # Require indentation: unindented 'Foo = bar' at column 0 in RFC
            # text is nearly always prose or a table, not an ABNF figure.
            i += 1
            continue

        name = match.group("name")
        body_parts = [match.group("body").strip()]
        base_indent = len(match.group("indent"))
        j = i + 1

        while j < len(lines):
            line = lines[j]
            if not line.strip():
                break
            indent = len(line) - len(line.lstrip())
            if indent <= base_indent:
                break
            if RULE_START.match(line) and len(RULE_START.match(line).group("indent")) <= base_indent:
                break
            stripped = line.strip()
            if PROSE_HINT.search(stripped) and not stripped.startswith(("/", "*", "(", "[")):
                break
            body_parts.append(stripped)
            j += 1

        body = " ".join(p for p in body_parts if p).strip()
        if body and _looks_like_abnf(body):
            result.add(
                AbnfRule(
                    name=name,
                    body=body,
                    rfc=rfc,
                    line=i + 1,
                    incremental=match.group("inc") == "/",
                )
            )
        i = max(j, i + 1)
    return result


def _looks_like_abnf(body: str) -> bool:
    """Heuristic filter for a definition body.

    ABNF bodies are built from rule references, quoted literals, %x hex,
    repetition and grouping. A body that is a plain English sentence is prose
    that happened to contain an equals sign.
    """
    if len(body) > 600:
        return False
    signals = (
        '"' in body
        or "%x" in body
        or "*" in body
        or "/" in body
        or "[" in body
        or "(" in body
        or re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", body) is not None
    )
    words = body.split()
    prose = sum(1 for w in words if w.islower() and len(w) > 3 and "-" not in w)
    return bool(signals) and prose <= max(3, len(words) // 2)


def extract_many(docs: dict[str, str]) -> AbnfSet:
    """Extract from several RFCs. ``docs`` maps RFC number -> text."""
    combined = AbnfSet()
    for rfc, text in docs.items():
        for rules in extract(text, rfc).rules.values():
            for rule in rules:
                combined.add(rule)
    return combined


def verify_citations(claimed: list[str], known: AbnfSet) -> list[str]:
    """Return claimed ABNF rule names that appear in no indexed RFC.

    A non-empty result is the brain inventing provenance, which is the one
    failure mode of this design that would quietly corrupt a paper's claims.
    """
    return sorted({c for c in claimed if c and c not in known.names()})
