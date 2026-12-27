"""Delta-debugging a finding down to the bytes that matter.

A finding arrives as a few hundred bytes of generated request in which one or
two bytes are load-bearing and the rest is scaffolding. That is fine for a
database and useless for a bug report: nobody reads a 300-byte blob and sees
"the boundary has a trailing tab".

So: ddmin (Zeller & Hildebrandt's delta debugging) over the request, holding the
behaviour invariant. Remove a chunk, re-send, keep the removal if the fleet
still disagrees the same way, and recurse at finer granularity.

Two decisions shape the implementation.

**Lines before bytes.** HTTP is line-structured, and a whole header or a whole
multipart part is far more often removable than an arbitrary byte range.
Minimizing by line first converges in a fraction of the probes, and only then
does the byte pass clean up what is left. On a 300-byte multipart request this
is the difference between roughly 60 fleet probes and several hundred.

**The invariant is the signature, not "still a finding".** Letting any finding
count would let ddmin wander: it would happily delete the body, find that the
fleet now splits on something else entirely, and report that as the minimal
case. `--class-only` relaxes it for the cases where the signature is too
brittle to hold, at the cost of that guarantee.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from ..transport import TransportConfig, WitnessEndpoint, broadcast
from .compare import DEFAULT_REPORTABLE, FindingClass, analyse
from .verdict import judge, planted_canary


@dataclass
class MinimizeResult:
    original: bytes
    minimized: bytes
    probes: int = 0
    signature: str = ""
    held_invariant: bool = True
    notes: list[str] = field(default_factory=list)

    @property
    def saved(self) -> int:
        return len(self.original) - len(self.minimized)

    @property
    def ratio(self) -> float:
        return len(self.minimized) / len(self.original) if self.original else 1.0

    def summary(self) -> str:
        return (
            f"{len(self.original)} -> {len(self.minimized)} bytes "
            f"({self.ratio:.0%}, -{self.saved}) in {self.probes} fleet probes"
        )

    def render(self) -> str:
        return self.minimized.decode("latin-1").replace("\r", "\\r")


class _Probe:
    """Sends a candidate to the fleet and says whether the behaviour held.

    Caches by payload: ddmin re-tests the same candidate across granularity
    levels, and each probe is twenty requests.
    """

    def __init__(
        self,
        endpoints: list[WitnessEndpoint],
        signature: str,
        finding_class: FindingClass,
        canary_name: str,
        canary_value: str,
        transport: TransportConfig | None,
        reportable: tuple[FindingClass, ...],
        parsers: dict[str, str] | None,
        class_only: bool,
        budget: int = 600,
        deadline: float | None = None,
    ) -> None:
        self.endpoints = endpoints
        self.signature = signature
        self.finding_class = finding_class
        self.canary_name = canary_name
        self.canary_value = canary_value
        self.transport = transport
        self.reportable = reportable
        self.parsers = parsers or {}
        self.class_only = class_only
        self.budget = budget
        self.deadline = deadline
        self.count = 0
        self._cache: dict[bytes, bool] = {}

    @property
    def exhausted(self) -> bool:
        """Whether the probe budget is spent.

        Checked inside the ddmin loop, not just around it. ddmin is O(n^2) in
        the worst case, and on a 285-byte request at 14 ms a probe that is tens
        of thousands of probes -- minutes of wall clock for a reduction that was
        supposed to be a convenience. A budget enforced only at the top level
        does nothing."""
        if self.deadline is not None and time.monotonic() >= self.deadline:
            return True
        return self.count >= self.budget

    async def holds(self, payload: bytes) -> bool:
        if not payload:
            return False
        cached = self._cache.get(payload)
        if cached is not None:
            return cached
        if self.exhausted:
            # Out of budget: report "does not hold" so the caller keeps whatever
            # it had rather than accepting an unverified reduction.
            return False

        self.count += 1
        responses = await broadcast(self.endpoints, payload, self.transport)
        # Recomputed per candidate, not hoisted: a reduction can delete the
        # canary's bytes, and the signature must be judged against what this
        # candidate actually carried.
        planted = planted_canary(payload, self.canary_name, self.canary_value)
        verdicts = {
            name: judge(response, self.canary_name, self.canary_value, planted)
            for name, response in responses.items()
        }
        diff = analyse(verdicts, reportable=self.reportable, parsers=self.parsers)

        if self.class_only:
            ok = diff.finding_class is self.finding_class
        else:
            ok = diff.signature == self.signature

        self._cache[payload] = ok
        return ok


def _split(units: list[bytes], n: int) -> list[list[bytes]]:
    if n <= 1:
        return [units]
    size = max(1, len(units) // n)
    return [units[i : i + size] for i in range(0, len(units), size)]


async def _ddmin(units: list[bytes], joiner: bytes, probe: _Probe) -> list[bytes]:
    """Classic ddmin over a list of units, joined by ``joiner``."""
    n = 2
    current = list(units)

    while len(current) >= 2:
        if probe.exhausted:
            break
        chunks = _split(current, n)
        reduced = False

        # Try each chunk alone.
        for chunk in chunks:
            if probe.exhausted:
                break
            if len(chunk) == len(current):
                continue
            if await probe.holds(joiner.join(chunk)):
                current, n, reduced = chunk, 2, True
                break
        if reduced:
            continue

        # Try the complement of each chunk.
        for i in range(len(chunks)):
            if probe.exhausted:
                break
            complement = [u for j, c in enumerate(chunks) if j != i for u in c]
            if not complement or len(complement) == len(current):
                continue
            if await probe.holds(joiner.join(complement)):
                current, n, reduced = complement, max(n - 1, 2), True
                break
        if reduced:
            continue

        if n >= len(current):
            break
        n = min(len(current), n * 2)

    return current


async def minimize(
    endpoints: list[WitnessEndpoint],
    payload: bytes,
    signature: str,
    finding_class: FindingClass,
    canary_name: str,
    canary_value: str,
    transport: TransportConfig | None = None,
    reportable: tuple[FindingClass, ...] = DEFAULT_REPORTABLE,
    parsers: dict[str, str] | None = None,
    class_only: bool = False,
    byte_pass: bool = True,
    max_probes: int = 600,
    max_seconds: float = 60.0,
    probe_timeout: float = 0.4,
) -> MinimizeResult:
    """Shrink ``payload`` while the fleet keeps disagreeing the same way."""
    # Minimization runs with a much tighter read timeout than a campaign does.
    #
    # A reduced body is frequently truncated, a truncated body is exactly what
    # makes a parser sit waiting for the rest of it, and the wait dominates
    # everything else: a healthy fleet probe is ~14 ms, so at the campaign's
    # 5-second timeout a few hundred probes take the better part of an hour. At
    # 1 second the first attempt managed 84 probes in 60 s -- still timeout-bound.
    #
    # 0.4 s is ~30x the healthy response time, which is ample headroom for a
    # witness that is merely slow, while treating one that is actually waiting
    # for more bytes as the changed behaviour it is. A hang still changes the
    # verdict vector and therefore the signature, so the reduction is rejected
    # correctly -- this only decides how long that costs. Raise it if a witness
    # is genuinely slow under load and reductions are being rejected wrongly.
    probe_transport = TransportConfig(
        connect_timeout=min(probe_timeout, (transport or TransportConfig()).connect_timeout),
        read_timeout=probe_timeout,
    )

    probe = _Probe(
        endpoints, signature, finding_class, canary_name, canary_value,
        probe_transport, reportable, parsers, class_only,
        budget=max_probes, deadline=time.monotonic() + max_seconds,
    )
    result = MinimizeResult(original=payload, minimized=payload, signature=signature)

    # Guard: if the original does not itself reproduce, minimizing it is
    # meaningless -- every reduction would "hold" the invariant vacuously.
    if not await probe.holds(payload):
        result.held_invariant = False
        result.notes.append(
            "the original input did not reproduce its own signature, so there "
            "was nothing to minimize. Re-check it with `chimera replay` -- a "
            "finding that does not reproduce is load or timing, not a parser."
        )
        result.probes = probe.count
        return result

    # Pass 1: whole lines. HTTP is line-structured, so a header or a part is
    # usually removable as a unit and this converges fast.
    lines = payload.split(b"\r\n")
    if len(lines) > 1:
        kept = await _ddmin(lines, b"\r\n", probe)
        candidate = b"\r\n".join(kept)
        if candidate and await probe.holds(candidate):
            result.minimized = candidate
            result.notes.append(
                f"line pass: {len(lines)} -> {len(kept)} lines"
            )

    # Pass 2: individual bytes over what survived. Budgeted: the line pass has
    # usually done most of the work, and the byte pass is the quadratic one.
    if byte_pass and not probe.exhausted:
        units = [bytes([b]) for b in result.minimized]
        kept = await _ddmin(units, b"", probe)
        candidate = b"".join(kept)
        if candidate and await probe.holds(candidate):
            result.notes.append(
                f"byte pass: {len(units)} -> {len(kept)} bytes"
            )
            result.minimized = candidate

    result.probes = probe.count
    if probe.exhausted:
        result.notes.append(
            f"stopped at the budget ({probe.count}/{max_probes} probes, "
            f"{max_seconds:.0f}s wall clock); the result is a valid reduction "
            "but not necessarily 1-minimal"
        )
    return result


def minimize_sync(*args, **kwargs) -> MinimizeResult:
    return asyncio.run(minimize(*args, **kwargs))
