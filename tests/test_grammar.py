"""Grammar engine: determinism, T-Reqs compatibility, mutation semantics."""

import random

import pytest

from chimera.grammar import (
    GrammarPack,
    InputTree,
    MutationKind,
    MutationPolicy,
    Mutator,
    PlaceholderContext,
    load_pack,
)
from chimera.grammar.placeholders import LengthPolicy
from chimera.grammar.spec import Alternative, Rule, rules_from_treqs


def simple_pack() -> GrammarPack:
    return GrammarPack(
        name="t",
        rules=rules_from_treqs(
            {
                "<start>": ["<a><b>"],
                "<a>": ["AAA"],
                "<b>": ["BBB", "CCC"],
            }
        ),
        policy=MutationPolicy(
            symbol_kinds={"<a>": MutationKind.STRING, "<b>": MutationKind.TREE},
            char_pool=[b"X"],
        ),
    )


def test_derivation_is_deterministic():
    pack = simple_pack()
    first = InputTree.derive(pack, 1234).render()
    second = InputTree.derive(pack, 1234).render()
    assert first == second


def test_different_seeds_explore():
    pack = simple_pack()
    rendered = {InputTree.derive(pack, s).render() for s in range(50)}
    assert len(rendered) > 1, "every seed produced the same input"


def test_opt_prob_dominates():
    """'(X, opt(prob=0.99))' must actually win ~99% of draws."""
    rule = Rule(
        symbol="<m>",
        alternatives=[
            Alternative.parse("(GET, opt(prob=0.99))"),
            Alternative.parse("POST"),
            Alternative.parse("PUT"),
        ],
    )
    weights = rule.weights()
    assert weights[0] == pytest.approx(0.99)
    assert weights[1] == pytest.approx(0.005)
    assert sum(weights) == pytest.approx(1.0)


def test_mutation_does_not_touch_parent():
    pack = simple_pack()
    tree = InputTree.derive(pack, 7)
    before = tree.render()
    mutator = Mutator(pack, random.Random(7))
    for _ in range(10):
        mutator.mutate(tree)
    assert tree.render() == before


def test_string_mutation_changes_bytes():
    pack = GrammarPack(
        name="t",
        rules=rules_from_treqs({"<start>": ["<a>"], "<a>": ["AAAA"]}),
        policy=MutationPolicy(
            symbol_kinds={"<a>": MutationKind.STRING}, char_pool=[b"Z"]
        ),
    )
    tree = InputTree.derive(pack, 1)
    mutant, ops = Mutator(pack, random.Random(1)).mutate(tree, count=1)
    assert len(ops) == 1
    assert ops[0].kind == "string"
    assert mutant.render() != tree.render()


def test_bytes_survive_round_trip():
    """A grammar carrying a raw high byte must emit that byte, not U+FFFD."""
    pack = GrammarPack(
        name="t",
        rules=rules_from_treqs({"<start>": ["\x00\x80\xff"]}),
    )
    assert InputTree.derive(pack, 0).render() == b"\x00\x80\xff"


def test_content_length_honest_vs_frozen():
    rules = rules_from_treqs(
        {"<start>": ["POST / HTTP/1.1\r\nContent-Length: _CONTENT_LENGTH_\r\n\r\n<body>"],
         "<body>": ["0123456789"]}
    )
    pack = GrammarPack(name="t", rules=rules)

    honest = InputTree.derive(pack, 0, PlaceholderContext(length_policy=LengthPolicy.HONEST))
    assert b"Content-Length: 10" in honest.render()

    absent = InputTree.derive(pack, 0, PlaceholderContext(length_policy=LengthPolicy.ABSENT))
    assert b"Content-Length: \r\n" in absent.render()


def test_unresolved_placeholder_is_caught():
    """A typo'd placeholder must fail loudly, not ship to 20 servers."""
    pack = GrammarPack(name="t", rules=rules_from_treqs({"<start>": ["X-Len: _CONTENT_LEN_"]}))
    tree = InputTree.derive(pack, 0)
    with pytest.raises(Exception, match="unresolved placeholder"):
        tree.render_checked()


def test_undefined_symbol_detected():
    pack = GrammarPack(name="t", rules=rules_from_treqs({"<start>": ["<missing>"]}))
    assert "<missing>" in pack.undefined_symbols()
    assert any("undefined symbol" in p for p in pack.validate())


def test_treqs_config_loads(tmp_path):
    """The published T-Reqs format must load unchanged."""
    config = tmp_path / "config.py"
    config.write_text(
        "config.grammar = {'<start>': ['<m>'], '<m>': ['(GET, opt(prob=0.9))', 'POST']}\n"
        "config.symbol_mutation_types = {'<m>': 1}\n"
        "config.char_pool = [chr(i) for i in range(0x20, 0x30)]\n"
        "config.min_num_mutations = 1\n"
        "config.max_num_mutations = 3\n"
    )
    pack = load_pack(config)
    assert pack.rules["<m>"].alternatives[0].probability == 0.9
    assert pack.policy.symbol_kinds["<m>"] is MutationKind.STRING
    assert pack.policy.max_mutations == 3
    assert len(pack.policy.char_pool) == 16


def test_shipped_packs_are_valid():
    for path in (
        "grammars/multipart-core.yaml",
        "grammars/urlencoded-core.yaml",
        "grammars/json-core.yaml",
        "grammars/treqs-baseline.py",
    ):
        pack = load_pack(path)
        assert pack.validate() == [], f"{path}: {pack.validate()}"


def test_shipped_body_packs_can_emit_canary():
    """A pack that cannot place the canary scores 20 rejections and teaches nothing."""
    for path in (
        "grammars/multipart-core.yaml",
        "grammars/urlencoded-core.yaml",
        "grammars/json-core.yaml",
    ):
        pack = load_pack(path)
        emitted = any(
            "_CANARY_NAME_" in alt.template
            for rule in pack.rules.values()
            for alt in rule.alternatives
        )
        assert emitted, f"{path} can never emit the canary"


def test_depth_limit_survives_left_recursion():
    """A left-recursive rule must degrade, not hang the campaign."""
    pack = GrammarPack(
        name="t", rules=rules_from_treqs({"<start>": ["<start>"], })
    )
    tree = InputTree.derive(pack, 0)
    assert tree.render() == b""
