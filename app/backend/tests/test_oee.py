"""Tests for oee.py. Run from app/backend:  uv run pytest -v"""

from datetime import datetime, timedelta, timezone

import pytest

from factory import MACHINE_TYPES
from oee import (
    MachineOEE,
    Sample,
    StateEvent,
    availability,
    cycle_counts,
    line_oee,
    machine_oee,
    performance,
    state_durations,
)

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
WINDOW = timedelta(minutes=10)
START = NOW - WINDOW


def ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


def event(minutes_ago: float, state: str) -> StateEvent:
    return StateEvent(at=ago(minutes_ago), state=state)


def sample(minutes_ago: float, throughput: float) -> Sample:
    return Sample(at=ago(minutes_ago), throughput=throughput)


def machine(availability, performance, quality, coverage=1.0) -> MachineOEE:
    return MachineOEE(
        availability=availability,
        performance=performance,
        quality=quality,
        oee=None,
        coverage=coverage,
        good=0,
        bad=0,
    )


# --- Availability -------------------------------------------------------------------------------


def test_idle_whole_window():
    result = machine_oee("die-saw", [event(10, "idle")], [], NOW, WINDOW)

    assert result.availability == 1.0
    assert result.performance is None
    assert result.quality is None
    assert result.oee is None
    assert result.coverage == 1.0


def test_state_from_before_window_counts():
    states = [event(20, "idle"), event(15, "fault")]

    assert state_durations(states, START, NOW) == {"fault": 600.0}
    result = machine_oee("die-saw", states, [], NOW, WINDOW)
    assert result.availability == 0.0
    assert result.coverage == 1.0


def test_half_window_in_maintenance():
    states = [event(10, "idle"), event(5, "maintenance")]

    durations = state_durations(states, START, NOW)
    assert durations == {"idle": 300.0, "maintenance": 300.0}
    assert availability(durations) == 0.5


def test_off_is_excluded_from_window():
    states = [event(10, "off"), event(5, "idle")]

    durations = state_durations(states, START, NOW)
    assert durations == {"off": 300.0, "idle": 300.0}
    assert availability(durations) == 1.0


def test_only_off_has_no_availability():
    assert availability({"off": 600.0}) is None


# --- Quality ------------------------------------------------------------------------------------


def test_quality_counts_good_and_bad_cycles():
    states = [
        event(9, "running"), event(8, "idle"),
        event(7, "running"), event(6, "idle"),
        event(5, "running"), event(4, "fault"),
    ]

    assert cycle_counts(states, START, NOW) == (2, 1)
    assert machine_oee("die-saw", states, [], NOW, WINDOW).quality == pytest.approx(2 / 3)


def test_running_to_maintenance_is_not_counted():
    states = [event(5, "running"), event(4, "maintenance")]

    assert cycle_counts(states, START, NOW) == (0, 0)
    assert machine_oee("die-saw", states, [], NOW, WINDOW).quality is None


def test_cycle_started_before_window_counts():
    assert cycle_counts([event(12, "running"), event(8, "idle")], START, NOW) == (1, 0)


def test_cycle_entirely_before_window_is_ignored():
    assert cycle_counts([event(15, "running"), event(12, "idle")], START, NOW) == (0, 0)


# --- Performance --------------------------------------------------------------------------------


def test_performance_ignores_zero_throughput():
    samples = [sample(8, 0), sample(6, 180), sample(4, 0), sample(2, 240)]

    assert performance("mold-press", samples, START, NOW) == pytest.approx(0.875)


def test_performance_ignores_samples_before_window():
    samples = [sample(15, 240), sample(2, 120)]

    assert performance("mold-press", samples, START, NOW) == pytest.approx(0.5)


def test_performance_without_running_samples_is_none():
    assert performance("mold-press", [sample(5, 0), sample(3, 0)], START, NOW) is None
    assert performance("mold-press", [], START, NOW) is None


def test_performance_window_is_open_at_start_closed_at_end():
    samples = [sample(10, 240), sample(0, 120)]

    assert performance("mold-press", samples, START, NOW) == pytest.approx(0.5)


# --- Machine OEE --------------------------------------------------------------------------------


def test_coverage_with_short_history():
    result = machine_oee("die-saw", [event(2, "running")], [], NOW, WINDOW)

    assert result.coverage == pytest.approx(0.2)
    assert result.availability == 1.0


def test_machine_oee_end_to_end():
    states = [
        event(9, "running"), event(8, "idle"),
        event(7, "running"), event(6, "fault"), event(5, "idle"),
    ]
    samples = [sample(8.5, 180), sample(6.5, 240)]

    result = machine_oee("mold-press", states, samples, NOW, WINDOW)

    assert result.availability == pytest.approx(8 / 9)
    assert result.performance == pytest.approx(0.875)
    assert result.quality == 0.5
    assert result.oee == pytest.approx(8 / 9 * 0.875 * 0.5)
    assert result.coverage == pytest.approx(0.9)
    assert (result.good, result.bad) == (1, 1)


# --- Line OEE -----------------------------------------------------------------------------------


def test_line_aggregates_min_average_product():
    machines = {t: machine(0.9, 0.8, 0.99) for t in MACHINE_TYPES}
    machines["mold-press"] = machine(0.5, 0.6, 0.95, coverage=0.4)

    result = line_oee(machines)

    assert result.availability == 0.5
    assert result.performance == pytest.approx((4 * 0.8 + 0.6) / 5)
    assert result.quality == pytest.approx(0.99**4 * 0.95)
    assert result.oee == pytest.approx(result.availability * result.performance * result.quality)
    assert result.coverage == 0.4
    assert result.missing == []


def test_line_missing_machine_makes_line_none():
    machines = {t: machine(0.9, 0.8, 0.99) for t in MACHINE_TYPES if t != "trim-form"}

    result = line_oee(machines)

    assert result.availability is None
    assert result.performance is None
    assert result.quality is None
    assert result.oee is None
    assert result.coverage == 0.0
    assert result.missing == ["trim-form"]


def test_line_none_component_blanks_only_that_component():
    machines = {t: machine(0.9, 0.8, 0.99) for t in MACHINE_TYPES}
    machines["die-saw"] = machine(0.9, 0.8, None)

    result = line_oee(machines)

    assert result.availability == 0.9
    assert result.performance == pytest.approx(0.8)
    assert result.quality is None
    assert result.oee is None
