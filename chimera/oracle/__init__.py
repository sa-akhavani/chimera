"""The oracle: per-target verdicts and cross-target differential analysis."""

from .compare import DEFAULT_REPORTABLE, Differential, FindingClass, analyse
from .verdict import TargetVerdict, Verdict, judge

__all__ = [
    "DEFAULT_REPORTABLE",
    "Differential",
    "FindingClass",
    "TargetVerdict",
    "Verdict",
    "analyse",
    "judge",
]
