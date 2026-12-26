"""HTTP method interchangeability.

Plan item 5. Take a request that a target parsed, then replay the *identical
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
from dataclasses import dataclass, field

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

# Tokens that are not methods but sit on the lexical boundary. A target that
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


@dataclass
class InterchangeMatrix:
    """target x method -> verdict, plus the rows worth reading."""

    base_input_id: str
    verdicts: dict[str, dict[str, str]] = field(default_factory=dict)

    def record(self, method_label: str, target: str, verdict: str) -> None:
        self.verdicts.setdefault(method_label, {})[target] = verdict

    def methods(self) -> list[str]:
        return sorted(self.verdicts)

    def targets(self) -> list[str]:
        seen: set[str] = set()
        for row in self.verdicts.values():
            seen.update(row)
        return sorted(seen)

    def body_carrying(self) -> dict[str, list[str]]:
        """Which targets parsed a body, per method."""
        return {
            method: sorted(t for t, v in row.items() if v.startswith("accept"))
            for method, row in self.verdicts.items()
        }

    def disagreements(self) -> list[tuple[str, list[str], list[str]]]:
        """Methods where the fleet splits on whether a body is carried.

        Each entry is (method, parsed, refused). These are the rows that matter:
        a method every target handles the same way tells you nothing.
        """
        out = []
        for method, row in sorted(self.verdicts.items()):
            accept = sorted(t for t, v in row.items() if v.startswith("accept"))
            refuse = sorted(
                t for t, v in row.items() if v.startswith("reject") or v == "no_response"
            )
            if accept and refuse:
                out.append((method, accept, refuse))
        return out

    def render_table(self, max_width: int = 18) -> str:
        targets = self.targets()
        if not targets:
            return "(no results)"
        head = "method".ljust(max_width) + " | " + " ".join(t[:6].ljust(6) for t in targets)
        lines = [head, "-" * len(head)]
        for method in self.methods():
            row = self.verdicts[method]
            cells = " ".join(_abbrev(row.get(t, "")).ljust(6) for t in targets)
            lines.append(method[:max_width].ljust(max_width) + " | " + cells)
        return "\n".join(lines)


def _abbrev(verdict: str) -> str:
    return {
        "accept_canary": "OK",
        "accept_renamed": "RENAM",
        "accept_mangled": "MANGL",
        "accept_reordered": "REORD",
        "accept_empty": "EMPTY",
        "reject_app": "rej-a",
        "reject_server": "rej-s",
        "no_response": "none",
        "hang": "HANG",
        "down": "-",
    }.get(verdict, verdict[:6] or "?")
