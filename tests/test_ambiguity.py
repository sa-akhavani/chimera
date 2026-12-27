"""The deterministic half of ambiguity hunting -- no API call."""

import pytest

from chimera.brain.ambiguity import (
    Ambiguity,
    Reading,
    conflict_pairs,
    rank,
    scan,
    scan_corpus,
    verify_quotes,
)
from chimera.brain.corpus import RfcDoc, RfcEntry, load_index


def doc(text: str, number: str = "9999", status: str = "current") -> RfcDoc:
    return RfcDoc(number=number, title="t", topic="x", status=status,
                  text=text, sections=[])


def test_permissive_keyword_is_found():
    text = (
        "5.  Something\n\n"
        "   A sender SHOULD include the field when the value is known, but a\n"
        "   recipient that does not understand it can proceed regardless.\n"
    )
    found = scan(doc(text))
    assert len(found) == 1
    assert found[0].kind == "permissive"
    assert found[0].keyword == "SHOULD"
    assert found[0].section == "5"


def test_must_alone_is_not_flagged():
    """MUST is where implementations agree; flagging it would bury the signal."""
    text = (
        "5.  Something\n\n"
        "   A sender MUST include the field, and a recipient MUST reject any\n"
        "   message in which it is absent or malformed in any way at all.\n"
    )
    assert scan(doc(text)) == []


def test_vague_phrase_without_keyword_is_found():
    text = (
        "3.  Handling\n\n"
        "   Behaviour when the parameter appears twice is undefined, and has\n"
        "   been left that way for historical reasons across revisions.\n"
    )
    found = scan(doc(text))
    assert len(found) == 1
    assert found[0].kind == "vague"


def test_both_signals_rank_highest():
    text = (
        "4.  Mixed\n\n"
        "   An implementation MAY normalise the value, though the result is\n"
        "   unspecified and kept for compatibility with earlier senders.\n"
    )
    found = scan(doc(text))
    assert found[0].kind == "permissive+vague"


def test_short_paragraphs_are_skipped():
    """A line like 'MAY' on its own is a table cell, not a clause."""
    assert scan(doc("5.  S\n\n   MAY\n")) == []


def test_page_furniture_is_dropped():
    text = (
        "5.  Something\n\n"
        "RFC 9999                   Some Title                   July 2015\n\n"
        "   A sender SHOULD include the field whenever it is reasonably able\n"
        "   to determine an appropriate value for it.\n"
    )
    found = scan(doc(text))
    assert len(found) == 1
    assert "RFC 9999" not in found[0].text


def test_rank_prefers_permissive_vague_then_superseded():
    text_both = ("1.  A\n\n   An implementation MAY do this, though the outcome\n"
                 "   is unspecified in every published revision of the text.\n")
    text_plain = ("1.  B\n\n   An implementation SHOULD do this whenever it is\n"
                  "   able to determine that doing so is appropriate here.\n")
    candidates = (
        scan(doc(text_plain, number="1", status="current"))
        + scan(doc(text_both, number="2", status="obsoleted"))
    )
    ordered = rank(candidates, 2)
    assert ordered[0].rfc == "2", "permissive+vague should outrank plain permissive"


def test_rank_spreads_across_rfcs():
    """One verbose document must not crowd out the rest."""
    para = ("1.  A\n\n   An implementation SHOULD do this thing whenever it is\n"
            "   able to work out that doing so would be appropriate.\n")
    candidates = []
    for number in ("1", "2", "3"):
        candidates.extend(scan(doc(para * 8, number=number)))
    chosen = rank(candidates, 6)
    assert len({c.rfc for c in chosen}) == 3


# ---- quote verification --------------------------------------------------


def ambiguity(clause: str) -> Ambiguity:
    return Ambiguity(
        rfc="1", section="1", clause=clause, why_ambiguous="w",
        readings=[Reading("a", "b", "c"), Reading("d", "e", "f")],
        discriminating_input="x", affects_first_field=True, confidence="high",
    )


def test_faithful_quote_verifies_across_rewrapping():
    supplied = "   A sender SHOULD include the field when\n   the value is known.\n"
    a = ambiguity("A sender SHOULD include the field when the value is known.")
    verify_quotes([a], supplied)
    assert a.quote_verified


def test_fabricated_quote_is_caught():
    """The failure mode that would quietly corrupt a paper."""
    supplied = "   A sender SHOULD include the field when the value is known.\n"
    a = ambiguity("A recipient MUST reject any message lacking the field entirely.")
    verify_quotes([a], supplied)
    assert not a.quote_verified


def test_short_quote_is_not_accepted_as_evidence():
    a = ambiguity("SHOULD")
    verify_quotes([a], "a paragraph containing SHOULD somewhere inside it")
    assert not a.quote_verified


# ---- conflict pairing ----------------------------------------------------


def test_conflict_pairs_cross_current_and_superseded():
    entries = [
        RfcEntry("7303", "new", "xml", "current", "", []),
        RfcEntry("3023", "old", "xml", "obsoleted", "", []),
        RfcEntry("2376", "older", "xml", "obsoleted", "", []),
        RfcEntry("8259", "json", "json", "current", "", []),
    ]
    pairs = conflict_pairs(entries)
    numbers = {(n.number, o.number) for n, o in pairs}
    assert ("7303", "3023") in numbers
    assert ("7303", "2376") in numbers
    # No cross-topic pairing: 8259 has no superseded sibling in this set.
    assert all(n.topic == o.topic for n, o in pairs)


@pytest.mark.parametrize("topic", ["multipart", "xml", "json"])
def test_real_corpus_yields_candidates(topic):
    """Guards against a scanner that silently matches nothing after an edit."""
    entries = load_index()
    if not any(e.cache_path().exists() for e in entries if e.topic == topic):
        pytest.skip("corpus not fetched")
    report = scan_corpus(entries, topics=[topic])
    assert len(report) > 0
