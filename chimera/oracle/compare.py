"""Differential analysis across targets.

One request produces 20 verdicts. This module decides whether that vector is
interesting, what kind of interesting it is, and which signature it belongs to
so that the hundredth witness of a known bug does not get reported as new.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum

from .verdict import TargetVerdict, Verdict


class FindingClass(str, Enum):
    NONE = "none"
    """Every usable target agreed. Not interesting."""

    SPLIT_ACCEPT = "split_accept"
    """Some targets accepted the canary, others rejected the request outright.
    The classic parser-differential shape: one tier of a stack would pass this
    through and the next would not."""

    CONTENT_DISAGREEMENT = "content_disagreement"
    """Two or more targets accepted and disagree about the first field. The
    most dangerous class -- nothing errors anywhere, and two components of the
    same system hold different data."""

    LONE_ACCEPT = "lone_accept"
    """Exactly one target accepted. Usually a permissive outlier."""

    LONE_REJECT = "lone_reject"
    """Exactly one target rejected what everything else accepted. Usually a
    strict outlier, and the cheapest kind of finding to dismiss -- but it is
    also how you find the one parser that is right."""

    LIVENESS = "liveness"
    """A target hung or stopped answering. Possible DoS surface; always worth
    separating from a parse rejection."""


# Which classes a campaign reports by default. LONE_REJECT is noisy on a
# 20-target fleet, so it is opt-in.
DEFAULT_REPORTABLE = (
    FindingClass.SPLIT_ACCEPT,
    FindingClass.CONTENT_DISAGREEMENT,
    FindingClass.LONE_ACCEPT,
    FindingClass.LIVENESS,
)


@dataclass
class Differential:
    finding_class: FindingClass
    signature: str
    verdicts: dict[str, TargetVerdict]
    clusters: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    parsers: dict[str, str] = field(default_factory=dict)
    """target -> parser, for the independence correction below."""

    @property
    def is_finding(self) -> bool:
        return self.finding_class is not FindingClass.NONE

    def accepting(self) -> list[str]:
        return sorted(t for t, v in self.verdicts.items() if v.verdict.accepted)

    def rejecting(self) -> list[str]:
        return sorted(
            t
            for t, v in self.verdicts.items()
            if v.verdict in (Verdict.REJECT_APP, Verdict.REJECT_SERVER, Verdict.NO_RESPONSE)
        )

    def _parsers_of(self, targets: list[str]) -> list[str]:
        return sorted({self.parsers.get(t) or t for t in targets})

    def accepting_parsers(self) -> list[str]:
        return self._parsers_of(self.accepting())

    def rejecting_parsers(self) -> list[str]:
        return self._parsers_of(self.rejecting())

    def independence(self) -> tuple[int, int]:
        """(distinct parsers involved, distinct targets involved).

        When these diverge sharply the finding is weaker than the target count
        suggests -- the extra targets are the same parser counted twice."""
        usable = [t for t, v in self.verdicts.items() if v.verdict.is_usable]
        return len(self._parsers_of(usable)), len(usable)

    def is_single_parser_split(self) -> bool:
        """True when no parser appears on only one side of the split.

        That is: every parser that accepts also rejects somewhere, which means
        the disagreement is framework glue around a shared parser rather than a
        parser difference. Worth knowing before writing it up."""
        acc, rej = set(self.accepting_parsers()), set(self.rejecting_parsers())
        return bool(acc) and bool(rej) and not (acc ^ rej)

    def summary(self) -> str:
        acc, rej = self.accepting(), self.rejecting()
        acc_p, rej_p = self.accepting_parsers(), self.rejecting_parsers()
        tail = ""
        if self.parsers:
            tail = f" | parsers {len(acc_p)}v{len(rej_p)}"
            if self.is_single_parser_split():
                tail += " (SAME parser both sides -- framework glue)"
        return (
            f"{self.finding_class.value} [{self.signature}] "
            f"accept={len(acc)} reject={len(rej)}{tail} :: "
            f"{', '.join(acc[:4])}{' ...' if len(acc) > 4 else ''} | "
            f"{', '.join(rej[:4])}{' ...' if len(rej) > 4 else ''}"
        )


def analyse(
    verdicts: dict[str, TargetVerdict],
    reportable: tuple[FindingClass, ...] = DEFAULT_REPORTABLE,
    parsers: dict[str, str] | None = None,
) -> Differential:
    """Classify one verdict vector.

    ``parsers`` maps target -> parser name. Supplying it does not change the
    classification -- a disagreement is a disagreement -- but it annotates the
    result with how many *independent* parsers are really involved.
    """
    parsers = parsers or {}
    usable = {t: v for t, v in verdicts.items() if v.verdict.is_usable}
    notes: list[str] = []

    down = [t for t, v in verdicts.items() if v.verdict is Verdict.DOWN]
    if down:
        notes.append(f"targets down (excluded): {', '.join(sorted(down))}")

    if len(usable) < 2:
        return Differential(
            FindingClass.NONE,
            _signature(FindingClass.NONE, usable),
            verdicts,
            notes=notes + ["fewer than two usable targets"],
            parsers=parsers,
        )

    clusters: dict[str, list[str]] = defaultdict(list)
    for target, verdict in usable.items():
        clusters[verdict.key()].append(target)
    clusters = {k: sorted(v) for k, v in sorted(clusters.items())}

    hung = [t for t, v in usable.items() if v.verdict is Verdict.HANG]
    canary = [t for t, v in usable.items() if v.verdict.is_success]
    accepted = [t for t, v in usable.items() if v.verdict.accepted]
    rejected = [
        t
        for t, v in usable.items()
        if v.verdict in (Verdict.REJECT_APP, Verdict.REJECT_SERVER, Verdict.NO_RESPONSE)
    ]

    # Distinct non-empty first fields seen among accepting targets.
    contents = {
        v.first_field
        for v in usable.values()
        if v.verdict.accepted and v.first_field is not None
    }

    if hung:
        cls = FindingClass.LIVENESS
        notes.append(f"hung: {', '.join(sorted(hung))}")
    elif len(contents) > 1:
        cls = FindingClass.CONTENT_DISAGREEMENT
        rendered = sorted(f"{n}={v}" for n, v in contents)
        notes.append(f"{len(contents)} distinct first fields: {'; '.join(rendered[:6])}")
    elif canary and rejected:
        cls = FindingClass.SPLIT_ACCEPT
    elif len(accepted) == 1 and len(rejected) >= 2:
        cls = FindingClass.LONE_ACCEPT
    elif len(rejected) == 1 and len(accepted) >= 2:
        cls = FindingClass.LONE_REJECT
    else:
        cls = FindingClass.NONE

    if cls not in reportable:
        cls = FindingClass.NONE

    diff = Differential(
        cls, _signature(cls, usable), verdicts, clusters, notes, parsers
    )
    if cls is not FindingClass.NONE and parsers:
        n_parsers, n_targets = diff.independence()
        if n_parsers < n_targets:
            notes.append(
                f"independence: {n_targets} targets but only {n_parsers} "
                f"distinct parsers -- read the parser split, not the target count"
            )
        if diff.is_single_parser_split():
            notes.append(
                "every parser appears on both sides: this is framework glue "
                "around a shared parser, not a parser difference"
            )
    return diff


def _signature(cls: FindingClass, verdicts: dict[str, TargetVerdict]) -> str:
    """Stable identity of a finding, independent of which input produced it.

    Built from the sorted (target, verdict-key) pairs, so the same behavioural
    split reached from two different mutations collapses to one signature. This
    is what turns "4,000 crashes" into "6 bugs".
    """
    parts = [f"{t}={v.key()}" for t, v in sorted(verdicts.items())]
    digest = hashlib.sha256((cls.value + "|" + "|".join(parts)).encode()).hexdigest()
    return f"{cls.value[:4]}-{digest[:12]}"
