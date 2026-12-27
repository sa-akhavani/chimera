"""Late-bound placeholders.

``_HOST_``, ``_URI_``, ``_REQUEST_ID_`` and ``_CONTENT_LENGTH_`` carry the
names the interoperable config format uses, so a grammar written against that
format renders correctly here. The rest are Chimera's own, for what the
body-parsing oracle and the edge layer need.

Order matters. ``_CONTENT_LENGTH_`` and ``_BOUNDARY_`` depend on the final body
bytes, so they resolve *after* mutation -- otherwise every mutation that touches
the body would be masked by a Content-Length that silently corrects itself.
Whether Content-Length is corrected at all is a campaign knob, not a constant:
an honest length isolates body-parser behaviour, a stale one is how you reach
the framing bugs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

PLACEHOLDER_RE = re.compile(rb"_[A-Z0-9_]+_")

# Resolved before mutation: stable identity of the request.
#
# _LT_ and _GT_ escape literal angle brackets. They exist because an XML tag
# and a grammar nonterminal are spelled identically -- `<form>` is both -- so a
# grammar that wrote XML directly would have every tag read as a reference to an
# undefined rule. Escaping keeps the undefined-symbol check intact, which is
# worth more than the readability: a dangling nonterminal is a real grammar bug
# and the brain produces them. Resolved early, so mutation edits real brackets.
EARLY = (
    "_HOST_",
    "_URI_",
    "_REQUEST_ID_",
    "_CANARY_NAME_",
    "_CANARY_VALUE_",
    # Escaped forms of the canary, derived from it rather than written out.
    # A grammar that asks "does this parser decode the key before matching it?"
    # needs the canary's first character escaped -- %63himera_f1 for urlencoded,
    # \u0063himera_f1 for JSON, &#99;himera_v1 for XML. Writing those literally
    # ties the pack to one canary: change canary_name and the alternative emits
    # a field that encodes nothing in particular, silently turning a deliberate
    # decoder test into noise. Deriving them keeps the test meaningful for any
    # configured canary.
    "_CANARY_NAME_PCT_",
    "_CANARY_NAME_JSONESC_",
    "_CANARY_NAME_XMLREF_",
    "_CANARY_VALUE_PCT_",
    "_CANARY_VALUE_JSONESC_",
    "_CANARY_VALUE_XMLREF_",
    "_BOUNDARY_",
    "_LT_",
    "_GT_",
)
# Resolved after mutation: derived from the final bytes.
LATE = ("_CONTENT_LENGTH_", "_BODY_LENGTH_")


class LengthPolicy(str, Enum):
    """What ``_CONTENT_LENGTH_`` becomes once the body is final."""

    HONEST = "honest"
    """Exact byte count of the body. Isolates body-parser behaviour."""

    FROZEN = "frozen"
    """The length computed before mutation. Mutations desynchronise framing."""

    ABSENT = "absent"
    """Render as empty, leaving the header valueless."""


def _pct_first(text: str) -> bytes:
    """First byte percent-encoded, the rest literal: 'chimera_f1' -> '%63himera_f1'.

    A parser that percent-decodes the key before matching reports the canary; one
    that does not reports the literal escape. Both accept, and they disagree.
    """
    if not text:
        return b""
    raw = text.encode("latin-1", errors="replace")
    return f"%{raw[0]:02X}".encode() + raw[1:]


def _json_first(text: str) -> bytes:
    r"""First character as a \u escape: 'chimera_f1' -> '\u0063himera_f1'.

    RFC 8259 requires a decoder to accept this as equivalent, so a parser that
    compares raw bytes rather than decoded strings will not match it.
    """
    if not text:
        return b""
    return f"\\u{ord(text[0]):04x}".encode() + text[1:].encode(
        "latin-1", errors="replace"
    )


def _xmlref_first(text: str) -> bytes:
    """First character as a numeric character reference: 'c' -> '&#99;'."""
    if not text:
        return b""
    return f"&#{ord(text[0])};".encode() + text[1:].encode(
        "latin-1", errors="replace"
    )


@dataclass
class PlaceholderContext:
    host: str = "localhost"
    uri: str = "/"
    request_id: str = "0"
    canary_name: str = "chimera_f1"
    canary_value: str = "chimera_v1"
    boundary: str = "chimeraBOUNDARY"
    length_policy: LengthPolicy = LengthPolicy.HONEST

    def early_map(self) -> dict[bytes, bytes]:
        # Order matters twice over.
        #
        # The derived escapes come before the plain canary tokens: substitution
        # is a sequence of replaces, and `_CANARY_NAME_PCT_` contains
        # `_CANARY_NAME_` as a prefix, so resolving the plain one first would
        # leave a `<value>PCT_` tail behind.
        #
        # The canary tokens come before the bracket escapes, so
        # `_LT__CANARY_NAME__GT_` becomes `<chimera_f1>` rather than leaving a
        # half-substituted token.
        return {
            b"_CANARY_NAME_PCT_": _pct_first(self.canary_name),
            b"_CANARY_NAME_JSONESC_": _json_first(self.canary_name),
            b"_CANARY_NAME_XMLREF_": _xmlref_first(self.canary_name),
            b"_CANARY_VALUE_PCT_": _pct_first(self.canary_value),
            b"_CANARY_VALUE_JSONESC_": _json_first(self.canary_value),
            b"_CANARY_VALUE_XMLREF_": _xmlref_first(self.canary_value),
            b"_CANARY_NAME_": self.canary_name.encode(),
            b"_CANARY_VALUE_": self.canary_value.encode(),
            b"_HOST_": self.host.encode(),
            b"_URI_": self.uri.encode(),
            b"_REQUEST_ID_": self.request_id.encode(),
            b"_BOUNDARY_": self.boundary.encode(),
            b"_LT_": b"<",
            b"_GT_": b">",
        }


def substitute_early(data: bytes, ctx: PlaceholderContext) -> bytes:
    for key, value in ctx.early_map().items():
        data = data.replace(key, value)
    return data


def split_head_body(data: bytes) -> tuple[bytes, bytes, bytes]:
    """Split a raw request into (head, separator, body).

    Deliberately naive: the first CRLFCRLF, falling back to LFLF. A mutation
    that destroys the separator *should* leave the body empty here -- that is
    the condition we want to observe, not repair.
    """
    for sep in (b"\r\n\r\n", b"\n\n"):
        idx = data.find(sep)
        if idx != -1:
            return data[:idx], sep, data[idx + len(sep) :]
    return data, b"", b""


def substitute_late(data: bytes, ctx: PlaceholderContext, frozen_length: int | None = None) -> bytes:
    """Resolve body-derived placeholders against the post-mutation bytes."""
    head, sep, body = split_head_body(data)

    if ctx.length_policy is LengthPolicy.ABSENT:
        value = b""
    elif ctx.length_policy is LengthPolicy.FROZEN and frozen_length is not None:
        value = str(frozen_length).encode()
    else:
        value = str(len(body)).encode()

    head = head.replace(b"_CONTENT_LENGTH_", value)
    head = head.replace(b"_BODY_LENGTH_", str(len(body)).encode())
    # A placeholder may also sit in the body (e.g. a nested multipart part).
    body = body.replace(b"_CONTENT_LENGTH_", value)
    body = body.replace(b"_BODY_LENGTH_", str(len(body)).encode())
    return head + sep + body


def unresolved(data: bytes) -> list[bytes]:
    """Placeholder-looking tokens still present. Guards against typos.

    A grammar that writes ``_CONTENT_LEN_`` instead of ``_CONTENT_LENGTH_``
    otherwise ships that literal to 20 servers and quietly skews a whole run.
    """
    known = set(EARLY) | set(LATE)
    found = []
    for match in PLACEHOLDER_RE.findall(data):
        if match.decode("latin-1") not in known:
            found.append(match)
    return found
