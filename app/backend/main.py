"""Wiring: MQTT in -> in-memory store -> WebSocket out, plus the command endpoint.

Run from this folder:  uv run uvicorn main:app
(Only one process may hold the line8 client id: a second one kicks the first.)
"""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.staticfiles import StaticFiles

from broker import Broker, load_config
from commands import Command, check_accepted, fleet_oee, summarize
from factory import MACHINE_TYPES, PARAM_RANGES, StateMessage, TelemetryMessage, validate_start_command
from store import LineStatus, Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("backend")

PUSH_INTERVAL_S = 1.0
BEFORE = timedelta(seconds=60)  # sensor readings before a command, to compare against after

store = Store()
clients: set[WebSocket] = set()

# Optional raw recording: RECORD_PATH=recordings/x.jsonl appends every message we receive
# and every command we send, one JSON object per line, for offline analysis and test fixtures.
RECORD_PATH = os.environ.get("RECORD_PATH")
recording = open(RECORD_PATH, "a", buffering=1) if RECORD_PATH else None  # line-buffered


def record(topic: str, data: dict, direction: str) -> None:
    if recording:
        rx = datetime.now(UTC).isoformat()
        recording.write(json.dumps({"rx": rx, "dir": direction, "topic": topic, "data": data}) + "\n")


# The last command sent to each of our machines, kept on disk so a restart doesn't lose the
# before/after comparison or the values to pre-fill the form with.
COMMANDS_PATH = Path(__file__).resolve().parent / "recordings" / "commands.json"


def load_commands() -> dict[str, Command]:
    if not COMMANDS_PATH.exists():
        return {}
    data = json.loads(COMMANDS_PATH.read_text())
    return {machine_type: Command.model_validate(c) for machine_type, c in data.items()}


def save_commands() -> None:
    COMMANDS_PATH.parent.mkdir(exist_ok=True)
    COMMANDS_PATH.write_text(json.dumps({t: c.model_dump(mode="json") for t, c in commands.items()}, indent=1))


commands = load_commands()


def our_readings(machine_type: str):
    machine = store.lines.get(broker.line_id, {}).get(machine_type)
    return list(machine.readings) if machine else []


def line_oees(lines: list[LineStatus]) -> dict[str, float | None]:
    return {line.line_id: line.metrics.oee for line in lines}


def command_statuses(lines: list[LineStatus], now: datetime) -> list[dict]:
    """Each command with its acceptance (decided from telemetry, then frozen) and OEE now."""
    oees = line_oees(lines)
    changed = False
    for command in commands.values():
        if command.accepted is None:
            command.accepted, command.evidence = check_accepted(command, our_readings(command.machine_type), now)
            changed |= command.accepted is not None
    if changed:
        save_commands()
    return [
        {**command.model_dump(), "line_oee_now": oees.get(broker.line_id), "fleet_oee_now": fleet_oee(oees, broker.line_id)}
        for command in sorted(commands.values(), key=lambda c: MACHINE_TYPES.index(c.machine_type))
    ]


def on_message(topic: str, data: dict) -> None:
    """Called by the broker for every MQTT message. Raising here drops just this message."""
    record(topic, data, "in")  # before validation, so malformed messages are kept too
    if topic.endswith("/state"):
        store.add_state(StateMessage.model_validate(data), datetime.now(UTC))
    elif topic.endswith("/telemetry"):
        store.add_telemetry(TelemetryMessage.model_validate(data), datetime.now(UTC))


def snapshot() -> dict:
    now = datetime.now(UTC)
    lines = store.snapshot(now)  # worst OEE first
    return jsonable_encoder({
        "mqttConnected": broker.connected,
        "generatedAt": now,
        "windowSeconds": store.window.total_seconds(),
        "lines": lines,
        "commands": command_statuses(lines, now),
    })


async def push_loop() -> None:
    """Push one snapshot per second to every browser, decoupled from the MQTT message rate."""
    while True:
        await asyncio.sleep(PUSH_INTERVAL_S)
        data = snapshot()
        for ws in list(clients):
            try:
                await ws.send_json({"type": "snapshot", "data": data})
            except Exception:
                clients.discard(ws)


broker = Broker(load_config(), on_message)


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = [asyncio.create_task(broker.run()), asyncio.create_task(push_loop())]
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    if recording:
        recording.close()


app = FastAPI(title="ChipTech Factory API", lifespan=lifespan)


@app.get("/health")
def health():
    return {
        "mqttConnected": broker.connected,
        "machines": sum(len(line) for line in store.lines.values()),
    }


@app.get("/api/machines")
def get_machines():
    return snapshot()


@app.get("/api/parameters")
def get_parameters():
    """What the settings form needs: our line, its machines and each parameter's valid range."""
    return {"lineId": broker.line_id, "machineTypes": MACHINE_TYPES, "ranges": PARAM_RANGES}


@app.post("/api/machines/{machine_type}/start")
async def start_machine(machine_type: str, params: dict):
    """Send cmd/start with new parameters to a machine on our own line."""
    try:
        payload = validate_start_command(machine_type, params)
    except ValueError as error:
        raise HTTPException(422, str(error))
    topic = f"factory/{broker.line_id}/{machine_type}/cmd/start"
    now = datetime.now(UTC)
    lines = store.snapshot(now)
    oees = line_oees(lines)
    coverage = min((line.metrics.coverage for line in lines), default=0.0)
    before = summarize(machine_type, [r for r in our_readings(machine_type) if r.at >= now - BEFORE])
    try:
        await broker.publish(topic, payload)
    except ConnectionError as error:
        raise HTTPException(503, str(error))
    record(topic, payload, "out")
    commands[machine_type] = Command(
        machine_type=machine_type, params=payload, sent_at=now, before=before,
        line_oee_before=oees.get(broker.line_id), fleet_oee_before=fleet_oee(oees, broker.line_id),
        coverage_before=coverage,
    )
    save_commands()
    log.info("command %s %s", topic, payload)
    return {"topic": topic, "payload": payload, "status": "sent"}


@app.websocket("/ws")
async def websocket(ws: WebSocket):
    await ws.accept()
    await ws.send_json({"type": "snapshot", "data": snapshot()})
    clients.add(ws)
    try:
        while True:
            await ws.receive_text()  # we don't expect input; this just detects disconnect
    except WebSocketDisconnect:
        clients.discard(ws)


# The dashboard: plain static files, mounted last so the API and /ws routes above take precedence.
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
