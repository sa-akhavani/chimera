"""Per-witness verdicts.

The plan's success criterion is precise: *if the framework is able to parse the
first field and value from the fuzzer, that is a successful case*. So the
grammar plants a canary field, and the verdict for one witness is a judgement
about what that witness's parser did with it.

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


CANARY_TOKEN = "\u00a7"
"""Stands in for the canary inside a canonicalised field, so that one root
cause does not mint a new signature every time a mutation dents the canary."""

MAX_CANARY_EDITS = 2


def _edit_distance_within(a: str, b: str, limit: int) -> int | None:
    """Levenshtein distance, or None once it is certain to exceed ``limit``."""
    if abs(len(a) - len(b)) > limit:
        return None
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(
                previous[j - 1] if ca == cb
                else 1 + min(previous[j - 1], previous[j], current[j - 1])
            )
        if min(current) > limit:
            return None
        previous = current
    return previous[-1] if previous[-1] <= limit else None


def _best_window(
    haystack: str, needle: str, limit: int, avoid: str | None = None
) -> str | None:
    """The substring of ``haystack`` closest to ``needle``, within ``limit``.

    ``avoid`` is the *other* canary token. Without it this mis-fires: the name
    ``chimera_f1`` and the value ``chimera_v1`` differ by one byte, so hunting
    the dented name in a payload that still contains the pristine value finds
    the value first and canonicalises the wrong thing. Measured, not
    hypothesised -- it put ``planted=('chimera_v1', 'chimera_v1')`` on a real
    fleet run.

    Ties are broken first against windows holding a byte no parser puts inside
    a field name -- a quote, semicolon, equals, CR or LF -- because the
    equal-length candidate for a deleted byte is otherwise the window that ate
    the opening quote, and that window matches nothing any witness reported.
    Then towards the window whose length matches the needle.

    This is a heuristic over an adversarial input space and it will not always
    find the dent. Failing to find one is the safe direction: canonicalisation
    falls back to the configured canary, and the worst case is the signature
    fragmentation this was built to reduce, not a wrong merge.
    """
    if not needle or not haystack:
        return None
    if needle in haystack:
        return needle
    best: tuple[tuple[int, int, int], str] | None = None  # (rank, window)
    for width in range(max(1, len(needle) - limit), len(needle) + limit + 1):
        for start in range(0, len(haystack) - width + 1):
            window = haystack[start : start + width]
            if avoid is not None and window == avoid:
                continue
            distance = _edit_distance_within(window, needle, limit)
            if distance is None:
                continue
            delimiters = sum(window.count(c) for c in '";=\r\n')
            rank = (distance, delimiters, abs(width - len(needle)))
            if best is None or rank < best[0]:
                best = (rank, window)
    return best[1] if best else None


def planted_canary(
    payload: bytes, canary_name: str, canary_value: str, limit: int = MAX_CANARY_EDITS
) -> tuple[str, str]:
    """What the canary actually looked like on the wire, after mutation.

    The canary shares a grammar node with the delimiters the mutator aims at,
    so a campaign routinely sends ``name="himera_f1"`` where it planted
    ``chimera_f1``. Every witness then reports the dented form, and those bytes
    used to land in the finding signature -- one root cause minting a fresh
    "distinct finding" for each way the canary happened to get dented. Six
    signatures were measured for a single, identical 14/20 split.

    Resolving the dent **once, against the bytes that were sent**, is what
    makes the de-duplication safe. The tempting shortcut -- fuzzy-matching the
    canary separately in each witness's answer -- would also silently merge a
    parser that truncates the field name by one byte with one that does not,
    and that is a finding, not noise. Here the fuzzy search runs on the
    payload, and each witness is then matched exactly against the result.
    """
    text = payload.decode("latin-1")
    return (
        _best_window(text, canary_name, limit, avoid=canary_value) or canary_name,
        _best_window(text, canary_value, limit, avoid=canary_name) or canary_value,
    )


def canonicalise(observed: str, expected: str, planted: str | None = None) -> str:
    """Replace the canary in ``observed`` with a stable token.

    ``expected`` is the configured canary; ``planted`` is what survived onto
    the wire, from :func:`planted_canary`. Both are replaced, longest first, so
    a dent costs no signature. Matching is exact -- anything else is left
    alone, because a parser reporting a genuinely different field name
    (``shadow``, ``filename``, a byte-truncated name) is making a different
    claim and must keep its own signature.
    """
    if not observed:
        return observed
    for token in sorted({t for t in (expected, planted) if t}, key=len, reverse=True):
        observed = observed.replace(token, CANARY_TOKEN)
    return observed


@dataclass
class WitnessVerdict:
    witness: str
    verdict: Verdict
    edge: str = "direct"
    """Which edge this observation came through. The same witness behind two
    edges yields two verdicts, and they are allowed to differ -- that
    difference is the edge's effect, and it is a finding in its own right."""

    first_field: tuple[str, str] | None = None
    field_count: int = 0
    parse_error: str | None = None
    status_code: int | None = None
    elapsed_ms: float = 0.0
    canon_field: tuple[str, str] | None = None
    """``first_field`` with the canary replaced by a stable token. Set by
    ``judge``; ``first_field`` keeps the bytes actually observed, which is what
    a bug report has to quote."""

    canary_intact: bool = True
    """False when the canary reached this witness dented -- the mutation landed
    on the canary's own bytes. Kept out of ``key`` so it cannot split a
    signature; reported as a note so triage can prefer pristine evidence."""

    def key(self) -> str:
        """Equivalence key for clustering.

        Built from the canonicalised field, so two witnesses that disagree about
        content still get different keys, while the same disagreement reached
        with a dented canary gets the same one.
        """
        field = self.canon_field or self.first_field
        if field is None:
            return self.verdict.value
        name, value = field
        return f"{self.verdict.value}|{name}={value}"


