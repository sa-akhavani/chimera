"""Late-bound placeholders.

T-Reqs substitutes ``_HOST_``, ``_URI_``, ``_REQUEST_ID_`` and
``_CONTENT_LENGTH_`` as it renders. Chimera keeps those and adds the ones the
body-parsing oracle needs.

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
EARLY = ("_HOST_", "_URI_", "_REQUEST_ID_", "_CANARY_NAME_", "_CANARY_VALUE_", "_BOUNDARY_")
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
        return {
            b"_HOST_": self.host.encode(),
            b"_URI_": self.uri.encode(),
            b"_REQUEST_ID_": self.request_id.encode(),
            b"_CANARY_NAME_": self.canary_name.encode(),
            b"_CANARY_VALUE_": self.canary_value.encode(),
            b"_BOUNDARY_": self.boundary.encode(),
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
