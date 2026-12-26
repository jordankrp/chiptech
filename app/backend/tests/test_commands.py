"""Tests for commands.py. Run from app/backend:  uv run pytest -v"""

from datetime import UTC, datetime, timedelta

import pytest

from commands import Command, Reading, check_accepted, fleet_oee, summarize

SENT = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return SENT + timedelta(seconds=seconds)


def readings(rpm: float, throughput: float, start: float, count: int = 6, noise: float = 50) -> list[Reading]:
    return [
        Reading(at=at(start + 5 * i), sensors={"rpm": rpm + (noise if i % 2 else -noise), "throughput": throughput})
        for i in range(count)
    ]


def command(before: list[Reading]) -> Command:
    return Command(
        machine_type="die-saw", params={"rpm": 22500}, sent_at=SENT,
        line_oee_before=0.6, fleet_oee_before=0.64, before=summarize("die-saw", before),
    )


# --- check_accepted -----------------------------------------------------------------------------

def test_check_accepted_tracked_sensor_shifts_after_command():
    # Given
    cmd = command(readings(rpm=20300, throughput=334, start=-60))
    after = readings(rpm=23600, throughput=334, start=15)

    # When
    accepted, evidence = check_accepted(cmd, after, now=at(45))

    # Then
    assert accepted is True
    assert evidence.startswith("rpm")


def test_check_accepted_only_throughput_shifts_after_command():
    # Given
    cmd = command(readings(rpm=20300, throughput=334, start=-60))
    after = readings(rpm=20300, throughput=387, start=15)

    # When
    accepted, evidence = check_accepted(cmd, after, now=at(45))

    # Then
    assert accepted is True
    assert evidence.startswith("throughput")


def test_check_accepted_sensors_unchanged_while_window_open():
    # Given
    cmd = command(readings(rpm=20300, throughput=334, start=-60))
    after = readings(rpm=20300, throughput=334, start=15)

    # When
    accepted, evidence = check_accepted(cmd, after, now=at(45))

    # Then
    assert accepted is None
    assert evidence is None


def test_check_accepted_sensors_unchanged_after_window():
    # Given
    cmd = command(readings(rpm=20300, throughput=334, start=-60))
    after = readings(rpm=20300, throughput=334, start=15, count=12)

    # When
    accepted, evidence = check_accepted(cmd, after, now=at(80))

    # Then
    assert accepted is False
    assert evidence.startswith("no sensor change")


def test_check_accepted_no_telemetry_after_window():
    # Given
    cmd = command(readings(rpm=20300, throughput=334, start=-60))

    # When
    accepted, evidence = check_accepted(cmd, [], now=at(80))

    # Then
    assert accepted is False
    assert evidence == "no telemetry after the command"


def test_check_accepted_readings_during_settling():
    # Given
    cmd = command(readings(rpm=20300, throughput=334, start=-60))
    during_settling = readings(rpm=23600, throughput=387, start=0, count=2)

    # When
    accepted, _ = check_accepted(cmd, during_settling, now=at(9))

    # Then
    assert accepted is None


def test_check_accepted_noisy_sensor_without_real_shift():
    # Given
    cmd = command(readings(rpm=20300, throughput=334, start=-60, noise=400))
    after = readings(rpm=20500, throughput=334, start=15, noise=400)

    # When
    accepted, _ = check_accepted(cmd, after, now=at(45))

    # Then
    assert accepted is None


def test_check_accepted_no_readings_before_command():
    # Given
    cmd = command([])
    after = readings(rpm=23600, throughput=387, start=15, count=12)

    # When
    accepted, evidence = check_accepted(cmd, after, now=at(80))

    # Then
    assert accepted is False
    assert evidence.startswith("no readings from before")


# --- fleet_oee ----------------------------------------------------------------------------------

def test_fleet_oee_with_our_line_and_a_line_without_oee():
    # Given
    oees = {"line8": 0.9, "line1": 0.6, "line2": 0.7, "line3": None}

    # When
    result = fleet_oee(oees, our_line="line8")

    # Then
    assert result == pytest.approx(0.65)


def test_fleet_oee_no_other_line_has_oee():
    # Given
    oees = {"line8": 0.9, "line1": None}

    # When
    result = fleet_oee(oees, our_line="line8")

    # Then
    assert result is None
