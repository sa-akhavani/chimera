"""Loading grammar packs from disk.

Two formats are accepted:

``.py``   -- a T-Reqs ``config`` module. Executed in a namespace holding a
             ``config`` object, then read back. This is what keeps published
             T-Reqs grammars and their seeds usable unchanged.

``.yaml`` -- Chimera's declarative pack. This is what the brain emits: it is
             diffable, carries RFC provenance per rule, and cannot execute code,
             which matters when the author is a language model.

A YAML pack looks like::

    name: multipart-core
    start: "<start>"
    mutation:
      min: 1
      max: 2
      symbols:
        "<boundary-decl>": string
        "<part-headers>": tree
      char_pool: "ascii-control"
    rules:
      "<start>":
        rfc: "9110"
        alternatives: ["<request>"]
"""

from __future__ import annotations

import pathlib
from typing import Any

import yaml

from .spec import (
    Alternative,
    GrammarPack,
    MutationKind,
    MutationPolicy,
    Rule,
    rules_from_treqs,
)

CHAR_POOLS: dict[str, list[bytes]] = {
    "ascii-control": [bytes([i]) for i in range(0x00, 0x21)],
    "ascii-printable": [bytes([i]) for i in range(0x20, 0x7F)],
    "ascii-full": [bytes([i]) for i in range(0x00, 0x80)],
    "latin1-high": [bytes([i]) for i in range(0x80, 0x100)],
    "byte-full": [bytes([i]) for i in range(0x00, 0x100)],
    # The bytes that actually decide HTTP framing and multipart boundaries.
    "framing": [b"\r", b"\n", b"\t", b" ", b":", b";", b"-", b'"', b"=", b",", b"\x00"],
}


class _TreqsConfig:
    """Stand-in for T-Reqs' `config` object, collecting attribute writes."""

    def __init__(self) -> None:
        self.grammar: dict[str, list[str]] = {}
        self.target_urls: list[str] = []
        self.target_host_headers: list[str] = []
        self.min_num_mutations: int = 1
        self.max_num_mutations: int = 1
        self.symbol_mutation_types: dict[str, int] = {}
        self.char_pool: list[str] = []
        self.symbol_pool: list[str] = []


def load_pack(path: str | pathlib.Path) -> GrammarPack:
    path = pathlib.Path(path)
    if path.suffix == ".py":
        return _load_treqs_config(path)
    if path.suffix in (".yaml", ".yml"):
        return _load_yaml_pack(path)
    raise ValueError(f"unsupported grammar format: {path.suffix} ({path})")


def load_packs(paths: list[str | pathlib.Path]) -> GrammarPack:
    """Load and merge several packs, left to right. Later packs win."""
    if not paths:
        raise ValueError("no grammar packs given")
    pack = load_pack(paths[0])
    for extra in paths[1:]:
        pack = pack.merge(load_pack(extra))
    return pack


# ---- T-Reqs .py config ----------------------------------------------------


def _load_treqs_config(path: pathlib.Path) -> GrammarPack:
    cfg = _TreqsConfig()
    namespace: dict[str, Any] = {"config": cfg, "__name__": "treqs_config"}
    # The file is a grammar definition the researcher wrote or vendored, in the
    # format T-Reqs itself executes. Treat anything fetched from elsewhere as
    # code, not data, and read it before loading.
    code = compile(path.read_text(), str(path), "exec")
    exec(code, namespace)  # noqa: S102 - documented, first-party grammar format
    cfg = namespace["config"]

    rules = rules_from_treqs(cfg.grammar, origin=f"treqs:{path.name}")
    policy = MutationPolicy(
        symbol_kinds={
            sym: MutationKind.from_treqs(val)
            for sym, val in (cfg.symbol_mutation_types or {}).items()
        },
        symbol_pool=[Alternative.parse(s) for s in (cfg.symbol_pool or [])],
        char_pool=[c.encode("latin-1", errors="replace") for c in (cfg.char_pool or [])],
        min_mutations=cfg.min_num_mutations,
        max_mutations=cfg.max_num_mutations,
    )
    return GrammarPack(
        name=path.stem,
        rules=rules,
        policy=policy,
        start_symbol="<start>" if "<start>" in rules else next(iter(rules), "<start>"),
        provenance={"format": "t-reqs", "source": str(path)},
    )


