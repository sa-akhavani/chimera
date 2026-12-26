"""Oracle: verdict classification and differential detection."""

from chimera.oracle import FindingClass, Verdict, analyse, judge
from chimera.oracle.verdict import TargetVerdict
from chimera.transport.raw import Delivery, Response

CANARY_NAME = "chimera_f1"
CANARY_VALUE = "chimera_v1"


def resp(target: str, fields=None, parse_error=None, delivery=Delivery.JSON, status=200):
    report = None
    if delivery is Delivery.JSON:
        report = {
            "target": target,
            "fields": fields if fields is not None else [],
            "parse_error": parse_error,
        }
    return Response(target=target, delivery=delivery, status_code=status, report=report)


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


def vd(target, verdict, first=None):
    return TargetVerdict(target=target, verdict=verdict, first_field=first)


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


def test_down_targets_excluded_not_counted():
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
