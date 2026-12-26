"""Shared report builder for the Python targets.

Only serialisation lives here. Each target does its own parsing with its own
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
    target: str,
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
        "target": target,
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
