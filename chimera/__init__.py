"""Chimera: a grammar-based differential fuzzer for HTTP body parsers.

Five parts, matching the project plan:

1. ``chimera.brain``     -- reads RFCs, emits fuzzer grammar
2. ``chimera.grammar``   -- T-Reqs-compatible derivation and mutation
3. ``targets/``          -- 20 echo servers across 8 languages
4. ``chimera.oracle``    -- verdicts, differential analysis, feedback
5. ``chimera.methods``   -- HTTP method interchangeability

plus ``chimera.lineage``, which implements the pruning rule: a mutation that
yields a finding is never mutated on top of.
"""

__version__ = "0.1.0"
