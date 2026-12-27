"""The RFC brain: RFC text -> fuzzer grammar, and oracle feedback -> more grammar."""

from .ambiguity import (
    Ambiguity,
    AmbiguityReport,
    Candidate,
    Conflict,
    find_ambiguities,
    find_conflicts,
    rank,
    scan_corpus,
)
from .corpus import RfcEntry, build_corpus_block, fetch_all, load_index, select
from .extract import AbnfRule, AbnfSet, extract, extract_many
from .provider import Brain, BrainError, BrainOffline, BrainUsage
from .refine import Feedback, collect, refine
from .synthesize import Hypothesis, SynthesisResult, synthesize, write_pack

__all__ = [
    "AbnfRule",
    "Ambiguity",
    "AmbiguityReport",
    "Candidate",
    "Conflict",
    "AbnfSet",
    "Brain",
    "BrainError",
    "BrainOffline",
    "BrainUsage",
    "Feedback",
    "Hypothesis",
    "RfcEntry",
    "SynthesisResult",
    "build_corpus_block",
    "collect",
    "extract",
    "extract_many",
    "fetch_all",
    "find_ambiguities",
    "find_conflicts",
    "rank",
    "scan_corpus",
    "select",
    "load_index",
    "refine",
    "synthesize",
    "write_pack",
]
