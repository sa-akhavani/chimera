"""The canary field is configurable, and everything downstream follows it.

The campaign honoured `canary_name`/`canary_value` from the start, but five
places in the CLI hardcoded them, so a custom canary made `replay`, `methods`,
`minimize` and `witnesses check` score every witness as having lost the field.
Three grammar packs also wrote the canary's escaped forms out by hand, which
silently turned a deliberate decoder test into noise under any other canary.
"""

import pytest

from chimera.cli import BODY_KINDS, _canonical_request
from chimera.config import CampaignConfig
from chimera.grammar import InputTree, PlaceholderContext, load_pack
from chimera.grammar.placeholders import substitute_early, unresolved
from chimera.store import Store

PACKS = [
    "grammars/multipart-core.yaml",
    "grammars/urlencoded-core.yaml",
    "grammars/json-core.yaml",
    "grammars/xml-core.yaml",
]

CUSTOM = ("field_alpha", "value_beta")


@pytest.mark.parametrize("pack_path", PACKS)
def test_pack_emits_the_configured_canary(pack_path):
    """Not the default one. A pack with a literal canary fails here."""
    name, value = CUSTOM
    pack = load_pack(pack_path)
    ctx = PlaceholderContext(canary_name=name, canary_value=value)

    emitted_name = emitted_value = False
    for seed in range(60):
        raw = InputTree.derive(pack, seed, ctx).render()
        if name.encode() in raw:
            emitted_name = True
        if value.encode() in raw:
            emitted_value = True
        assert b"chimera_f1" not in raw, f"{pack_path} leaked the default canary name"
        assert b"chimera_v1" not in raw, f"{pack_path} leaked the default canary value"
        if emitted_name and emitted_value:
            break

    assert emitted_name, f"{pack_path} never emitted the configured name"
    assert emitted_value, f"{pack_path} never emitted the configured value"


@pytest.mark.parametrize("pack_path", PACKS)
def test_pack_leaves_no_unresolved_placeholder_with_custom_canary(pack_path):
    pack = load_pack(pack_path)
    ctx = PlaceholderContext(canary_name=CUSTOM[0], canary_value=CUSTOM[1])
    for seed in range(40):
        assert unresolved(InputTree.derive(pack, seed, ctx).render()) == []


def test_derived_escapes_follow_the_canary():
    ctx = PlaceholderContext(canary_name="myfield", canary_value="myvalue")
    out = substitute_early(
        b"[_CANARY_NAME_PCT_][_CANARY_NAME_JSONESC_][_CANARY_VALUE_XMLREF_]", ctx
    )
    assert out == b"[%6Dyfield][\\u006dyfield][&#109;yvalue]"


def test_derived_escapes_resolve_before_the_plain_token():
    """`_CANARY_NAME_PCT_` contains `_CANARY_NAME_` as a prefix: resolving the
    plain token first would leave a stray `PCT_` tail."""
    ctx = PlaceholderContext(canary_name="abc")
    assert substitute_early(b"_CANARY_NAME_PCT_", ctx) == b"%61bc"
    assert b"PCT_" not in substitute_early(b"_CANARY_NAME_PCT_", ctx)


def test_escape_helpers_handle_a_single_character_canary():
    ctx = PlaceholderContext(canary_name="x", canary_value="y")
    assert substitute_early(b"_CANARY_NAME_PCT_", ctx) == b"%78"
    assert substitute_early(b"_CANARY_VALUE_XMLREF_", ctx) == b"&#121;"


@pytest.mark.parametrize("kind", BODY_KINDS)
def test_contract_probe_plants_the_given_canary(kind):
    name, value = CUSTOM
    probe = _canonical_request(kind, name, value)
    assert name.encode() in probe
    assert value.encode() in probe
    assert b"chimera_f1" not in probe
    # Content-Length must still describe the body it actually carries.
    head, _, body = probe.partition(b"\r\n\r\n")
    declared = int(
        next(h for h in head.split(b"\r\n") if h.lower().startswith(b"content-length:"))
        .split(b":")[1]
    )
    assert declared == len(body)


def test_store_round_trips_the_canary():
    """replay/methods/minimize read it back from here rather than assuming."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        store = Store.open(f"{tmp}/t.sqlite")
        config = CampaignConfig(canary_name="field_alpha", canary_value="value_beta")
        store.init_campaign("c", "p", "d", config.as_dict())
        assert store.canary() == ("field_alpha", "value_beta")


def test_store_canary_falls_back_for_an_empty_database():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        assert Store.open(f"{tmp}/t.sqlite").canary() == ("chimera_f1", "chimera_v1")


# ---- format validity ------------------------------------------------------


def test_xml_illegal_name_is_reported():
    from chimera.config import canary_format_problems

    problems = canary_format_problems("user[email]", "a@b.example")
    assert "xml" in problems
    assert "XML element name" in problems["xml"]
    # Legal everywhere else, so only XML should complain.
    assert set(problems) == {"xml"}


def test_quote_in_name_breaks_multipart():
    from chimera.config import canary_format_problems

    problems = canary_format_problems('he"llo', "v")
    assert "multipart" in problems


def test_crlf_in_canary_is_rejected_outright():
    from chimera.config import canary_format_problems

    assert "all" in canary_format_problems("a\r\nb", "v")
    assert "all" in canary_format_problems("a", "v\n")


def test_empty_name_is_rejected():
    from chimera.config import canary_format_problems

    assert "all" in canary_format_problems("", "v")


@pytest.mark.parametrize("name", ["field_alpha", "f", "_x", "a.b-c:d", "A1"])
def test_portable_names_pass_every_format(name):
    from chimera.config import canary_format_problems

    assert canary_format_problems(name, "value_beta") == {}


def test_rich_markup_is_escaped_in_output():
    """A field named `user[email]` printed raw loses the bracketed part, and
    this tool's whole input domain is strange bytes."""
    from chimera.cli import safe

    assert safe("user[email]") != "user[email]"
    assert "user" in safe("user[email]")
    assert "email" in safe("user[email]")
