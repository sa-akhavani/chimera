"""Grammar model and alternative syntax.

Chimera's packs are YAML. The loader also reads an interoperable Python
``config`` format, published with T-Reqs (Jabiyev et al., CCS 2021), in which a
grammar is a plain dict::

    config.grammar = {
        '<start>':       ['<request>'],
        '<method-name>': ['(GET, opt(prob=0.99))', 'HEAD', 'POST'],
        '<newline>':     ['\\r\\n'],
    }

Each value is a list of alternatives. An alternative is a string of literal
text and ``<nonterminal>`` references. The optional ``(ALT, opt(prob=P))``
wrapper gives one alternative an explicit probability.

Both formats share that alternative syntax verbatim, so a grammar written for
either one loads here unchanged. Chimera's model adds:

* ``MutationPolicy`` -- the interoperable format's ``symbol_mutation_types``
  (0 = tree, 1 = string), expressed as an enum instead of a magic int.
* ``provenance`` -- RFC id and section behind each rule, so the oracle can
  attribute a finding to the clause it came from.
* ``GrammarPack`` -- rules + policy + provenance as one addressable unit, which
  is what the brain emits and what a campaign composes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum

SYMBOL_RE = re.compile(r"<[a-zA-Z0-9_.:-]+>")
# '(ALTERNATIVE, opt(prob=0.9))' -- the probability-annotated alternative form.
OPT_RE = re.compile(r"^\((?P<body>.*),\s*opt\(prob=(?P<prob>[0-9.]+)\)\)$", re.DOTALL)


class MutationKind(str, Enum):
    """How a symbol is mutated when the mutator selects it.

    TREE   -- swap the subtree for a fresh derivation of a symbol from the pool
              (T-Reqs ``symbol_mutation_types`` value 0).
    STRING -- edit the rendered bytes in place: insert, replace or delete a
              byte from ``char_pool`` (T-Reqs value 1).
    """

    TREE = "tree"
    STRING = "string"

    @classmethod
    def from_treqs(cls, value: int | str) -> MutationKind:
        if isinstance(value, str):
            return cls(value)
        return cls.TREE if int(value) == 0 else cls.STRING


@dataclass(frozen=True)
class Alternative:
    """One right-hand side of a production."""

    template: str
    probability: float | None = None
    origin: str | None = None

    @property
    def symbols(self) -> list[str]:
        return SYMBOL_RE.findall(self.template)

    @classmethod
    def parse(cls, raw: str, origin: str | None = None) -> Alternative:
        match = OPT_RE.match(raw.strip())
        if match:
            return cls(
                template=match.group("body"),
                probability=float(match.group("prob")),
                origin=origin,
            )
        return cls(template=raw, probability=None, origin=origin)


@dataclass
class Rule:
    """A nonterminal and its alternatives."""

    symbol: str
    alternatives: list[Alternative]
    rfc: str | None = None
    section: str | None = None
    note: str | None = None

    def weights(self) -> list[float]:
        """Resolve alternative probabilities into sampling weights.

        Alternatives carrying ``opt(prob=P)`` take exactly P of the mass; the
        remainder is split evenly among the unannotated ones. This reproduces
        T-Reqs' behaviour, where ``'(GET, opt(prob=0.99))'`` among nine methods
        means GET 99% of the time and the other eight share 1%.
        """
        fixed = [a.probability for a in self.alternatives]
        claimed = sum(p for p in fixed if p is not None)
        free = [i for i, p in enumerate(fixed) if p is None]

        if not free:
            total = claimed or 1.0
            return [(p or 0.0) / total for p in fixed]

        remainder = max(0.0, 1.0 - claimed)
        share = remainder / len(free) if free else 0.0
        return [share if p is None else p for p in fixed]


@dataclass
class MutationPolicy:
    """Which symbols are mutable, and how."""

    symbol_kinds: dict[str, MutationKind] = field(default_factory=dict)
    symbol_pool: list[Alternative] = field(default_factory=list)
    char_pool: list[bytes] = field(default_factory=list)
    min_mutations: int = 1
    max_mutations: int = 1

    def mutable_symbols(self) -> list[str]:
        return list(self.symbol_kinds)

    def kind_for(self, symbol: str) -> MutationKind | None:
        return self.symbol_kinds.get(symbol)


@dataclass
class GrammarPack:
    """A named, addressable bundle of rules plus its mutation policy.

    Packs compose: a campaign loads a transport-level pack (request line,
    headers) and a payload pack (multipart, urlencoded, ...) and merges them.
    Later packs win on symbol collisions, which is how a brain-generated pack
    overrides a baseline rule.
    """

    name: str
    rules: dict[str, Rule] = field(default_factory=dict)
    policy: MutationPolicy = field(default_factory=MutationPolicy)
    start_symbol: str = "<start>"
    provenance: dict[str, str] = field(default_factory=dict)

    def merge(self, other: GrammarPack, name: str | None = None) -> GrammarPack:
        rules = dict(self.rules)
        rules.update(other.rules)

        kinds = dict(self.policy.symbol_kinds)
        kinds.update(other.policy.symbol_kinds)

        policy = MutationPolicy(
            symbol_kinds=kinds,
            symbol_pool=other.policy.symbol_pool or self.policy.symbol_pool,
            char_pool=other.policy.char_pool or self.policy.char_pool,
            min_mutations=other.policy.min_mutations or self.policy.min_mutations,
            max_mutations=other.policy.max_mutations or self.policy.max_mutations,
        )
        prov = {**self.provenance, **other.provenance}
        return GrammarPack(
            name=name or f"{self.name}+{other.name}",
            rules=rules,
            policy=policy,
            start_symbol=other.start_symbol or self.start_symbol,
            provenance=prov,
        )

    def undefined_symbols(self) -> set[str]:
        """Referenced nonterminals with no rule. A non-empty result is a bug.

        The brain's output goes through this before it is ever used to generate:
        a hallucinated ``<content-disposition-ext>`` reference fails here rather
        than halfway through a campaign.
        """
        referenced: set[str] = set()
        for rule in self.rules.values():
            for alt in rule.alternatives:
                referenced.update(alt.symbols)
        return {s for s in referenced if s not in self.rules}

    def unreachable_symbols(self) -> set[str]:
        """Rules not reachable from the start symbol -- dead grammar weight."""
        seen: set[str] = set()
        stack = [self.start_symbol]
        while stack:
            sym = stack.pop()
            if sym in seen or sym not in self.rules:
                continue
            seen.add(sym)
            for alt in self.rules[sym].alternatives:
                stack.extend(alt.symbols)
        return set(self.rules) - seen

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.start_symbol not in self.rules:
            problems.append(f"start symbol {self.start_symbol} has no rule")
        for sym in sorted(self.undefined_symbols()):
            problems.append(f"undefined symbol referenced: {sym}")
        for sym, rule in self.rules.items():
            if not rule.alternatives:
                problems.append(f"rule {sym} has no alternatives")
        for sym in sorted(self.policy.symbol_kinds):
            if sym not in self.rules:
                problems.append(f"mutation policy names unknown symbol: {sym}")
        return problems


def rules_from_treqs(
    mapping: dict[str, Iterable[str]],
    origin: str | None = None,
) -> dict[str, Rule]:
    """Build Rule objects from a raw T-Reqs grammar dict."""
    out: dict[str, Rule] = {}
    for symbol, alternatives in mapping.items():
        out[symbol] = Rule(
            symbol=symbol,
            alternatives=[Alternative.parse(a, origin=origin) for a in alternatives],
        )
    return out
