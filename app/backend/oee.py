"""
OEE calculation based on a machine's recent history.
"""

import math
from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict

from factory import DOWNTIME_STATES, IDEAL_THROUGHPUT, MACHINE_TYPES, MachineState

WINDOW = timedelta(minutes=5)


class StateEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    at: datetime  # the machine's own timestamp from the state message
    state: MachineState


class Sample(BaseModel):
    model_config = ConfigDict(frozen=True)

    at: datetime  # the machine's own timestamp from the telemetry message
    throughput: float  # cycles/hour


class MachineMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    availability: float | None  # None = no scheduled (non-"off") time known in the window
    performance: float | None  # None = no throughput > 0 readings in the window
    quality: float | None  # None = no good or bad cycle completed in the window
    oee: float | None  # None if any of the three is None
    coverage: float  # 0..1: share of the window for which we know the machine's state
    good: int  # running -> idle transitions in the window
    bad: int  # running -> fault transitions in the window


class LineMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    availability: float | None  # min across the 5 machines
    performance: float | None  # average across the 5 machines
    quality: float | None  # product across the 5 machines (rolled throughput yield)
    oee: float | None
    coverage: float  # min across the 5 machines: the line is only as trustworthy as its worst
    missing: list[str]  # machine types with no data at all


def state_durations(states: list[StateEvent], start: datetime, end: datetime) -> dict[str, float]:
    """Seconds spent in each state within [start, end].

    Example: idle at 10:00, fault at 10:03, window 10:01-10:06 -> {"idle": 120, "fault": 180}
    """
    durations: dict[str, float] = {}
    for index, event in enumerate(states):
        interval_start = max(event.at, start)
        interval_end = min(states[index+1].at, end) if index + 1 < len(states) else end
        if interval_end > interval_start:
            durations[event.state] = durations.get(event.state, 0.0) + (interval_end - interval_start).total_seconds() 
    return durations

def availability(durations: dict[str, float]) -> float | None:
    scheduled = sum(seconds for state, seconds in durations.items() if state != "off")
    downtime = sum(seconds for state, seconds in durations.items() if state in DOWNTIME_STATES)
    if scheduled == 0:
        return None
    return (scheduled - downtime) / scheduled


def performance(machine_type: str, samples: list[Sample], start: datetime, end: datetime) -> float | None:
    """avg(throughput of readings with throughput > 0 in [start, end]) / IDEAL_THROUGHPUT"""

    running = [sample.throughput for sample in samples if start < sample.at <= end and sample.throughput > 0]

    if not running:
        return
    
    return (sum(running) / len(running)) / IDEAL_THROUGHPUT[machine_type]


def cycle_counts(states: list[StateEvent], start: datetime, end: datetime) -> tuple[int, int]:
    """(good, bad) cycles completed in [start, end].

      - good: a "running" event followed by an "idle" event
      - bad:  a "running" event followed by a "fault" event
      - running -> maintenance (or anything else) counts as neither
    """
    good = 0
    bad = 0
    
    for current, following in zip(states, states[1:]):
        if current.state == "running" and start < following.at <= end:
            if following.state == "idle":
                good += 1
            elif following.state == "fault":
                bad += 1

    return (good, bad)


# --- Composition --------------------------------------------------------------------------------


def machine_oee(
    machine_type: str,
    states: list[StateEvent],
    samples: list[Sample],
    now: datetime,
    window: timedelta = WINDOW,
) -> MachineMetrics:
    """OEE for one machine over [now - window, now]."""
    start = now - window
    durations = state_durations(states, start, now)

    A = availability(durations)
    P = performance(machine_type, samples, start, now)
    good, bad = cycle_counts(states, start, now)
    Q = good / (good + bad) if good + bad != 0 else None

    oee = A * P * Q if A is not None and P is not None and Q is not None else None
    coverage = sum(durations.values()) / window.total_seconds()

    return MachineMetrics(
        availability=A,
        performance=P,
        quality=Q,
        oee=oee,
        coverage=coverage,
        good=good,
        bad=bad,
    )


def line_oee(machines: dict[str, MachineMetrics]) -> LineMetrics:
    """Roll five machines up to one line figure."""
    missing = [t for t in MACHINE_TYPES if t not in machines]

    def values(field: str) -> list[float] | None:
        """That field for all five machines, or None if any of them can't provide it."""
        found = [getattr(machines[t], field) for t in MACHINE_TYPES if t in machines]
        return None if missing or None in found else found

    a, p, q = values("availability"), values("performance"), values("quality")

    A = min(a) if a else None
    P = sum(p) / len(p) if p else None
    Q = math.prod(q) if q else None
    oee = A * P * Q if A is not None and P is not None and Q is not None else None

    coverage = 0.0 if missing else min(m.coverage for m in machines.values())

    return LineMetrics(
        availability=A,
        performance=P,
        quality=Q,
        oee=oee,
        coverage=coverage,
        missing=missing,
    )
