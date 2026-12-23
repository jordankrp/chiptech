"""Tests for oee.py. Run from app/backend:  uv run pytest -v

Pattern: build a tiny history with the helpers, pick `NOW`, assert on the result.
Test 1 is written as an example; turn each skipped test into a real one, then make it pass.
"""

from datetime import datetime, timedelta, timezone

import pytest

from oee import Sample, StateEvent, machine_oee

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
WINDOW = timedelta(minutes=10)  # round numbers in tests; production uses oee.WINDOW (5 min)


def ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


def ev(minutes_ago: float, state: str) -> StateEvent:
    return StateEvent(at=ago(minutes_ago), state=state)


def sample(minutes_ago: float, throughput: float) -> Sample:
    return Sample(at=ago(minutes_ago), throughput=throughput)


# --- Example ------------------------------------------------------------------------------------


def test_idle_whole_window():
    result = machine_oee("die-saw", [ev(10, "idle")], [], NOW, WINDOW)

    assert result.availability == 1.0
    assert result.performance is None  # no throughput > 0 readings
    assert result.quality is None  # no completed cycles
    assert result.oee is None
    assert result.coverage == 1.0


# --- Your turn ----------------------------------------------------------------------------------


@pytest.mark.skip("TODO")
def test_state_from_before_window_counts():
    # fault at 15 min ago, nothing since, window 10 min -> availability 0.0, coverage 1.0
    ...


@pytest.mark.skip("TODO")
def test_half_window_in_maintenance():
    # idle at 10 min ago, maintenance at 5 min ago -> availability 0.5
    ...


@pytest.mark.skip("TODO")
def test_off_is_excluded_from_window():
    # off at 10 min ago, idle at 5 min ago -> availability 1.0 (not 0.5)
    ...


@pytest.mark.skip("TODO")
def test_quality_counts_good_and_bad_cycles():
    # running/idle, running/idle, running/fault -> good 2, bad 1, quality 2/3
    ...


@pytest.mark.skip("TODO")
def test_running_to_maintenance_is_not_counted():
    # running -> maintenance -> good 0, bad 0, quality None
    ...


@pytest.mark.skip("TODO")
def test_performance_ignores_zero_throughput():
    # mold-press samples [0, 180, 0, 240] -> performance (180 + 240) / 2 / 240 = 0.875
    # tip: compare floats with pytest.approx(0.875)
    ...


@pytest.mark.skip("TODO")
def test_coverage_with_short_history():
    # first event 2 min ago in a 10 min window -> coverage 0.2
    ...


@pytest.mark.skip("TODO")
def test_line_missing_machine_makes_line_none():
    # line_oee with only 4 machine types -> availability/performance/quality/oee None,
    # missing == ["<the absent type>"]
    ...
