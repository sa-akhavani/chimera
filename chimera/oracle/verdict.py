"""Per-target verdicts.

The plan's success criterion is precise: *if the framework is able to parse the
first field and value from the fuzzer, that is a successful case*. So the
grammar plants a canary field, and the verdict for one target is a judgement
about what that target's parser did with it.

The taxonomy matters more than it looks. Collapsing "rejected the request" and
"accepted it but produced a different field" into one "failure" bucket throws
away the single most dangerous class of finding: two servers that both accept a
request and disagree about what it contains.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ..transport.raw import Delivery, Response


class Verdict(str, Enum):
    ACCEPT_CANARY = "accept_canary"
    """Parsed, and the first field is exactly the canary. The success case."""

    ACCEPT_RENAMED = "accept_renamed"
    """Parsed a first field, but under a different name. The parser disagreed
    about where the field name begins or ends."""

    ACCEPT_MANGLED = "accept_mangled"
    """First field has the canary name but a different value -- truncated,
    padded, or decoded differently."""

    ACCEPT_REORDERED = "accept_reordered"
    """Canary is present, but not first. Part ordering differs."""

    ACCEPT_EMPTY = "accept_empty"
    """Parser ran clean and found no fields at all."""

    REJECT_APP = "reject_app"
    """Framework's parser raised. It saw the body and refused it."""

    REJECT_SERVER = "reject_server"
    """The HTTP layer answered without reaching the handler."""

    NO_RESPONSE = "no_response"
    """Accepted the connection, said nothing."""

    HANG = "hang"
    """Never finished. Usually a parser waiting on bytes that will not come."""

    DOWN = "down"
    """Nothing listening -- infrastructure, not a result."""

    @property
    def accepted(self) -> bool:
        return self.value.startswith("accept")

    @property
    def is_success(self) -> bool:
        """'Success' in the plan's sense: the canary came back intact."""
        return self is Verdict.ACCEPT_CANARY

    @property
    def is_usable(self) -> bool:
        """False for results that say more about the harness than the parser."""
        return self is not Verdict.DOWN


@dataclass
class TargetVerdict:
    target: str
    verdict: Verdict
    first_field: tuple[str, str] | None = None
    field_count: int = 0
    parse_error: str | None = None
    status_code: int | None = None
    elapsed_ms: float = 0.0

    def key(self) -> str:
        """Equivalence key for clustering. Includes the observed first field,
        so two targets that both accept but differ on content do not collapse."""
        if self.first_field is None:
            return self.verdict.value
        name, value = self.first_field
        return f"{self.verdict.value}|{name}={value}"


def judge(
    response: Response,
    canary_name: str,
    canary_value: str,
) -> TargetVerdict:
    """Turn one target's response into a verdict."""
    base = {
        "target": response.target,
        "status_code": response.status_code,
        "elapsed_ms": response.elapsed_ms,
    }

    if response.delivery is Delivery.REFUSED:
        return TargetVerdict(verdict=Verdict.DOWN, parse_error=response.error, **base)
    if response.delivery is Delivery.TIMEOUT:
        return TargetVerdict(verdict=Verdict.HANG, parse_error=response.error, **base)
    if response.delivery in (Delivery.EMPTY, Delivery.RESET):
        return TargetVerdict(verdict=Verdict.NO_RESPONSE, parse_error=response.error, **base)
    if response.delivery is Delivery.NON_JSON or response.report is None:
        return TargetVerdict(verdict=Verdict.REJECT_SERVER, **base)

    report = response.report
    if report.get("parse_error"):
        return TargetVerdict(
            verdict=Verdict.REJECT_APP,
            parse_error=str(report["parse_error"])[:400],
            field_count=0,
            **base,
        )

    fields = report.get("fields") or []
    if not fields:
        return TargetVerdict(verdict=Verdict.ACCEPT_EMPTY, field_count=0, **base)

    first = fields[0] or {}
    name = str(first.get("name", ""))
    value = str(first.get("value", ""))
    observed = (name, value)

    if name == canary_name and value == canary_value:
        verdict = Verdict.ACCEPT_CANARY
    elif name == canary_name:
        verdict = Verdict.ACCEPT_MANGLED
    elif any(
        str(f.get("name", "")) == canary_name and str(f.get("value", "")) == canary_value
        for f in fields
    ):
        verdict = Verdict.ACCEPT_REORDERED
    else:
        verdict = Verdict.ACCEPT_RENAMED

    return TargetVerdict(
        verdict=verdict,
        first_field=observed,
        field_count=len(fields),
        **base,
    )
