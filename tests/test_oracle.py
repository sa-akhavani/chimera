"""Oracle: verdict classification and differential detection."""

from chimera.oracle import FindingClass, Verdict, analyse, judge
from chimera.oracle.verdict import WitnessVerdict
from chimera.transport.raw import Delivery, Response

CANARY_NAME = "chimera_f1"
CANARY_VALUE = "chimera_v1"


def resp(witness: str, fields=None, parse_error=None, delivery=Delivery.JSON, status=200):
    report = None
    if delivery is Delivery.JSON:
        report = {
            "witness": witness,
            "fields": fields if fields is not None else [],
            "parse_error": parse_error,
        }
    return Response(witness=witness, delivery=delivery, status_code=status, report=report)


def canary_field():
    return [{"name": CANARY_NAME, "value": CANARY_VALUE, "kind": "text"}]


def test_canary_recovered_is_success():
    verdict = judge(resp("a", canary_field()), CANARY_NAME, CANARY_VALUE)
    assert verdict.verdict is Verdict.ACCEPT_CANARY
    assert verdict.verdict.is_success


def test_renamed_vs_mangled_are_distinct():
    renamed = judge(
        resp("a", [{"name": "other", "value": CANARY_VALUE, "kind": "text"}]),
        CANARY_NAME, CANARY_VALUE,
    )
    assert renamed.verdict is Verdict.ACCEPT_RENAMED

    mangled = judge(
        resp("a", [{"name": CANARY_NAME, "value": "truncated", "kind": "text"}]),
        CANARY_NAME, CANARY_VALUE,
    )
    assert mangled.verdict is Verdict.ACCEPT_MANGLED


def test_reordered_detected():
    fields = [{"name": "decoy", "value": "d", "kind": "text"}] + canary_field()
    verdict = judge(resp("a", fields), CANARY_NAME, CANARY_VALUE)
    assert verdict.verdict is Verdict.ACCEPT_REORDERED


def test_app_vs_server_rejection_distinguished():
    app = judge(resp("a", [], parse_error="boundary not found"), CANARY_NAME, CANARY_VALUE)
    assert app.verdict is Verdict.REJECT_APP
    assert app.parse_error == "boundary not found"

    server = judge(resp("a", delivery=Delivery.NON_JSON, status=400), CANARY_NAME, CANARY_VALUE)
    assert server.verdict is Verdict.REJECT_SERVER


def test_down_is_not_a_result():
    verdict = judge(resp("a", delivery=Delivery.REFUSED), CANARY_NAME, CANARY_VALUE)
    assert verdict.verdict is Verdict.DOWN
    assert not verdict.verdict.is_usable


def test_hang_separate_from_rejection():
    verdict = judge(resp("a", delivery=Delivery.TIMEOUT), CANARY_NAME, CANARY_VALUE)
    assert verdict.verdict is Verdict.HANG


# ---- differential analysis ------------------------------------------------


def vd(witness, verdict, first=None):
    return WitnessVerdict(witness=witness, verdict=verdict, first_field=first)


def test_unanimous_is_not_a_finding():
    verdicts = {
        t: vd(t, Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE))
        for t in ("a", "b", "c")
    }
    assert analyse(verdicts).finding_class is FindingClass.NONE


