"""JSON schema for grammar emission.

The brain is constrained to this shape by ``output_config.format``, so a
malformed pack cannot be produced in the first place. ``additionalProperties:
false`` everywhere is required for strict schema validation and also stops the
model from attaching fields the loader would silently drop.
"""

from __future__ import annotations

from typing import Any

RULE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["symbol", "alternatives", "rfc", "section", "note"],
    "properties": {
        "symbol": {
            "type": "string",
            "pattern": "^<[a-zA-Z0-9_.:-]+>$",
            "description": "Nonterminal name, angle-bracketed.",
        },
        "alternatives": {
            "type": "array",
            "minItems": 1,
            "maxItems": 64,
            "items": {"type": "string"},
            "description": (
                "Right-hand sides. Literal bytes plus <nonterminal> references. "
                "Optionally '(ALT, opt(prob=0.9))' for an explicit probability."
            ),
        },
        "rfc": {
            "type": "string",
            "description": "RFC number this rule derives from, or 'none' if deliberately extra-spec.",
        },
        "section": {
            "type": "string",
            "description": "Section number within that RFC, or '' if not applicable.",
        },
        "note": {
            "type": "string",
            "description": (
                "What ambiguity this rule targets and which implementations are "
                "expected to disagree. Say plainly if the rule violates the cited clause."
            ),
        },
    },
}

PACK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "start", "rules", "mutation", "hypotheses", "abnf_cited"],
    "properties": {
        "name": {"type": "string"},
        "start": {"type": "string", "pattern": "^<[a-zA-Z0-9_.:-]+>$"},
        "rules": {
            "type": "array",
            "minItems": 1,
            "maxItems": 200,
            "items": RULE_SCHEMA,
        },
        "mutation": {
            "type": "object",
            "additionalProperties": False,
            "required": ["min", "max", "symbols", "char_pool"],
            "properties": {
                "min": {"type": "integer", "minimum": 1, "maximum": 8},
                "max": {"type": "integer", "minimum": 1, "maximum": 16},
                "symbols": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["symbol", "kind"],
                        "properties": {
                            "symbol": {"type": "string", "pattern": "^<[a-zA-Z0-9_.:-]+>$"},
                            "kind": {"type": "string", "enum": ["tree", "string"]},
                        },
                    },
                },
                "char_pool": {
                    "type": "string",
                    "enum": [
                        "ascii-control",
                        "ascii-printable",
                        "ascii-full",
                        "latin1-high",
                        "byte-full",
                        "framing",
                    ],
                },
            },
        },
        "hypotheses": {
            "type": "array",
            "minItems": 1,
            "maxItems": 40,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["claim", "symbols", "expected_split"],
                "properties": {
                    "claim": {
                        "type": "string",
                        "description": "A falsifiable prediction about parser disagreement.",
                    },
                    "symbols": {"type": "array", "items": {"type": "string"}},
                    "expected_split": {
                        "type": "string",
                        "description": "Which implementations are expected on each side, and why.",
                    },
                },
            },
        },
        "abnf_cited": {
            "type": "array",
            "items": {"type": "string"},
            "description": "ABNF rule names from the corpus this pack builds on. Checked mechanically.",
        },
    },
}
