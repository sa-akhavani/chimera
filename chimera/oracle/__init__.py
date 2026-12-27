"""The oracle: per-witness verdicts and cross-witness differential analysis."""

from .compare import DEFAULT_REPORTABLE, Differential, FindingClass, analyse
from .fleet import FleetDifferential, PairClass, analyse_fleet
from .minimize import MinimizeResult, minimize, minimize_sync
from .stability import StabilityResult, retest, stability_note
from .verdict import Verdict, WitnessVerdict, judge, planted_canary

__all__ = [
    "DEFAULT_REPORTABLE",
    "Differential",
    "FindingClass",
    "FleetDifferential",
    "MinimizeResult",
    "PairClass",
    "StabilityResult",
    "WitnessVerdict",
    "Verdict",
    "analyse",
    "analyse_fleet",
    "judge",
    "minimize",
    "minimize_sync",
    "planted_canary",
    "retest",
    "stability_note",
]