def test_split_accept_detected():
    verdicts = {
        "a": vd("a", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "b": vd("b", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "c": vd("c", Verdict.REJECT_APP),
    }
    assert analyse(verdicts).finding_class is FindingClass.SPLIT_ACCEPT


def test_content_disagreement_outranks_split():
    """Two parsers accepting and disagreeing is the most valuable class, so it
    must win even when a rejection is also present."""
    verdicts = {
        "a": vd("a", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "b": vd("b", Verdict.ACCEPT_MANGLED, (CANARY_NAME, "something-else")),
        "c": vd("c", Verdict.REJECT_APP),
    }
    assert analyse(verdicts).finding_class is FindingClass.CONTENT_DISAGREEMENT


def test_liveness_outranks_everything():
    verdicts = {
        "a": vd("a", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "b": vd("b", Verdict.HANG),
        "c": vd("c", Verdict.REJECT_APP),
    }
    assert analyse(verdicts).finding_class is FindingClass.LIVENESS


def test_down_witnesses_excluded_not_counted():
    verdicts = {
        "a": vd("a", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "b": vd("b", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "dead": vd("dead", Verdict.DOWN),
    }
    diff = analyse(verdicts)
    assert diff.finding_class is FindingClass.NONE
    assert any("down" in n for n in diff.notes)


def test_signature_is_stable_and_discriminating():
    base = {
        "a": vd("a", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "b": vd("b", Verdict.REJECT_APP),
        "c": vd("c", Verdict.REJECT_APP),
    }
    other = {
        "a": vd("a", Verdict.REJECT_APP),
        "b": vd("b", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "c": vd("c", Verdict.REJECT_APP),
    }
    assert analyse(base).signature == analyse(dict(base)).signature
    assert analyse(base).signature != analyse(other).signature


def test_lone_reject_is_opt_in():
    verdicts = {
        "a": vd("a", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "b": vd("b", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "c": vd("c", Verdict.REJECT_APP),
    }
    # Not in DEFAULT_REPORTABLE, and SPLIT_ACCEPT takes precedence anyway.
    diff = analyse(verdicts, reportable=(FindingClass.LONE_REJECT,))
    assert diff.finding_class is FindingClass.NONE


# ---- parser independence (defect 1.2) ------------------------------------


def test_parser_split_collapses_shared_parsers():
    """go-gin and go-nethttp are both mime/multipart: two witnesses, one parser."""
    verdicts = {
        "go-gin": vd("go-gin", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "go-nethttp": vd("go-nethttp", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "py-flask": vd("py-flask", Verdict.REJECT_APP),
        "py-django": vd("py-django", Verdict.REJECT_APP),
    }
    parsers = {
        "go-gin": "mime/multipart",
        "go-nethttp": "mime/multipart",
        "py-flask": "werkzeug.formparser",
        "py-django": "django.multipartparser",
    }
    diff = analyse(verdicts, parsers=parsers)
    assert diff.finding_class is FindingClass.SPLIT_ACCEPT
    assert diff.accepting_parsers() == ["mime/multipart"]
    assert len(diff.rejecting_parsers()) == 2
    assert diff.independence() == (3, 4), "3 parsers across 4 witnesses"
    assert any("only 3" in n for n in diff.notes)


def test_same_parser_both_sides_is_framework_glue():
    """If every parser appears on both sides, the split is glue, not parsing."""
    verdicts = {
        "go-gin": vd("go-gin", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "go-nethttp": vd("go-nethttp", Verdict.REJECT_APP),
    }
    parsers = {"go-gin": "mime/multipart", "go-nethttp": "mime/multipart"}
    diff = analyse(verdicts, parsers=parsers)
    assert diff.is_single_parser_split()
    assert any("framework glue" in n for n in diff.notes)


def test_distinct_parsers_both_sides_is_not_glue():
    verdicts = {
        "go-gin": vd("go-gin", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "py-flask": vd("py-flask", Verdict.REJECT_APP),
    }
    parsers = {"go-gin": "mime/multipart", "py-flask": "werkzeug.formparser"}
    assert not analyse(verdicts, parsers=parsers).is_single_parser_split()


def test_parsers_are_optional_and_change_no_classification():
    verdicts = {
        "a": vd("a", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "b": vd("b", Verdict.REJECT_APP),
        "c": vd("c", Verdict.REJECT_APP),
    }
    with_parsers = analyse(verdicts, parsers={"a": "p1", "b": "p2", "c": "p3"})
    without = analyse(verdicts)
    assert with_parsers.finding_class is without.finding_class
    assert with_parsers.signature == without.signature


def test_summary_shows_both_counts():
    verdicts = {
        "go-gin": vd("go-gin", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "go-nethttp": vd("go-nethttp", Verdict.ACCEPT_CANARY, (CANARY_NAME, CANARY_VALUE)),
        "py-flask": vd("py-flask", Verdict.REJECT_APP),
    }
    parsers = {
        "go-gin": "mime/multipart",
        "go-nethttp": "mime/multipart",
        "py-flask": "werkzeug",
    }
    summary = analyse(verdicts, parsers=parsers).summary()
    assert "accept=2" in summary
    assert "parsers 1v1" in summary
