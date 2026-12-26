"""HTTP method interchangeability campaign mode."""

from .interchange import (
    EXTENSION,
    LEXICAL_EDGE,
    REGISTERED,
    InterchangeMatrix,
    MethodVariant,
    current_method,
    swap_method,
    variants,
)

__all__ = [
    "EXTENSION",
    "LEXICAL_EDGE",
    "REGISTERED",
    "InterchangeMatrix",
    "MethodVariant",
    "current_method",
    "swap_method",
    "variants",
]
