"""HTTP method interchangeability.

Plan item 5. Take a request that a witness parsed, then replay the *identical
bytes* with only the method token swapped, and see who still parses a body.

This is its own campaign mode, not a mutation operator, because the question is
comparative: not "does this request parse" but "does the set of methods that
carry a body differ across implementations". RFC 9110 leaves that latitude open
-- a body on GET is not forbidden, just undefined in effect -- so every stack
resolves it differently, and a proxy and an origin resolving it differently is
exactly the gap a request smuggle lives in.

Beyond the registered methods, the variant list covers the lexical edges:
lowercase (methods are case-sensitive per RFC 9110 §9.1, so ``get`` must not be
treated as ``GET``), padded, over-long, and tokens carrying separator bytes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..interchange import InterchangeMatrix, abbrev

REGISTERED = (
    b"GET",
    b"HEAD",
    b"POST",
    b"PUT",
    b"DELETE",
    b"CONNECT",
    b"OPTIONS",
    b"TRACE",
    b"PATCH",
)

EXTENSION = (
    b"PROPFIND",
    b"REPORT",
    b"LOCK",
    b"QUERY",
    b"SEARCH",
)

# Tokens that are not methods but sit on the lexical boundary. A witness that
# treats any of these as a known method has a normalisation bug.
LEXICAL_EDGE = (
    b"get",
    b"Get",
    b"gEt",
    b"POSTX",
    b"POST ",
    b" POST",
    b"PO ST",
    b"POST\t",
    b"POST\x00",
    b"P0ST",
    b"\x16POST",
    b"POST;",
    b"POST,GET",
    b"*",
    b"",
    b"A" * 256,
)

REQUEST_LINE_RE = re.compile(rb"^(?P<method>[^\r\n ]*)(?P<rest>[ ].*)$", re.DOTALL)


@dataclass
class MethodVariant:
    method: bytes
    kind: str
    payload: bytes

    @property
    def label(self) -> str:
        shown = self.method.decode("latin-1", errors="backslashreplace")
        if len(shown) > 24:
            shown = shown[:21] + "..."
        return f"{self.kind}:{shown or '<empty>'}"


def swap_method(payload: bytes, method: bytes) -> bytes | None:
    """Replace the method token in the first line, leaving every other byte alone.

    Returns None when there is no recognisable request line -- a mutated input
    whose first line has already lost its structure cannot be method-swapped
    meaningfully, and silently "repairing" it would fabricate a result.
    """
    eol = payload.find(b"\r\n")
    if eol == -1:
        eol = payload.find(b"\n")
        if eol == -1:
            return None
    line, rest = payload[:eol], payload[eol:]
    match = REQUEST_LINE_RE.match(line)
    if not match:
        return None
    return method + match.group("rest") + rest


def variants(
    payload: bytes,
    include_extension: bool = True,
    include_edges: bool = True,
    exclude: bytes | None = None,
) -> list[MethodVariant]:
    """Every method variant of one request.

    ``exclude`` drops the method the request already used, so a matrix does not
    carry a redundant column identical to the baseline.
    """
    out: list[MethodVariant] = []
    groups: list[tuple[str, tuple[bytes, ...]]] = [("registered", REGISTERED)]
    if include_extension:
        groups.append(("extension", EXTENSION))
    if include_edges:
        groups.append(("edge", LEXICAL_EDGE))

    for kind, methods in groups:
        for method in methods:
            if exclude is not None and method == exclude:
                continue
            swapped = swap_method(payload, method)
            if swapped is not None:
                out.append(MethodVariant(method=method, kind=kind, payload=swapped))
    return out


def current_method(payload: bytes) -> bytes | None:
    eol = payload.find(b"\r\n")
    if eol == -1:
        eol = payload.find(b"\n")
        if eol == -1:
            return None
    match = REQUEST_LINE_RE.match(payload[:eol])
    return match.group("method") if match else None


__all__ = [
    "EXTENSION",
    "LEXICAL_EDGE",
    "REGISTERED",
    "InterchangeMatrix",
    "MethodVariant",
    "abbrev",
    "current_method",
    "swap_method",
    "variants",
]
