"""Tests for store.py. Run from app/backend:  uv run pytest -v"""

from datetime import UTC, datetime, timedelta

from factory import IDEAL_THROUGHPUT, MACHINE_TYPES, StateMessage, TelemetryMessage
from store import Store

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def ago(minutes: float = 0, seconds: float = 0) -> datetime:
    return NOW - timedelta(minutes=minutes, seconds=seconds)


def state_msg(state: str, at: datetime, line: str = "line8", machine: str = "die-saw"):
    return StateMessage(
        machineId=f"{machine}-x", lineId=line, machineType=machine,
        state=state, timestamp=at, uptime_seconds=0,
    )


def telemetry_msg(throughput: float, at: datetime, line: str = "line8", machine: str = "die-saw"):
    return TelemetryMessage(
        machineId=f"{machine}-x", lineId=line, machineType=machine,
        timestamp=at, sensors={"throughput": throughput, "temperature": 40.0},
    )


def fill_line(store: Store, line: str, speed: float) -> None:
    for machine in MACHINE_TYPES:
        store.add_state(state_msg("running", ago(4), line, machine), ago(4))
        store.add_telemetry(
            telemetry_msg(IDEAL_THROUGHPUT[machine] * speed, ago(3.5), line, machine), ago(3.5)
        )
        store.add_state(state_msg("idle", ago(3), line, machine), ago(3))
        store.add_telemetry(telemetry_msg(0, ago(0, 5), line, machine), ago(0, 5))


# --- Ingesting messages -------------------------------------------------------------------------


def test_first_state_message_for_unknown_machine():
    store = Store()

    store.add_state(state_msg("running", ago(1)), ago(1))

    machine = store.lines["line8"]["die-saw"]
    assert machine.state == "running"
    assert machine.state_since == ago(1)
    assert machine.last_seen == ago(1)
    assert len(machine.states) == 1


def test_telemetry_message():
    store = Store()

    store.add_telemetry(telemetry_msg(300, ago(0, 10)), ago(0, 9))

    machine = store.lines["line8"]["die-saw"]
    assert machine.sensors == {"throughput": 300, "temperature": 40.0}
    assert machine.last_seen == ago(0, 9)
    assert [s.throughput for s in machine.samples] == [300]


def test_duplicate_state_message():
    store = Store()
    store.add_state(state_msg("running", ago(1)), ago(1))

    store.add_state(state_msg("running", ago(1)), ago(0, 50))

    assert len(store.lines["line8"]["die-saw"].states) == 1


def test_state_message_arriving_out_of_order():
    store = Store()
    store.add_state(state_msg("idle", ago(1)), ago(1))

    store.add_state(state_msg("running", ago(2)), ago(0, 55))

    machine = store.lines["line8"]["die-saw"]
    assert [e.state for e in machine.states] == ["running", "idle"]
    assert machine.state == "idle"


def test_telemetry_arriving_out_of_order():
    store = Store()
    store.add_telemetry(telemetry_msg(300, ago(0, 5)), ago(0, 5))

    store.add_telemetry(telemetry_msg(200, ago(0, 10)), ago(0, 4))

    machine = store.lines["line8"]["die-saw"]
    assert [s.throughput for s in machine.samples] == [200, 300]
    assert machine.sensors["throughput"] == 300


# --- Bounded history ----------------------------------------------------------------------------


def test_history_older_than_retention():
    store = Store(keep=timedelta(minutes=6))
    store.add_state(state_msg("running", ago(10)), ago(10))
    store.add_state(state_msg("idle", ago(9)), ago(9))
    store.add_telemetry(telemetry_msg(300, ago(9)), ago(9))
    store.add_state(state_msg("running", ago(2)), ago(2))

    store.add_telemetry(telemetry_msg(310, ago(0)), ago(0))

    machine = store.lines["line8"]["die-saw"]
    assert [e.state for e in machine.states] == ["idle", "running"]
    assert [s.throughput for s in machine.samples] == [310]


def test_state_unchanged_for_longer_than_retention():
    store = Store(keep=timedelta(minutes=6))
    store.add_state(state_msg("running", ago(30)), ago(30))
    store.add_state(state_msg("fault", ago(20)), ago(20))

    store.add_telemetry(telemetry_msg(0, ago(0)), ago(0))

    assert [e.state for e in store.lines["line8"]["die-saw"].states] == ["fault"]


# --- Snapshot -----------------------------------------------------------------------------------


def test_machine_silent_beyond_stale_threshold():
    store = Store()
    store.add_state(state_msg("idle", ago(0, 20)), ago(0, 20))

    lines = store.snapshot(NOW)

    assert lines[0].machines[0].stale is True


def test_machine_heard_from_recently():
    store = Store()
    store.add_state(state_msg("idle", ago(0, 5)), ago(0, 5))

    lines = store.snapshot(NOW)

    assert lines[0].machines[0].stale is False


def test_line_with_all_machines_reporting():
    store = Store()
    fill_line(store, "line8", speed=0.8)

    [line] = store.snapshot(NOW)

    assert line.stale is False
    assert [m.machine_type for m in line.machines] == list(MACHINE_TYPES)
    assert line.metrics.availability == 1.0
    assert abs(line.metrics.performance - 0.8) < 1e-9
    assert line.metrics.quality == 1.0
    assert abs(line.metrics.coverage - 0.8) < 1e-9


def test_line_with_a_machine_never_heard_from():
    store = Store()
    store.add_state(state_msg("idle", ago(0, 5)), ago(0, 5))

    [line] = store.snapshot(NOW)

    assert line.stale is True
    assert line.metrics.oee is None
    assert "trim-form" in line.metrics.missing


def test_lines_with_different_oee():
    store = Store()
    fill_line(store, "line1", speed=0.9)
    fill_line(store, "line2", speed=0.6)
    fill_line(store, "line3", speed=0.75)

    lines = store.snapshot(NOW)

    assert [line.line_id for line in lines] == ["line2", "line3", "line1"]


def test_line_without_oee_among_lines_with_oee():
    store = Store()
    fill_line(store, "line1", speed=0.5)
    store.add_state(state_msg("idle", ago(0, 5), line="line9"), ago(0, 5))

    lines = store.snapshot(NOW)

    assert [line.line_id for line in lines] == ["line9", "line1"]
