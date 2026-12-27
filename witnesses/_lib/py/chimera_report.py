"""Shared report builder for the Python witnesses.

Only serialisation lives here. Each witness does its own parsing with its own
framework's parser -- that is the whole experiment, and must not be shared.
"""

from __future__ import annotations

import json
from typing import Any

MAX_VALUE = 4096


def field(name: Any, value: Any, kind: str = "text", filename: Any = None) -> dict:
    """One parsed field, normalised only in representation, never in content."""
    text = _as_text(value)
    truncated = len(text) > MAX_VALUE
    return {
        "name": _as_text(name),
        "value": text[:MAX_VALUE],
        "kind": kind,
        "filename": _as_text(filename) if filename is not None else None,
        "value_truncated": truncated,
    }


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        # latin-1 round-trips every byte. Never 'replace' here: a parser that
        # emitted \x80 must be reported as having emitted \x80, not U+FFFD.
        return value.decode("latin-1")
    return str(value)


def report(
    witness: str,
    lang: str,
    framework: str,
    parser: str,
    *,
    framework_version: str = "",
    request_id: str = "",
    method: str = "",
    path: str = "",
    content_type: Any = None,
    body_len: int = 0,
    fields: list[dict] | None = None,
    parse_error: Any = None,
) -> dict:
    return {
        "witness": witness,
        "lang": lang,
        "framework": framework,
        "framework_version": framework_version,
        "parser": parser,
        "request_id": _as_text(request_id),
        "method": method,
        "path": path,
        "content_type": _as_text(content_type) if content_type is not None else None,
        "body_len": body_len,
        "fields": fields or [],
        "parse_error": _error_text(parse_error),
    }


def _error_text(err: Any) -> str | None:
    if err is None:
        return None
    if isinstance(err, BaseException):
        return f"{type(err).__name__}: {err}"[:400]
    return str(err)[:400]


def dumps(doc: dict) -> bytes:
    # ensure_ascii keeps control bytes escaped so the transport's JSON extractor
    # is never confused by a raw CR or brace that came out of a parsed field.
    return json.dumps(doc, ensure_ascii=True).encode("ascii")


# ---------------------------------------------------------------------------
# JSON and XML body extraction.
#
# Parsing lives here for Python only because all five Python witnesses genuinely
# reach the same code: no Python web framework ships an XML body parser, and
# the frameworks that handle JSON mostly wrap the stdlib module with different
# content-type gating and error handling. Pretending otherwise by writing five
# copies would manufacture five independent witnesses out of one parser.
#
# The `parser` field each witness reports is therefore per-content-type, so the
# oracle's independence correction can see that py-flask and py-django are one
# parser on XML even though they are two on multipart.
# ---------------------------------------------------------------------------

JSON_PARSER = "python-stdlib-json"
XML_PARSER = "python-xml.etree.ElementTree"


def fields_from_json(raw: bytes) -> tuple[list[dict], str | None]:
    """First-level members of a top-level JSON object, in document order.

    `json.loads` builds a dict, and dicts preserve insertion order in CPython,
    so member order survives. A duplicate name does NOT: the later wins and the
    earlier is gone. RFC 8259 §4 leaves that behaviour explicitly undefined, so
    it is a real result rather than a harness artefact -- but it means a
    "reordered" verdict from a Python witness needs the raw bytes to confirm.
    """
    import json

    try:
        doc = json.loads(raw.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, ValueError) as exc:
        return [], _error_text(exc)

    if isinstance(doc, list):
        doc = doc[0] if doc and isinstance(doc[0], dict) else None
    if not isinstance(doc, dict):
        return [], None

    out = []
    for name, value in doc.items():
        if isinstance(value, (dict, list)):
            import json as _json

            out.append(field(name, _json.dumps(value, separators=(",", ":")), "text"))
        elif isinstance(value, bool):
            out.append(field(name, "true" if value else "false", "text"))
        elif value is None:
            out.append(field(name, "null", "text"))
        else:
            out.append(field(name, value, "text"))
    return out, None


def fields_from_xml(raw: bytes) -> tuple[list[dict], str | None]:
    """Child elements of the document element, in document order.

    "The first field" in XML is the first child of the root: its tag is the
    name, its text content the value. Attributes are reported as fields too,
    named `tag@attr`, because a parser that folds an attribute into element
    content is exactly the kind of divergence worth catching.

    No DTD hardening is applied deliberately: the question is what the
    language's default parser does, including whether it resolves entities.
    """
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        return [], _error_text(exc)
    except ValueError as exc:
        # ET raises ValueError for an encoding declaration it will not honour.
        return [], _error_text(exc)

    out = []
    for child in list(root):
        tag = child.tag if isinstance(child.tag, str) else str(child.tag)
        out.append(field(tag, (child.text or ""), "text"))
        for attr, value in (child.attrib or {}).items():
            out.append(field(f"{tag}@{attr}", value, "text"))
    return out, None


def body_kind(content_type: Any) -> str:
    """Coarse dispatch on Content-Type.

    Deliberately substring-based and case-insensitive, matching what most
    frameworks actually do. A stricter match here would hide the witnesses whose
    own dispatch is this loose.
    """
    ct = _as_text(content_type).lower()
    if "multipart/" in ct:
        return "multipart"
    if "urlencoded" in ct:
        return "urlencoded"
    if "json" in ct:
        return "json"
    if "xml" in ct:
        return "xml"
    return "other"