def judge(
    response: Response,
    canary_name: str,
    canary_value: str,
    planted: tuple[str, str] | None = None,
) -> WitnessVerdict:
    """Turn one witness's response into a verdict.

    ``planted`` is the canary as it actually appeared in the payload, from
    :func:`planted_canary`. It affects only canonicalisation -- scoring is
    always against the configured canary, because a parser faithfully
    returning a dented name has not recovered what the campaign planted.
    """
    base = {
        "witness": response.witness,
        "edge": response.edge,
        "status_code": response.status_code,
        "elapsed_ms": response.elapsed_ms,
    }

    if response.delivery is Delivery.REFUSED:
        return WitnessVerdict(verdict=Verdict.DOWN, parse_error=response.error, **base)
    if response.delivery is Delivery.TIMEOUT:
        return WitnessVerdict(verdict=Verdict.HANG, parse_error=response.error, **base)
    if response.delivery in (Delivery.EMPTY, Delivery.RESET):
        return WitnessVerdict(verdict=Verdict.NO_RESPONSE, parse_error=response.error, **base)
    if response.delivery is Delivery.NON_JSON or response.report is None:
        return WitnessVerdict(verdict=Verdict.REJECT_SERVER, **base)

    report = response.report
    if report.get("parse_error"):
        return WitnessVerdict(
            verdict=Verdict.REJECT_APP,
            parse_error=str(report["parse_error"])[:400],
            field_count=0,
            **base,
        )

    fields = report.get("fields") or []
    if not fields:
        return WitnessVerdict(verdict=Verdict.ACCEPT_EMPTY, field_count=0, **base)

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

    return WitnessVerdict(
        verdict=verdict,
        first_field=observed,
        canon_field=(
            canonicalise(name, canary_name, planted[0] if planted else None),
            canonicalise(value, canary_value, planted[1] if planted else None),
        ),
        canary_intact=bool(planted is None or planted == (canary_name, canary_value)),
        field_count=len(fields),
        **base,
    )
