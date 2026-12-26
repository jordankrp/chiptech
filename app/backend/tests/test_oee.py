"""Tests for oee.py. Run from app/backend:  uv run pytest -v"""

from datetime import datetime, timedelta, timezone

import pytest

from factory import MACHINE_TYPES
from oee import (
    MachineMetrics,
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


def machine(availability, performance, quality, coverage=1.0) -> MachineMetrics:
    return MachineMetrics(
        availability=availability,
        performance=performance,
        quality=quality,
        oee=None,
        coverage=coverage,
        good=0,
        bad=0,
    )


# --- State durations ----------------------------------------------------------------------------


def test_state_durations_fault_started_before_window():
    states = [event(20, "idle"), event(15, "fault")]

    durations = state_durations(states, START, NOW)

    assert durations == {"fault": 600.0}


def test_state_durations_idle_then_maintenance_halfway():
    states = [event(10, "idle"), event(5, "maintenance")]

    durations = state_durations(states, START, NOW)

    assert durations == {"idle": 300.0, "maintenance": 300.0}


def test_state_durations_off_then_idle_halfway():
    states = [event(10, "off"), event(5, "idle")]

    durations = state_durations(states, START, NOW)

    assert durations == {"off": 300.0, "idle": 300.0}


# --- Availability -------------------------------------------------------------------------------


def test_availability_half_idle_half_maintenance():
    durations = {"idle": 300.0, "maintenance": 300.0}

    result = availability(durations)

    assert result == 0.5


def test_availability_half_off_half_idle():
    durations = {"off": 300.0, "idle": 300.0}

    result = availability(durations)

    assert result == 1.0


def test_availability_only_off():
    durations = {"off": 600.0}

    result = availability(durations)

    assert result is None


# --- Cycle counts -------------------------------------------------------------------------------


def test_cycle_counts_two_completed_cycles_and_one_fault():
    states = [
        event(9, "running"), event(8, "idle"),
        event(7, "running"), event(6, "idle"),
        event(5, "running"), event(4, "fault"),
    ]

    result = cycle_counts(states, START, NOW)

    assert result == (2, 1)


def test_cycle_counts_running_then_maintenance():
    states = [event(5, "running"), event(4, "maintenance")]

    result = cycle_counts(states, START, NOW)

    assert result == (0, 0)


def test_cycle_counts_cycle_started_before_window():
    states = [event(12, "running"), event(8, "idle")]

    result = cycle_counts(states, START, NOW)

    assert result == (1, 0)


def test_cycle_counts_cycle_entirely_before_window():
    states = [event(15, "running"), event(12, "idle")]

    result = cycle_counts(states, START, NOW)

    assert result == (0, 0)


# --- Performance --------------------------------------------------------------------------------


def test_performance_running_samples_mixed_with_zero_throughput():
    samples = [sample(8, 0), sample(6, 180), sample(4, 0), sample(2, 240)]

    result = performance("mold-press", samples, START, NOW)

    assert result == pytest.approx(0.875)


def test_performance_sample_before_window():
    samples = [sample(15, 240), sample(2, 120)]

    result = performance("mold-press", samples, START, NOW)

    assert result == pytest.approx(0.5)


def test_performance_only_zero_throughput_samples():
    samples = [sample(5, 0), sample(3, 0)]

    result = performance("mold-press", samples, START, NOW)

    assert result is None


def test_performance_no_samples():
    samples = []

    result = performance("mold-press", samples, START, NOW)

    assert result is None


def test_performance_samples_on_window_boundaries():
    samples = [sample(10, 240), sample(0, 120)]

    result = performance("mold-press", samples, START, NOW)

    assert result == pytest.approx(0.5)


# --- Machine OEE --------------------------------------------------------------------------------


def test_machine_oee_idle_for_whole_window():
    states = [event(10, "idle")]

    result = machine_oee("die-saw", states, [], NOW, WINDOW)

    assert result.availability == 1.0
    assert result.performance is None
    assert result.quality is None
    assert result.oee is None
    assert result.coverage == 1.0


def test_machine_oee_fault_started_before_window():
    states = [event(20, "idle"), event(15, "fault")]

    result = machine_oee("die-saw", states, [], NOW, WINDOW)

    assert result.availability == 0.0
    assert result.coverage == 1.0


def test_machine_oee_two_completed_cycles_and_one_fault():
    states = [
        event(9, "running"), event(8, "idle"),
        event(7, "running"), event(6, "idle"),
        event(5, "running"), event(4, "fault"),
    ]

    result = machine_oee("die-saw", states, [], NOW, WINDOW)

    assert result.quality == pytest.approx(2 / 3)


def test_machine_oee_running_then_maintenance():
    states = [event(5, "running"), event(4, "maintenance")]

    result = machine_oee("die-saw", states, [], NOW, WINDOW)

    assert result.quality is None


def test_machine_oee_short_history():
    states = [event(2, "running")]

    result = machine_oee("die-saw", states, [], NOW, WINDOW)

    assert result.coverage == pytest.approx(0.2)
    assert result.availability == 1.0


def test_machine_oee_cycles_faults_and_samples():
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


def test_line_oee_one_weak_machine():
    machines = {t: machine(0.9, 0.8, 0.99) for t in MACHINE_TYPES}
    machines["mold-press"] = machine(0.5, 0.6, 0.95, coverage=0.4)

    result = line_oee(machines)

    assert result.availability == 0.5
    assert result.performance == pytest.approx((4 * 0.8 + 0.6) / 5)
    assert result.quality == pytest.approx(0.99**4 * 0.95)
    assert result.oee == pytest.approx(result.availability * result.performance * result.quality)
    assert result.coverage == 0.4
    assert result.missing == []


def test_line_oee_missing_machine():
    machines = {t: machine(0.9, 0.8, 0.99) for t in MACHINE_TYPES if t != "trim-form"}

    result = line_oee(machines)

    assert result.availability is None
    assert result.performance is None
    assert result.quality is None
    assert result.oee is None
    assert result.coverage == 0.0
    assert result.missing == ["trim-form"]


def test_line_oee_machine_without_quality():
    machines = {t: machine(0.9, 0.8, 0.99) for t in MACHINE_TYPES}
    machines["die-saw"] = machine(0.9, 0.8, None)

    result = line_oee(machines)

    assert result.availability == 0.9
    assert result.performance == pytest.approx(0.8)
    assert result.quality is None
    assert result.oee is None
