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
                "What ambiguity this rule witnesses and which implementations are "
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


# ---------------------------------------------------------------------------
# Ambiguity records.
#
# Separate from grammar emission on purpose. Asking for an interpretation and a
# grammar in one response produces grammar that looks plausible and reasoning
# that was written to justify it. Splitting them means the readings are recorded
# first, can be checked against the quoted clause, and only then drive rules.
# ---------------------------------------------------------------------------

READING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["interpretation", "consequence", "likely_implementations"],
    "properties": {
        "interpretation": {
            "type": "string",
            "description": "One way an implementer could read the clause.",
        },
        "consequence": {
            "type": "string",
            "description": (
                "What a parser following this reading does with bytes that "
                "distinguish it -- accept, reject, or produce which value."
            ),
        },
        "likely_implementations": {
            "type": "string",
            "description": (
                "Which kinds of implementation plausibly take this reading, and "
                "why. 'Unknown' is an acceptable answer; a guess dressed as a "
                "fact is not."
            ),
        },
    },
}

AMBIGUITY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ambiguities"],
    "properties": {
        "ambiguities": {
            "type": "array",
            "minItems": 1,
            "maxItems": 40,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "rfc",
                    "section",
                    "clause",
                    "why_ambiguous",
                    "readings",
                    "discriminating_input",
                    "affects_first_field",
                    "confidence",
                ],
                "properties": {
                    "rfc": {"type": "string"},
                    "section": {"type": "string"},
                    "clause": {
                        "type": "string",
                        "description": (
                            "The ambiguous sentence, quoted verbatim from the "
                            "supplied text. Checked against the corpus."
                        ),
                    },
                    "why_ambiguous": {
                        "type": "string",
                        "description": (
                            "What specifically is underdetermined: a permissive "
                            "keyword, an undefined case, a conflict with another "
                            "clause, or silence."
                        ),
                    },
                    "readings": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 5,
                        "items": READING_SCHEMA,
                        "description": "At least two, or it is not ambiguous.",
                    },
                    "discriminating_input": {
                        "type": "string",
                        "description": (
                            "A concrete request fragment whose handling differs "
                            "between the readings. Literal bytes, with control "
                            "characters written \\r and \\n."
                        ),
                    },
                    "affects_first_field": {
                        "type": "boolean",
                        "description": (
                            "Whether the divergence can change the name or value "
                            "of the FIRST parsed field. The oracle's criterion "
                            "is about that field, so an ambiguity that cannot "
                            "reach it is unreportable however real it is."
                        ),
                    },
                    "confidence": {
                        "type": "string",
                        "enum": ["high", "medium", "low"],
                        "description": (
                            "high: the text plainly admits both readings. "
                            "low: the second reading is a stretch. Say low when "
                            "it is low -- a confident list of weak ambiguities "
                            "wastes a campaign's budget."
                        ),
                    },
                },
            },
        }
    },
}

CONFLICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["conflicts"],
    "properties": {
        "conflicts": {
            "type": "array",
            "maxItems": 25,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "question",
                    "newer_rfc",
                    "newer_says",
                    "older_rfc",
                    "older_says",
                    "same_bytes_differ",
                    "discriminating_input",
                    "confidence",
                ],
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "The question both documents answer, stated once.",
                    },
                    "newer_rfc": {"type": "string"},
                    "newer_says": {"type": "string"},
                    "older_rfc": {"type": "string"},
                    "older_says": {"type": "string"},
                    "same_bytes_differ": {
                        "type": "boolean",
                        "description": (
                            "True only when one byte sequence is handled "
                            "differently under the two documents. A difference "
                            "in wording, scope or registration procedure is not "
                            "a conflict a fuzzer can observe."
                        ),
                    },
                    "discriminating_input": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
            },
        }
    },
}
