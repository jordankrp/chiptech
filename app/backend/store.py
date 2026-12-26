"""In-memory state of the factory: latest values plus bounded history per machine, and the
per-line OEE view built from it.

No MQTT, no web, no clock: every method takes the time as an argument, so tests control it.
"""

import bisect
from collections import deque
from datetime import datetime, timedelta

from pydantic import BaseModel, Field

from commands import Reading
from factory import MACHINE_TYPES, MachineState, MachineType, StateMessage, TelemetryMessage
from oee import WINDOW, LineMetrics, MachineMetrics, Sample, StateEvent, line_oee, machine_oee

KEEP = WINDOW + timedelta(minutes=1)  # history kept per machine: the window plus a margin
STALE_AFTER = timedelta(seconds=15)  # three missed telemetry messages (one every 5 s)


class Machine(BaseModel):
    line_id: str
    machine_type: MachineType
    state: MachineState | None = None
    state_since: datetime | None = None
    sensors: dict[str, float] = Field(default_factory=dict)
    last_seen: datetime | None = None  # our clock: when we last heard from it at all
    states: deque[StateEvent] = Field(default_factory=deque)  # sorted by `at`
    samples: deque[Sample] = Field(default_factory=deque)  # sorted by `at`
    readings: deque[Reading] = Field(default_factory=deque)  # all sensors, by our receive time


class MachineStatus(BaseModel):
    machine_type: MachineType
    state: MachineState | None
    state_since: datetime | None
    sensors: dict[str, float]
    last_seen: datetime | None
    stale: bool
    metrics: MachineMetrics


class LineStatus(BaseModel):
    line_id: str
    stale: bool  # any machine stale or missing
    metrics: LineMetrics
    machines: list[MachineStatus]


def trim(machine: Machine, cutoff: datetime) -> None:
    """Drop history older than `cutoff`, but keep the newest state event at or before it:
    that event is the machine's state at the start of the window."""
    while len(machine.states) >= 2 and machine.states[1].at <= cutoff:
        machine.states.popleft()
    while machine.samples and machine.samples[0].at < cutoff:
        machine.samples.popleft()
    while machine.readings and machine.readings[0].at < cutoff:
        machine.readings.popleft()


def insert_sorted(history: deque, item) -> bool:
    """Insert keeping `history` sorted by `at`. Returns False for an exact duplicate
    (QoS 1 means a message can be delivered twice)."""
    if item in history:
        return False
    if not history or history[-1].at <= item.at:
        history.append(item)  # the normal case: messages arrive in order
    else:
        bisect.insort(history, item, key=lambda x: x.at)
    return True


def worst_first(line: LineStatus) -> tuple:
    oee = line.metrics.oee
    return (oee is not None, oee or 0.0, line.line_id)


class Store:
    def __init__(self, window: timedelta = WINDOW, keep: timedelta = KEEP,
                 stale_after: timedelta = STALE_AFTER):
        self.window = window
        self.keep = keep
        self.stale_after = stale_after
        self.lines: dict[str, dict[str, Machine]] = {}  # line_id -> machine_type -> Machine

    def machine(self, line_id: str, machine_type: MachineType) -> Machine:
        line = self.lines.setdefault(line_id, {})
        if machine_type not in line:
            line[machine_type] = Machine(line_id=line_id, machine_type=machine_type)
        return line[machine_type]

    def add_state(self, msg: StateMessage, received_at: datetime) -> None:
        machine = self.machine(msg.lineId, msg.machineType)
        event = StateEvent(at=msg.timestamp, state=msg.state)
        if insert_sorted(machine.states, event) and machine.states[-1] is event:
            machine.state, machine.state_since = msg.state, msg.timestamp
        machine.last_seen = received_at
        trim(machine, received_at - self.keep)

    def add_telemetry(self, msg: TelemetryMessage, received_at: datetime) -> None:
        machine = self.machine(msg.lineId, msg.machineType)
        sample = Sample(at=msg.timestamp, throughput=msg.sensors.get("throughput", 0.0))
        if insert_sorted(machine.samples, sample):
            machine.readings.append(Reading(at=received_at, sensors=msg.sensors))
            if machine.samples[-1] is sample:
                machine.sensors = msg.sensors
        machine.last_seen = received_at
        trim(machine, received_at - self.keep)

    def is_stale(self, machine: Machine, now: datetime) -> bool:
        return machine.last_seen is None or now - machine.last_seen > self.stale_after

    def snapshot(self, now: datetime) -> list[LineStatus]:
        """Every line with its OEE, worst first. Lines without an OEE yet come first of all:
        unknown is a reason to look into."""
        lines = []
        for line_id, machines in self.lines.items():
            machine_statuses = [
                MachineStatus(
                    machine_type=m.machine_type,
                    state=m.state,
                    state_since=m.state_since,
                    sensors=m.sensors,
                    last_seen=m.last_seen,
                    stale=self.is_stale(m, now),
                    metrics=machine_oee(
                        m.machine_type, list(m.states), list(m.samples), now, self.window
                    ),
                )
                for m in (machines[t] for t in MACHINE_TYPES if t in machines)  # line order
            ]
            line_metrics = line_oee({m.machine_type: m.metrics for m in machine_statuses})
            lines.append(LineStatus(
                line_id=line_id,
                stale=bool(line_metrics.missing) or any(m.stale for m in machine_statuses),
                metrics=line_metrics,
                machines=machine_statuses,
            ))
        return sorted(lines, key=worst_first)
