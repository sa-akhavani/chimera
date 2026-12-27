"""The oracle: per-target verdicts and cross-target differential analysis."""

from .compare import DEFAULT_REPORTABLE, Differential, FindingClass, analyse
from .minimize import MinimizeResult, minimize, minimize_sync
from .stability import StabilityResult, retest, stability_note
from .verdict import TargetVerdict, Verdict, judge

__all__ = [
    "DEFAULT_REPORTABLE",
    "Differential",
    "FindingClass",
    "MinimizeResult",
    "StabilityResult",
    "TargetVerdict",
    "Verdict",
    "analyse",
    "judge",
    "minimize",
    "minimize_sync",
    "retest",
    "stability_note",
]
