"""Grammar engine: T-Reqs-compatible derivation and mutation."""

from .loader import CHAR_POOLS, load_pack, load_packs, pack_from_dict, pack_to_dict
from .mutator import MutationOp, Mutator
from .node import InputTreeNode
from .placeholders import LengthPolicy, PlaceholderContext
from .spec import Alternative, GrammarPack, MutationKind, MutationPolicy, Rule
from .tree import DerivationError, InputTree

__all__ = [
    "CHAR_POOLS",
    "Alternative",
    "DerivationError",
    "GrammarPack",
    "InputTree",
    "InputTreeNode",
    "LengthPolicy",
    "MutationKind",
    "MutationOp",
    "MutationPolicy",
    "Mutator",
    "PlaceholderContext",
    "Rule",
    "load_pack",
    "load_packs",
    "pack_from_dict",
    "pack_to_dict",
]
