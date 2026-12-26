"""The RFC brain: RFC text -> fuzzer grammar, and oracle feedback -> more grammar."""

from .corpus import RfcEntry, build_corpus_block, fetch_all, load_index
from .extract import AbnfRule, AbnfSet, extract, extract_many
from .provider import Brain, BrainError, BrainOffline, BrainUsage
from .refine import Feedback, collect, refine
from .synthesize import Hypothesis, SynthesisResult, synthesize, write_pack

__all__ = [
    "AbnfRule",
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
    "load_index",
    "refine",
    "synthesize",
    "write_pack",
]
