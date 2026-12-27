"""Two defects that a passing test suite did not catch.

Both were found by measuring real mutated output rather than by reasoning
about the code, and both were invisible to the checks that already existed --
which is why these tests assert on literal bytes and on signatures, not on the
helpers that were supposed to be guarding them.
"""

from __future__ import annotations

import re

import pytest

from chimera.config import CampaignConfig
from chimera.grammar.loader import load_packs
from chimera.grammar.mutator import Mutator
from chimera.grammar.placeholders import PlaceholderContext
from chimera.grammar.tree import InputTree
from chimera.oracle import analyse
from chimera.oracle.verdict import (
    CANARY_TOKEN,
    Verdict,
    WitnessVerdict,
    canonicalise,
    planted_canary,
)

PACKS = ["multipart-core", "urlencoded-core", "json-core", "xml-core"]

# Spelled-correctly template tokens. `unresolved()` deliberately ignores these
# -- it hunts typos -- so the leak they caused was invisible to it.
TEMPLATE_TOKEN = re.compile(rb"_(CANARY_NAME|CANARY_VALUE|BOUNDARY|LT|GT)_")


def _ctx(seed: int) -> PlaceholderContext:
    return PlaceholderContext(
        request_id=str(seed), canary_name="chimera_f1", canary_value="chimera_v1"
    )


@pytest.mark.parametrize("pack_name", PACKS)
def test_mutation_never_ships_a_literal_template_token(pack_name: str) -> None:
    """A tree mutation regrows a subtree from the grammar.

    Those terminals hold `_CANARY_NAME_` exactly as written, and until the
    regrowth was baked they went out on the wire verbatim: 196/600 multipart
    inputs and 271/600 XML ones, every single one of them carrying a tree op.
    """
    pack = load_packs([f"grammars/{pack_name}.yaml"])
    mutator = Mutator(pack)
    leaks = []
    for seed in range(250):
        tree = InputTree.derive(pack, seed, _ctx(seed))
        child, ops = mutator.mutate(tree, key=f"k{seed}")
        payload = child.render()
        if TEMPLATE_TOKEN.search(payload):
            leaks.append((seed, [str(o) for o in ops]))
    assert not leaks, f"{pack_name}: template tokens on the wire: {leaks[:3]}"


@pytest.mark.parametrize("pack_name", PACKS)
def test_tree_mutation_specifically(pack_name: str) -> None:
    """Witness the operator that caused it, so the test fails for the right reason."""
    pack = load_packs([f"grammars/{pack_name}.yaml"])
    mutator = Mutator(pack)
    saw_tree_op = False
    for seed in range(400):
        tree = InputTree.derive(pack, seed, _ctx(seed))
        child, ops = mutator.mutate(tree, key=f"t{seed}")
        if not any(o.kind == "tree" for o in ops):
            continue
        saw_tree_op = True
        assert not TEMPLATE_TOKEN.search(child.render()), f"{pack_name} seed {seed}"
    if pack_name in ("multipart-core", "xml-core"):
        assert saw_tree_op, "expected the pack to produce tree mutations"


def test_planted_canary_finds_the_dented_form() -> None:
    payload = b'Content-Disposition: form-data; name="himera_f1"\r\n\r\nchimera_v1\r\n'
    assert planted_canary(payload, "chimera_f1", "chimera_v1") == (
        "himera_f1",
        "chimera_v1",
    )


def test_planted_canary_falls_back_when_unrecognisable() -> None:
    """Too damaged to match is not the same as matching something arbitrary."""
    payload = b"Content-Disposition: form-data; name=\"zzz\"\r\n\r\nqqq\r\n"
    assert planted_canary(payload, "chimera_f1", "chimera_v1") == (
        "chimera_f1",
        "chimera_v1",
    )


def test_canonicalise_collapses_the_dent_but_not_a_real_difference() -> None:
    planted = "himera_f1"
    assert canonicalise("himera_f1", "chimera_f1", planted) == CANARY_TOKEN
    assert canonicalise("chimera_f1", "chimera_f1", planted) == CANARY_TOKEN
    # a parser that truncates what it was *sent* is making a different claim
    assert canonicalise("himera_f", "chimera_f1", planted) == "himera_f"
    assert canonicalise("shadow", "chimera_f1", planted) == "shadow"
    assert canonicalise("himera_f1_x", "chimera_f1", planted) == CANARY_TOKEN + "_x"


def _split(first_name: str, trailing: str = "") -> dict[str, WitnessVerdict]:
    """One fixed verdict partition: 9 accept, 6 reject, 4 empty, django odd."""
    planted = (first_name, "chimera_v1")
    out: dict[str, WitnessVerdict] = {}
    for i in range(9):
        out[f"accept{i}"] = WitnessVerdict(
            witness=f"accept{i}",
            verdict=Verdict.ACCEPT_RENAMED,
            first_field=(first_name, "chimera_v1"),
            canon_field=(
                canonicalise(first_name, "chimera_f1", planted[0]),
                canonicalise("chimera_v1", "chimera_v1", planted[1]),
            ),
        )
    for i in range(6):
        out[f"reject{i}"] = WitnessVerdict(
            witness=f"reject{i}", verdict=Verdict.REJECT_APP, parse_error="boundary"
        )
    for i in range(4):
        out[f"empty{i}"] = WitnessVerdict(
            witness=f"empty{i}", verdict=Verdict.ACCEPT_EMPTY
        )
    value = "chimera_v1" + trailing
    out["django"] = WitnessVerdict(
        witness="django",
        verdict=Verdict.ACCEPT_RENAMED,
        first_field=(first_name, value),
        canon_field=(
            canonicalise(first_name, "chimera_f1", planted[0]),
            canonicalise(value, "chimera_v1", planted[1]),
        ),
    )
    return out


def test_one_root_cause_keeps_one_signature() -> None:
    """The measured regression: six dents, six signatures, one actual bug."""
    reportable = CampaignConfig().reportable_classes()
    dents = [
        "chimera_f1",
        "himera_f1",
        "chimea_f1",
        "chimera_f",
        "chimera _f1",
        "chimera_X1",
    ]
    signatures = {
        analyse(_split(d, "\r\n--chimeraBOUNDARY--"), reportable=reportable).signature
        for d in dents
    }
    assert len(signatures) == 1, signatures


def test_a_different_disagreement_still_gets_its_own_signature() -> None:
    reportable = CampaignConfig().reportable_classes()
    a = analyse(_split("chimera_f1", "\r\n--chimeraBOUNDARY--"), reportable=reportable)
    b = analyse(_split("chimera_f1", "\r\nGARBAGE"), reportable=reportable)
    assert a.signature != b.signature
    assert a.finding_class is b.finding_class
