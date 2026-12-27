"""Re-testing a finding before believing it.

A single observation is not a result. The fleet run that first exercised all 20
witnesses reported `java-vertx` hanging past a 5-second read timeout -- which
could be a parser waiting for bytes that will not come, or could be a JVM
pausing for GC while 19 other containers competed for the same cores. Those are
very different claims and one observation cannot tell them apart.

So a finding is re-sent, and its *signature* has to come back. Stability is
recorded rather than used to discard: a finding that reproduces 2 times in 5 is
not noise to be thrown away, it is a **nondeterministic** parser, which is its
own result and arguably a worse one. The report filters on stability; the
campaign records it.

Cost is bounded by construction. Re-testing applies only to inputs that already
produced a finding, which after signature dedup and lineage pruning is a small
fraction of a campaign -- 19 of 400 inputs in the run this was built for.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field

from ..transport import TransportConfig, WitnessEndpoint, broadcast
from .compare import DEFAULT_REPORTABLE, FindingClass, analyse
from .verdict import judge


@dataclass
class StabilityResult:
    attempts: int
    matches: int
    """Re-sends whose signature equalled the original."""

    signatures: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)

    @property
    def ratio(self) -> float:
        return self.matches / self.attempts if self.attempts else 0.0

    @property
    def is_stable(self) -> bool:
        """Every re-send agreed. The only claim worth making without caveat."""
        return self.attempts > 0 and self.matches == self.attempts

    @property
    def is_flaky(self) -> bool:
        """Reproduced sometimes. A nondeterministic parser, not noise."""
        return 0 < self.matches < self.attempts

    @property
    def is_spurious(self) -> bool:
        """Never reproduced. Almost always load or timeout, not a parser."""
        return self.attempts > 0 and self.matches == 0

    def label(self) -> str:
        if self.is_stable:
            return f"stable {self.matches}/{self.attempts}"
        if self.is_spurious:
            return f"SPURIOUS 0/{self.attempts}"
        return f"FLAKY {self.matches}/{self.attempts}"

    def distinct_signatures(self) -> set[str]:
        return set(self.signatures)


async def retest(
    endpoints: list[WitnessEndpoint],
    payload: bytes,
    expected_signature: str,
    canary_name: str,
    canary_value: str,
    attempts: int = 3,
    transport: TransportConfig | None = None,
    reportable: tuple[FindingClass, ...] = DEFAULT_REPORTABLE,
    parsers: dict[str, str] | None = None,
    settle: float = 0.05,
    planted: tuple[str, str] | None = None,
    analyser: Callable[[dict], object] | None = None,
) -> StabilityResult:
    """Re-send ``payload`` and count how often the same signature comes back.

    ``settle`` spaces the attempts out. Back-to-back re-sends share whatever
    transient caused a spurious finding -- a GC pause, a cold connection pool --
    and would confirm it. A short gap is what makes the re-test independent
    enough to be worth running.

    ``analyser`` must compute the signature **exactly as the caller did**. The
    default is the single-edge path. A campaign running several edges passes a
    closure over ``analyse_fleet``: otherwise the re-test recomputes a
    single-edge signature, finds it never equals the fleet signature it was
    asked to confirm, and reports every finding as spurious -- which is what
    happened the first time this ran against three edges.
    """
    result = StabilityResult(attempts=attempts, matches=0)

    for i in range(attempts):
        if i and settle:
            await asyncio.sleep(settle)
        responses = await broadcast(endpoints, payload, transport)
        verdicts = {
            name: judge(response, canary_name, canary_value, planted)
            for name, response in responses.items()
        }
        if analyser is not None:
            diff = analyser(verdicts)
        else:
            diff = analyse(verdicts, reportable=reportable, parsers=parsers)
        result.signatures.append(diff.signature)
        result.classes.append(diff.finding_class.value)
        if diff.signature == expected_signature:
            result.matches += 1

    return result


def stability_note(result: StabilityResult, expected_signature: str) -> str:
    """A human-readable account of what re-testing showed."""
    if result.is_stable:
        return f"reproduced {result.matches}/{result.attempts}"

    others = sorted(result.distinct_signatures() - {expected_signature})
    detail = f"reproduced {result.matches}/{result.attempts}"
    if others:
        detail += f"; other signatures seen: {', '.join(others[:3])}"
    if result.is_spurious:
        detail += (
            " -- never reproduced, so this is load or timing rather than a "
            "parser behaviour unless the witnesses were under contention"
        )
    else:
        detail += (
            " -- a parser that answers differently for identical bytes is a "
            "nondeterminism finding in its own right"
        )
    return detail
