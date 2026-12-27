"""What happened to a command after we sent it: sent -> accepted -> moved the line.

The factory never acknowledges a command, so "accepted" is inferred from telemetry: after a
cmd/start, the machine's setpoint-following sensor or its running throughput shifts. Which
sensor follows the settings was observed in the recordings (e.g. die-saw rpm 20300 -> 23600
after rpm 22500 was sent); it is not stated in the factory reference.

Pure functions: no clock, no store. The caller passes readings and times.
"""

import statistics
from datetime import datetime, timedelta

from pydantic import BaseModel

from factory import MachineType

SETTLE = timedelta(seconds=10)  # ignore readings right after sending: the machine is changing over
ACCEPT_WINDOW = timedelta(seconds=60)  # how long after settling we look for a shift
MIN_READINGS = 3  # readings needed on each side to call a shift
SHIFT_SD = 3.0  # a shift must exceed this many standard deviations of the "before" readings
FULL_COVERAGE = 0.999  # a measurement is only comparable once every line has a full window of data
SHIFT_REL = 0.02  # ... and this fraction of the "before" mean, so a very quiet sensor doesn't trigger on noise

TRACKED_SENSOR: dict[str, str] = {
    "die-saw": "rpm",
    "die-bonder": "pressure",
    "wire-bonder": "bondForce",
    "mold-press": "pressure",
    "trim-form": "stampForce",
}


class Reading(BaseModel, frozen=True):
    at: datetime  # our receive time, so it compares with the command's sent_at
    sensors: dict[str, float]


class Signal(BaseModel, frozen=True):
    mean: float
    sd: float
    n: int


class Measurement(BaseModel, frozen=True):
    line_oee: float | None  # our line
    fleet_oee: float | None  # the other lines' average: the control
    performance: float | None  # the commanded machine's speed: what settings mostly change
    coverage: float  # least-covered line: below FULL_COVERAGE the OEE values were still warming up


class Command(BaseModel):
    machine_type: MachineType
    params: dict[str, float]
    sent_at: datetime
    signals_before: dict[str, Signal]  # signal name -> its readings in the minute before sending
    oee_before: Measurement
    oee_after: Measurement | None = None  # taken once, a full window after sending, then frozen
    accepted: bool | None = None  # None while still waiting for evidence
    evidence: str | None = None


def signal_values(machine_type: str, readings: list[Reading]) -> dict[str, list[float]]:
    """The signals that respond to new settings: the tracked sensor, and throughput while running."""
    tracked = TRACKED_SENSOR[machine_type]
    values: dict[str, list[float]] = {tracked: [], "throughput": []}
    for reading in readings:
        if tracked in reading.sensors:
            values[tracked].append(reading.sensors[tracked])
        if reading.sensors.get("throughput", 0.0) > 0:
            values["throughput"].append(reading.sensors["throughput"])
    return values


def summarize(machine_type: str, readings: list[Reading]) -> dict[str, Signal]:
    return {
        name: Signal(mean=statistics.fmean(v), sd=statistics.pstdev(v), n=len(v))
        for name, v in signal_values(machine_type, readings).items()
        if v
    }


def check_accepted(command: Command, readings: list[Reading], now: datetime) -> tuple[bool | None, str | None]:
    """(accepted, evidence). None while there's not enough evidence yet and the window is open."""
    start, end = command.sent_at + SETTLE, command.sent_at + SETTLE + ACCEPT_WINDOW
    after = summarize(command.machine_type, [r for r in readings if start <= r.at <= end])
    for name, before in command.signals_before.items():
        now_ = after.get(name)
        if before.n < MIN_READINGS or now_ is None or now_.n < MIN_READINGS:
            continue
        threshold = max(SHIFT_SD * before.sd, SHIFT_REL * abs(before.mean))
        if abs(now_.mean - before.mean) > threshold:
            return True, f"{name} {before.mean:.5g} → {now_.mean:.5g}"
    if now < end:
        return None, None
    if not after:
        return False, "no telemetry after the command"
    if not command.signals_before:
        return False, "no readings from before the command to compare with"
    return False, "no sensor change: the settings may match what it ran before"


def after_is_due(command: Command, now: datetime, window: timedelta, current: Measurement) -> bool:
    """Take the 'after' measurement once a full window has passed since sending, and only from
    complete data (a restart in between means waiting until the window is full again)."""
    return (
        command.oee_after is None
        and now >= command.sent_at + window
        and current.coverage >= FULL_COVERAGE
    )


def fleet_oee(line_oees: dict[str, float | None], our_line: str) -> float | None:
    """Average OEE of the other lines: the control for 'did our change move the line?'"""
    others = [oee for line_id, oee in line_oees.items() if line_id != our_line and oee is not None]
    return statistics.fmean(others) if others else None
