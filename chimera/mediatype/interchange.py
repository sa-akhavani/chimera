"""Content-Type interchangeability: hold the body, vary what it is declared to be.

The companion to method interchange, and the sharper of the two. A method swap
asks whether a request carries a body at all. A media-type swap asks something
more specific: **when the declared type and the actual body disagree, which one
does the implementation believe?**

That question has no single right answer in the specifications, which is why
implementations differ. RFC 9110 §8.3 says a recipient that receives no
Content-Type "MAY assume a media type of application/octet-stream, or examine
the content to determine its type" -- examining the content is explicitly
permitted. For a *present but wrong* type the text says the sender SHOULD
declare correctly and leaves the recipient's recourse open. So a framework that
sniffs is not broken and one that trusts the header is not broken, and two
tiers of one stack disagreeing about which to do is a real gap.

Where the variants come from
----------------------------
Not from a list written here. Each grammar pack declares a ``<content-type>``
rule carrying its own RFC provenance -- ``multipart/form-data`` with its
parameter shapes in ``multipart-core``, the charset conflict of RFC 3023 versus
RFC 7303 in ``xml-core``, and so on. ``declared_types`` renders that symbol
from each loaded pack and collects the distinct results.

That matters for more than tidiness. A frozen constant would describe the
media-type space as it was understood on the day it was typed; rendering from
the packs means the corpus grows whenever the brain adds a rule, every variant
keeps the citation of the rule that produced it, and a variant can never claim
a provenance it does not have.

Beyond substitution there are three structural operations on the header, which
are not values at all and so cannot come from a grammar of values: removing it,
duplicating it, and copying a type from one body format onto another.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..grammar.placeholders import PlaceholderContext
from ..grammar.spec import GrammarPack
from ..grammar.tree import InputTree

HEADER_RE = re.compile(rb"(?im)^(content-type)([ \t]*:[ \t]*)(.*?)\r?$")

ABSENT = "<absent>"
"""Label for the no-Content-Type variant. RFC 9110 §8.3 permits a recipient to
sniff in this case, so disagreement here is sanctioned rather than a bug -- but
it still means two tiers can hold different data."""


@dataclass(frozen=True)
class DeclaredType:
    """One media-type value, and the grammar rule it came from."""

    value: str
    pack: str = ""
    rfc: str = ""
    section: str = ""

    @property
    def citation(self) -> str:
        if not self.rfc:
            return self.pack or "derived"
        return f"RFC {self.rfc} §{self.section}" if self.section else f"RFC {self.rfc}"


@dataclass
class ContentTypeVariant:
    declared: str
    kind: str
    payload: bytes
    source: DeclaredType | None = None
    notes: str = ""

    @property
    def label(self) -> str:
        shown = self.declared if len(self.declared) <= 44 else self.declared[:41] + "..."
        return f"{self.kind}:{shown}"


# ---- header surgery -------------------------------------------------------
#
# Byte-exact: only the field value changes, so a difference between two
# variants cannot come from anything else in the request. The body, the
# framing, Content-Length and every other header stay as they were -- including
# when that leaves the request self-contradictory, which is the point.


def bare_type(value: str) -> str:
    """The type/subtype alone, lowercased, with parameters stripped.

    Used to tell two different questions apart. A variant that keeps the bare
    type and mangles a parameter asks whether the parser tolerates malformed
    parameters; a variant that changes the bare type asks whether it believes
    the declaration at all. Reporting both as "the witness sniffed the content"
    would be wrong about the first.
    """
    return value.split(";")[0].strip().lower()


def current_content_type(payload: bytes) -> str | None:
    match = HEADER_RE.search(payload)
    return match.group(3).decode("latin-1") if match else None


def swap_content_type(payload: bytes, value: str) -> bytes | None:
    """Replace the Content-Type value, leaving every other byte alone.

    Returns None when the request has no Content-Type header: inserting one
    would add a header the campaign never derived, and a fabricated request is
    not evidence about anything.
    """
    match = HEADER_RE.search(payload)
    if match is None:
        return None
    start, end = match.span(3)
    return payload[:start] + value.encode("latin-1", "replace") + payload[end:]


def drop_content_type(payload: bytes) -> bytes | None:
    """Remove the Content-Type header line entirely."""
    match = HEADER_RE.search(payload)
    if match is None:
        return None
    line_start = payload.rfind(b"\n", 0, match.start()) + 1
    line_end = payload.find(b"\n", match.end())
    if line_end == -1:
        return None
    return payload[:line_start] + payload[line_end + 1 :]


def duplicate_content_type(payload: bytes, second: str) -> bytes | None:
    """Add a second Content-Type header after the first.

    Two Content-Type headers make the message invalid -- RFC 9110 §5.3 allows
    repetition only for list-valued fields, and Content-Type is singleton -- so
    every implementation is free to take the first, take the last, join them,
    or refuse. All four happen.
    """
    match = HEADER_RE.search(payload)
    if match is None:
        return None
    line_end = payload.find(b"\n", match.end())
    if line_end == -1:
        return None
    insert = b"Content-Type: " + second.encode("latin-1", "replace") + b"\r\n"
    return payload[: line_end + 1] + insert + payload[line_end + 1 :]


def copy_content_type(payload: bytes, donor: bytes) -> bytes | None:
    """Declare this body as whatever ``donor`` declared itself to be.

    The cross-format case: a multipart body under the JSON pack's own declared
    type, taken from a request that pack really produced rather than from a
    string typed here.
    """
    value = current_content_type(donor)
    return swap_content_type(payload, value) if value else None


# ---- where the values come from -------------------------------------------


def declared_types(
    packs: dict[str, GrammarPack],
    samples: int = 24,
    symbol: str = "<content-type>",
    canary_name: str = "chimera_f1",
    canary_value: str = "chimera_v1",
) -> list[DeclaredType]:
    """Render ``symbol`` from each pack and collect the distinct values.

    ``samples`` derivations per pack. The alternatives are probability
    weighted, so a rule marked ``opt(prob=0.7)`` dominates and the rarer ones
    need several draws to appear; 24 reaches every alternative in the shipped
    packs. Raising it costs nothing but time -- derivation is free and offline.
    """
    out: dict[str, DeclaredType] = {}
    for pack_name, pack in packs.items():
        rule = pack.rules.get(symbol)
        if rule is None:
            continue
        for seed in range(samples):
            context = PlaceholderContext(
                request_id=str(seed),
                canary_name=canary_name,
                canary_value=canary_value,
            )
            sub = GrammarPack(
                name=pack.name,
                start_symbol=symbol,
                rules=pack.rules,
                policy=pack.policy,
                provenance=pack.provenance,
            )
            try:
                value = InputTree.derive(sub, seed, context).render().decode("latin-1")
            except Exception:  # a pack whose rule needs a wider context
                continue
            value = value.strip("\r\n")
            if value and value not in out:
                out[value] = DeclaredType(
                    value=value,
                    pack=pack_name,
                    rfc=rule.rfc or "",
                    section=rule.section or "",
                )
    return sorted(out.values(), key=lambda d: (d.pack, d.value))


# ---- the variant set ------------------------------------------------------


@dataclass
class VariantPlan:
    include_absent: bool = True
    include_duplicate: bool = True
    exclude_current: bool = True
    extra: list[DeclaredType] = field(default_factory=list)


def variants(
    payload: bytes,
    types: list[DeclaredType],
    plan: VariantPlan | None = None,
) -> list[ContentTypeVariant]:
    """Every media-type variant of one request.

    One ``declared`` variant per distinct value, plus the structural ones. The
    request's own current type is dropped by default, since it is the baseline
    the matrix is read against rather than a column in it.
    """
    plan = plan or VariantPlan()
    current = current_content_type(payload)
    out: list[ContentTypeVariant] = []

    for declared in list(types) + list(plan.extra):
        if plan.exclude_current and current is not None and declared.value == current:
            continue
        swapped = swap_content_type(payload, declared.value)
        if swapped is not None:
            out.append(
                ContentTypeVariant(
                    declared=declared.value,
                    kind="declared",
                    payload=swapped,
                    source=declared,
                    notes=declared.citation,
                )
            )

    if plan.include_absent:
        dropped = drop_content_type(payload)
        if dropped is not None:
            out.append(
                ContentTypeVariant(
                    declared=ABSENT,
                    kind="absent",
                    payload=dropped,
                    notes="RFC 9110 §8.3 permits sniffing when the type is absent",
                )
            )

    if plan.include_duplicate and current is not None:
        for declared in list(types) + list(plan.extra):
            if declared.value == current:
                continue
            doubled = duplicate_content_type(payload, declared.value)
            if doubled is not None:
                out.append(
                    ContentTypeVariant(
                        declared=f"{current} + {declared.value}",
                        kind="duplicate",
                        payload=doubled,
                        source=declared,
                        notes="singleton field repeated; RFC 9110 §5.3",
                    )
                )
            break  # one duplicate probe is enough to see first-vs-last
    return out