# ---- Chimera .yaml pack ---------------------------------------------------


def _load_yaml_pack(path: pathlib.Path) -> GrammarPack:
    doc = yaml.safe_load(path.read_text()) or {}
    return pack_from_dict(doc, name=doc.get("name") or path.stem, source=str(path))


def pack_from_dict(doc: dict[str, Any], name: str, source: str = "<memory>") -> GrammarPack:
    """Build a pack from a plain dict. Shared by the YAML loader and the brain."""
    rules: dict[str, Rule] = {}
    for symbol, body in (doc.get("rules") or {}).items():
        if isinstance(body, list):
            body = {"alternatives": body}
        alternatives = [
            Alternative.parse(str(a), origin=_origin(body, symbol))
            for a in (body.get("alternatives") or [])
        ]
        rules[symbol] = Rule(
            symbol=symbol,
            alternatives=alternatives,
            rfc=str(body["rfc"]) if body.get("rfc") else None,
            section=str(body["section"]) if body.get("section") else None,
            note=body.get("note"),
        )

    mutation = doc.get("mutation") or {}
    char_pool_spec = mutation.get("char_pool")
    if isinstance(char_pool_spec, str):
        char_pool = CHAR_POOLS.get(char_pool_spec, [])
        if not char_pool:
            raise ValueError(
                f"unknown char_pool '{char_pool_spec}'. Known: {', '.join(sorted(CHAR_POOLS))}"
            )
    elif isinstance(char_pool_spec, list):
        char_pool = [str(c).encode("latin-1", errors="replace") for c in char_pool_spec]
    else:
        char_pool = []

    policy = MutationPolicy(
        symbol_kinds={
            sym: MutationKind(str(kind))
            for sym, kind in (mutation.get("symbols") or {}).items()
        },
        symbol_pool=[Alternative.parse(str(s)) for s in (mutation.get("symbol_pool") or [])],
        char_pool=char_pool,
        min_mutations=int(mutation.get("min", 1)),
        max_mutations=int(mutation.get("max", 1)),
    )

    provenance = {"format": "chimera-yaml", "source": source}
    provenance.update({str(k): str(v) for k, v in (doc.get("provenance") or {}).items()})

    return GrammarPack(
        name=name,
        rules=rules,
        policy=policy,
        start_symbol=doc.get("start", "<start>"),
        provenance=provenance,
    )


def _origin(body: dict[str, Any], symbol: str) -> str:
    rfc = body.get("rfc")
    section = body.get("section")
    if rfc and section:
        return f"RFC{rfc} §{section}"
    if rfc:
        return f"RFC{rfc}"
    return symbol


def pack_to_dict(pack: GrammarPack) -> dict[str, Any]:
    """Serialise a pack back to the YAML shape -- used to persist brain output."""
    rules: dict[str, Any] = {}
    for symbol, rule in pack.rules.items():
        entry: dict[str, Any] = {
            "alternatives": [
                a.template
                if a.probability is None
                else f"({a.template}, opt(prob={a.probability}))"
                for a in rule.alternatives
            ]
        }
        if rule.rfc:
            entry["rfc"] = rule.rfc
        if rule.section:
            entry["section"] = rule.section
        if rule.note:
            entry["note"] = rule.note
        rules[symbol] = entry

    return {
        "name": pack.name,
        "start": pack.start_symbol,
        "provenance": pack.provenance,
        "mutation": {
            "min": pack.policy.min_mutations,
            "max": pack.policy.max_mutations,
            "symbols": {s: k.value for s, k in pack.policy.symbol_kinds.items()},
            "symbol_pool": [a.template for a in pack.policy.symbol_pool],
        },
        "rules": rules,
    }
