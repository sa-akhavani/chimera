"""Stability classification and the minimizer's reduction logic.

Both are exercised against a fake fleet rather than real witnesses: the point is
the decision logic, and a test that needs twenty containers up is a test nobody
runs.
"""

import pytest

from chimera.oracle.minimize import _ddmin, _Probe, _split
from chimera.oracle.stability import StabilityResult, stability_note

# ---- stability classification -------------------------------------------


def test_fully_reproduced_is_stable():
    r = StabilityResult(attempts=3, matches=3)
    assert r.is_stable and not r.is_flaky and not r.is_spurious
    assert r.label() == "stable 3/3"


def test_partially_reproduced_is_flaky_not_noise():
    """A parser answering differently for identical bytes is its own finding."""
    r = StabilityResult(attempts=5, matches=2)
    assert r.is_flaky and not r.is_stable and not r.is_spurious
    assert "FLAKY" in r.label()
    assert r.ratio == pytest.approx(0.4)


def test_never_reproduced_is_spurious():
    r = StabilityResult(attempts=3, matches=0)
    assert r.is_spurious and not r.is_stable and not r.is_flaky


def test_note_names_the_other_signatures_seen():
    r = StabilityResult(
        attempts=3, matches=1, signatures=["want", "other-a", "other-b"]
    )
    note = stability_note(r, "want")
    assert "1/3" in note
    assert "other-a" in note


def test_spurious_note_says_load_rather_than_parser():
    r = StabilityResult(attempts=3, matches=0, signatures=["x", "x", "x"])
    note = stability_note(r, "want")
    assert "never reproduced" in note


# ---- ddmin ---------------------------------------------------------------


class FakeProbe:
    """Holds the invariant iff every required unit is still present."""

    def __init__(self, required: set[bytes], budget: int = 10_000):
        self.required = required
        self.budget = budget
        self.count = 0

    @property
    def exhausted(self) -> bool:
        return self.count >= self.budget

    async def holds(self, payload: bytes) -> bool:
        if not payload:
            return False
        if self.exhausted:
            return False
        self.count += 1
        return all(unit in payload for unit in self.required)


@pytest.mark.asyncio
async def test_ddmin_finds_the_single_required_unit():
    units = [bytes([c]) for c in b"abcdeXfghij"]
    probe = FakeProbe({b"X"})
    kept = await _ddmin(units, b"", probe)
    assert b"".join(kept) == b"X"


@pytest.mark.asyncio
async def test_ddmin_keeps_all_required_units():
    units = [bytes([c]) for c in b"aXbcYdef"]
    probe = FakeProbe({b"X", b"Y"})
    kept = b"".join(await _ddmin(units, b"", probe))
    assert b"X" in kept and b"Y" in kept
    assert len(kept) <= 4, f"did not reduce enough: {kept!r}"


@pytest.mark.asyncio
async def test_ddmin_works_on_lines():
    lines = [b"keep-me", b"drop-1", b"drop-2", b"drop-3"]
    probe = FakeProbe({b"keep-me"})
    kept = await _ddmin(lines, b"\r\n", probe)
    assert kept == [b"keep-me"]


@pytest.mark.asyncio
async def test_ddmin_respects_the_probe_budget():
    """Unbudgeted, ddmin is quadratic -- on real inputs that is minutes."""
    units = [bytes([c]) for c in bytes(range(60))]
    probe = FakeProbe({bytes([30])}, budget=5)
    await _ddmin(units, b"", probe)
    assert probe.count <= 5


@pytest.mark.asyncio
async def test_ddmin_returns_input_when_nothing_is_removable():
    units = [b"a", b"b", b"c"]
    probe = FakeProbe({b"a", b"b", b"c"})
    assert await _ddmin(units, b"", probe) == units


def test_split_never_loses_units():
    units = [bytes([i]) for i in range(17)]
    for n in (1, 2, 3, 4, 8, 17, 40):
        chunks = _split(units, n)
        assert [u for c in chunks for u in c] == units


def test_probe_budget_includes_a_wall_clock():
    """A probe count says nothing about probes that spend a second each."""
    probe = _Probe(
        endpoints=[], signature="s", finding_class=None, canary_name="n",
        canary_value="v", transport=None, reportable=(), parsers={},
        class_only=False, budget=1000, deadline=0.0,
    )
    assert probe.exhausted, "a deadline in the past must exhaust the budget"
