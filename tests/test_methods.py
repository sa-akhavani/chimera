"""Method interchangeability: byte-exact swapping."""

from chimera.methods import current_method, swap_method, variants

REQ = (
    b"POST /chimera HTTP/1.1\r\n"
    b"Host: localhost\r\n"
    b"Content-Type: multipart/form-data; boundary=b\r\n"
    b"\r\n"
    b"--b--\r\n"
)


def test_swap_changes_only_the_method():
    swapped = swap_method(REQ, b"GET")
    assert swapped.startswith(b"GET /chimera HTTP/1.1\r\n")
    # Everything after the method token is identical, byte for byte.
    assert swapped[len(b"GET") :] == REQ[len(b"POST") :]


def test_swap_preserves_body_exactly():
    for method in (b"TRACE", b"QUERY", b"get", b""):
        swapped = swap_method(REQ, method)
        assert swapped.endswith(b"\r\n\r\n--b--\r\n")


def test_current_method_read_back():
    assert current_method(REQ) == b"POST"
    assert current_method(swap_method(REQ, b"PATCH")) == b"PATCH"


def test_empty_method_is_representable():
    """An empty method token must be sendable: a parser that accepts it is a
    finding, and refusing to generate it would hide that."""
    swapped = swap_method(REQ, b"")
    assert swapped.startswith(b" /chimera HTTP/1.1")


def test_malformed_request_line_is_not_repaired():
    """A mutated input with no request line must return None, not a guess."""
    assert swap_method(b"garbage-with-no-line-break", b"GET") is None


def test_lf_only_request_line_handled():
    lf_only = b"POST /x HTTP/1.1\nHost: h\n\n"
    swapped = swap_method(lf_only, b"PUT")
    assert swapped == b"PUT /x HTTP/1.1\nHost: h\n\n"


def test_variants_exclude_the_baseline_method():
    produced = variants(REQ, exclude=b"POST")
    assert all(v.method != b"POST" for v in produced)


def test_variants_cover_the_three_groups():
    produced = variants(REQ, include_extension=True, include_edges=True)
    kinds = {v.kind for v in produced}
    assert kinds == {"registered", "extension", "edge"}


def test_edges_include_case_and_whitespace_variants():
    produced = {v.method for v in variants(REQ, include_edges=True)}
    # RFC 9110 §9.1 makes methods case-sensitive, so 'get' must be generated.
    assert b"get" in produced
    assert b"POST " in produced
    assert b"POST\x00" in produced


def test_every_variant_is_byte_exact_after_the_method():
    tail = REQ[len(b"POST") :]
    for variant in variants(REQ, exclude=b"POST"):
        assert variant.payload[len(variant.method) :] == tail
