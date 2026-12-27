"""Tests for optimizer.py. Run from app/backend:  uv run pytest -v"""

from datetime import UTC, datetime, timedelta

import pytest

from oee import Sample, StateEvent
from optimizer import FIRST_STEP, MIN_GAIN, Score, Search, score_machine

START = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
END = START + timedelta(minutes=5)
RANGES = {"rpm": (15000.0, 30000.0), "bladeSpeed": (10.0, 100.0)}
MIDPOINTS = {"rpm": 22500.0, "bladeSpeed": 55.0}


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


def cycles(count: int, start: float = 0, length: float = 20) -> list[StateEvent]:
    events = []
    for i in range(count):
        events.append(StateEvent(at=at(start + i * length), state="running"))
        events.append(StateEvent(at=at(start + i * length + length / 2), state="idle"))
    return events


def running_samples(throughput: float, count: int = 10) -> list[Sample]:
    return [Sample(at=at(5 + 5 * i), throughput=throughput) for i in range(count)]


def score(value: float) -> Score:
    return Score(value=value, availability=1.0, performance=value, quality=1.0, running=10)


def measured_search() -> Search:
    search = Search.begin("die-saw", RANGES, MIDPOINTS)
    search.next_trial(1)
    search.report(score(0.80))
    return search


# --- score_machine ------------------------------------------------------------------------------

def test_score_machine_running_normally():
    # Given
    states, samples = cycles(10), running_samples(360)

    # When
    result = score_machine("die-saw", states, samples, START, END)

    # Then
    assert result.performance == pytest.approx(360 / 450)
    assert result.value == pytest.approx(360 / 450)


def test_score_machine_with_scheduled_maintenance_in_window():
    # Given
    states = cycles(5) + [StateEvent(at=at(100), state="maintenance"), StateEvent(at=at(190), state="idle")]
    states += cycles(5, start=200)
    samples = running_samples(360)

    # When
    result = score_machine("die-saw", states, samples, START, END)

    # Then
    assert result.availability == 1.0


def test_score_machine_with_a_fault_in_window():
    # Given
    states = cycles(5) + [StateEvent(at=at(100), state="running"), StateEvent(at=at(110), state="fault"),
                          StateEvent(at=at(170), state="idle")]
    samples = running_samples(360)

    # When
    result = score_machine("die-saw", states, samples, START, END)

    # Then
    assert result.availability < 1.0
    assert result.quality == pytest.approx(5 / 6)


def test_score_machine_with_too_few_running_readings():
    # Given
    states, samples = cycles(10), running_samples(360, count=2)

    # When
    result = score_machine("die-saw", states, samples, START, END)

    # Then
    assert result is None


# --- Search -------------------------------------------------------------------------------------

def test_search_first_trial():
    # Given
    search = Search.begin("die-saw", RANGES, MIDPOINTS)

    # When
    trial = search.next_trial(1)

    # Then
    assert trial.params == MIDPOINTS
    assert trial.param is None


def test_search_trial_after_baseline():
    # Given
    search = measured_search()

    # When
    trial = search.next_trial(2)

    # Then
    assert trial.params == {"rpm": 22500 + FIRST_STEP * 15000, "bladeSpeed": 55.0}


def test_search_candidate_clearly_better():
    # Given
    search = measured_search()
    search.next_trial(2)

    # When
    search.report(score(0.80 + 2 * MIN_GAIN))

    # Then
    assert search.best["rpm"] == 22500 + FIRST_STEP * 15000
    assert search.next_trial(3).params["rpm"] == 30000


def test_search_candidate_better_only_within_noise():
    # Given
    search = measured_search()
    search.next_trial(2)

    # When
    search.report(score(0.80 + MIN_GAIN / 2))

    # Then
    assert search.best == MIDPOINTS
    assert search.next_trial(3).params["rpm"] == 22500 - FIRST_STEP * 15000


def test_search_both_directions_worse():
    # Given
    search = measured_search()
    search.next_trial(2)
    search.report(score(0.70))
    search.next_trial(3)

    # When
    search.report(score(0.70))

    # Then
    assert search.steps["rpm"] == FIRST_STEP / 2
    assert search.next_trial(4).param == "bladeSpeed"


def test_search_parameter_without_effect():
    # Given
    search = measured_search()
    search.next_trial(2)
    search.report(score(0.80))
    search.next_trial(3)

    # When
    search.report(score(0.80))

    # Then
    assert search.inert == ["rpm"]


def test_search_improved_then_worse_in_same_direction():
    # Given
    search = measured_search()
    search.next_trial(2)
    search.report(score(0.85))
    search.next_trial(3)

    # When
    search.report(score(0.75))

    # Then
    assert search.steps["rpm"] == FIRST_STEP / 2
    assert search.next_trial(4).param == "bladeSpeed"


def test_search_value_at_edge_of_range():
    # Given
    search = Search.begin("die-saw", RANGES, {"rpm": 30000.0, "bladeSpeed": 55.0})
    search.next_trial(1)
    search.report(score(0.80))

    # When
    trial = search.next_trial(2)

    # Then
    assert trial.params["rpm"] == 30000 - FIRST_STEP * 15000


def test_search_trial_with_too_little_data():
    # Given
    search = measured_search()
    first = search.next_trial(2)

    # When
    search.report(None)

    # Then
    assert search.next_trial(3) is first


def test_search_nothing_improves_any_parameter():
    # Given
    search = measured_search()
    worse = 0.70

    # When
    rounds = 0
    while (trial := search.next_trial(rounds + 2)) is not None:
        search.report(score(worse))
        rounds += 1

    # Then
    assert search.done
    assert search.best == MIDPOINTS
    assert rounds == 16


def converged_at_band_edge() -> Search:
    search = Search.begin("die-saw", {"rpm": (15000.0, 30000.0)}, {"rpm": 22500.0})
    results = {22500.0: 0.80, 26250.0: 0.70, 18750.0: 0.90, 15000.0: 0.70,
               20625.0: 0.90, 16875.0: 0.80, 19687.5: 0.90, 17812.5: 0.90}
    while (trial := search.next_trial(1)) is not None and not trial.centring:
        search.report(score(results.get(trial.params["rpm"], 0.80)))
    return search


# --- Search: centring ---------------------------------------------------------------------------

def test_search_converged_at_edge_of_good_band():
    # Given
    search = converged_at_band_edge()

    # When
    trial = search.pending

    # Then
    assert search.best["rpm"] == 18750.0
    assert trial.centring
    assert trial.params["rpm"] == (17812.5 + 20625.0) / 2


def test_search_centre_of_band_as_good():
    # Given
    search = converged_at_band_edge()

    # When
    search.report(score(0.90))

    # Then
    assert search.best["rpm"] == (17812.5 + 20625.0) / 2
    assert search.next_trial(2) is None


def test_search_centre_of_band_worse():
    # Given
    search = converged_at_band_edge()

    # When
    search.report(score(0.80))

    # Then
    assert search.best["rpm"] == 18750.0
    assert search.next_trial(2) is None
