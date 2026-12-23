"""OEE calculation: pure functions over a machine's recent history.

No MQTT, no web, no clock: `now` is always passed in, so tests control time completely.
Rules come from FACTORY_REFERENCE.md, section "OEE Reference".
"""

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


class MachineOEE(BaseModel):
    model_config = ConfigDict(frozen=True)

    availability: float | None  # None = no scheduled (non-"off") time known in the window
    performance: float | None  # None = no throughput > 0 readings in the window
    quality: float | None  # None = no good or bad cycle completed in the window
    oee: float | None  # None if any of the three is None
    coverage: float  # 0..1: share of the window for which we know the machine's state
    good: int  # running -> idle transitions in the window
    bad: int  # running -> fault transitions in the window


class LineOEE(BaseModel):
    model_config = ConfigDict(frozen=True)

    availability: float | None  # min across the 5 machines
    performance: float | None  # average across the 5 machines
    quality: float | None  # product across the 5 machines (rolled throughput yield)
    oee: float | None
    coverage: float  # min across the 5 machines: the line is only as trustworthy as its worst
    missing: list[str]  # machine types with no data at all


# --- Building blocks: fill these in -------------------------------------------------------------
#
# All functions assume `states` and `samples` are sorted by `at`, oldest first, and may contain
# entries from before the window (the caller keeps a little extra history for exactly that).


def state_durations(states: list[StateEvent], start: datetime, end: datetime) -> dict[str, float]:
    """Seconds spent in each state within [start, end].

    Example: idle at 10:00, fault at 10:03, window 10:01-10:06 -> {"idle": 120, "fault": 180}

    TODO:
      1. Each event's state lasts until the next event's `at` (the last one lasts until `end`).
      2. Clip every such interval to [start, end]; skip it if nothing is left.
      3. An event before `start` still counts: it tells you the state AT `start`
         (reference: "use the most recent event before the window").
      4. Time before the first event is unknown: it belongs to no state, so the sum of the
         result can be less than the window. That gap is what `coverage` reports.
    """
    raise NotImplementedError


def availability(durations: dict[str, float]) -> float | None:
    """(scheduled time - downtime) / scheduled time.

    TODO:
      - scheduled = all known time except "off" (off = not scheduled, excluded from the window)
      - downtime  = time in DOWNTIME_STATES (fault, maintenance, emergency-stop)
      - return None if scheduled is 0
    """
    raise NotImplementedError


def performance(machine_type: str, samples: list[Sample], start: datetime, end: datetime) -> float | None:
    """avg(throughput of readings with throughput > 0 in [start, end]) / IDEAL_THROUGHPUT.

    TODO:
      - use only samples inside the window AND with throughput > 0
        (do not match them against the current state: telemetry and state are not in sync)
      - return None if there are none
      - think about it: should you cap the result at 1.0? What would > 1.0 mean?
    """
    raise NotImplementedError


def cycle_counts(states: list[StateEvent], start: datetime, end: datetime) -> tuple[int, int]:
    """(good, bad) cycles completed in [start, end].

    TODO:
      - good: a "running" event followed by an "idle" event
      - bad:  a "running" event followed by a "fault" event
      - running -> maintenance (or anything else) counts as neither
      - count a transition by the time of its DESTINATION event: it must be inside the window,
        even if the "running" event before it is not
    """
    raise NotImplementedError


# --- Composition --------------------------------------------------------------------------------


def machine_oee(
    machine_type: str,
    states: list[StateEvent],
    samples: list[Sample],
    now: datetime,
    window: timedelta = WINDOW,
) -> MachineOEE:
    """OEE for one machine over [now - window, now].

    TODO: call the four building blocks above and assemble a MachineOEE:
      - quality = good / (good + bad), None if good + bad == 0
      - oee = A * P * Q, None if any of them is None
      - coverage = known seconds / window seconds
    """
    raise NotImplementedError


def line_oee(machines: dict[str, MachineOEE]) -> LineOEE:
    """Roll five machines up to one line figure. `machines` is keyed by machine type.

    TODO:
      - missing = every type in MACHINE_TYPES not in `machines`
      - availability = min, performance = average, quality = product
      - if a machine is missing or its value is None, the line value is None:
        never quietly drop a machine, that makes a broken line look healthy
      - coverage = min of the machines' coverage (0.0 if any machine is missing)
    """
    raise NotImplementedError


# Silence "unused import" until you use them in the bodies above.
_ = (DOWNTIME_STATES, IDEAL_THROUGHPUT, MACHINE_TYPES)
