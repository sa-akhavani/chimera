"""Content-Type interchangeability.

The mode holds the body fixed and varies what it is declared to be, which is a
sharper question than method interchange: when the declaration and the body
disagree, which does the implementation believe? RFC 9110 §8.3 permits a
recipient to examine the content, so neither answer is wrong -- and two tiers
of one stack answering differently is the finding.
"""

from __future__ import annotations

from chimera.grammar.loader import load_packs
from chimera.mediatype import (
    ABSENT,
    DeclaredType,
    VariantPlan,
    bare_type,
    copy_content_type,
    current_content_type,
    declared_types,
    drop_content_type,
    duplicate_content_type,
    swap_content_type,
    variants,
)

REQUEST = (
    b"POST /x HTTP/1.1\r\n"
    b"Host: localhost\r\n"
    b"Content-Type: multipart/form-data; boundary=B\r\n"
    b"Content-Length: 44\r\n"
    b"\r\n"
    b"--B\r\nContent-Disposition: form-data; name=\"f\"\r\n\r\nv\r\n--B--\r\n"
)

NO_TYPE = b"POST /x HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n"


# ---- header surgery is byte-exact ----------------------------------------


def test_swap_changes_only_the_field_value():
    out = swap_content_type(REQUEST, "application/json")
    assert out is not None
    assert current_content_type(out) == "application/json"
    # everything either side of the value is untouched
    assert out.startswith(b"POST /x HTTP/1.1\r\nHost: localhost\r\n")
    assert out.endswith(b"--B--\r\n")
    assert b"Content-Length: 44" in out


def test_swap_refuses_a_request_without_the_header():
    """Inserting one would fabricate a request the campaign never derived."""
    assert swap_content_type(NO_TYPE, "application/json") is None


def test_drop_removes_the_whole_line_and_nothing_else():
    out = drop_content_type(REQUEST)
    assert out is not None
    assert current_content_type(out) is None
    assert b"Host: localhost\r\n" in out
    assert b"Content-Length: 44\r\n" in out
    assert out.endswith(b"--B--\r\n")


def test_duplicate_keeps_both_headers_in_order():
    out = duplicate_content_type(REQUEST, "application/json")
    assert out is not None
    assert out.count(b"Content-Type:") == 2
    first = out.index(b"Content-Type: multipart/form-data")
    second = out.index(b"Content-Type: application/json")
    assert first < second


def test_copy_takes_the_type_from_a_donor_request():
    donor = swap_content_type(REQUEST, "application/xml; charset=utf-8")
    out = copy_content_type(REQUEST, donor)
    assert current_content_type(out) == "application/xml; charset=utf-8"


def test_body_is_never_touched_by_any_operation():
    body = REQUEST[REQUEST.index(b"\r\n\r\n") :]
    for out in (
        swap_content_type(REQUEST, "text/plain"),
        drop_content_type(REQUEST),
        duplicate_content_type(REQUEST, "text/plain"),
    ):
        assert out.endswith(body)


# ---- bare type -----------------------------------------------------------


def test_bare_type_strips_parameters_and_case():
    assert bare_type("MULTIPART/FORM-DATA; boundary=B") == "multipart/form-data"
    assert bare_type("  application/json ; charset=utf-8") == "application/json"


# ---- variants come from the packs ----------------------------------------


def test_declared_types_are_rendered_from_the_grammar():
    """Not a constant in the module: a frozen list cannot carry a citation."""
    packs = {
        name: load_packs([f"grammars/{name}.yaml"])
        for name in ("multipart-core", "json-core", "xml-core", "urlencoded-core")
    }
    types = declared_types(packs)
    values = {t.value for t in types}
    assert "application/json" in values
    assert "application/xml" in values
    assert "application/x-www-form-urlencoded" in values
    assert any(v.startswith("multipart/form-data") for v in values)
    # every one is attributable to a rule
    for t in types:
        assert t.pack
        assert t.citation


def test_declared_types_reach_the_rarer_alternatives():
    """Alternatives are probability weighted; one draw would miss most."""
    packs = {"xml-core": load_packs(["grammars/xml-core.yaml"])}
    few = {t.value for t in declared_types(packs, samples=1)}
    many = {t.value for t in declared_types(packs, samples=24)}
    assert len(many) > len(few)


def test_variants_cover_declared_absent_and_duplicate():
    types = [
        DeclaredType(value="application/json", pack="json-core", rfc="8259"),
        DeclaredType(value="text/plain", pack="urlencoded-core", rfc="2045"),
    ]
    out = variants(REQUEST, types)
    kinds = {v.kind for v in out}
    assert kinds == {"declared", "absent", "duplicate"}
    assert any(v.declared == ABSENT for v in out)
    assert all(v.payload for v in out)


def test_the_requests_own_type_is_not_a_column():
    """It is the baseline the matrix is read against, not a variant of itself."""
    types = [DeclaredType(value="multipart/form-data; boundary=B", pack="p")]
    out = variants(REQUEST, types, VariantPlan(include_absent=False, include_duplicate=False))
    assert out == []


def test_plan_can_switch_off_the_structural_variants():
    types = [DeclaredType(value="application/json", pack="json-core")]
    out = variants(
        REQUEST, types, VariantPlan(include_absent=False, include_duplicate=False)
    )
    assert [v.kind for v in out] == ["declared"]


def test_every_variant_carries_its_provenance():
    packs = {"json-core": load_packs(["grammars/json-core.yaml"])}
    out = variants(REQUEST, declared_types(packs))
    declared = [v for v in out if v.kind == "declared"]
    assert declared
    for variant in declared:
        assert variant.source is not None
        assert variant.notes  # the citation
