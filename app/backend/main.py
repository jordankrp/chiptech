"""Wiring: MQTT in -> in-memory store -> WebSocket out, plus the command endpoint.

Run from this folder:  uv run uvicorn main:app --reload
(Only one process may hold the line8 client id: a second one kicks the first.)
"""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder

from broker import Broker, load_config
from factory import StateMessage, TelemetryMessage, validate_start_command

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("backend")

PUSH_INTERVAL_S = 1.0

# Latest known view of every machine, keyed "line8/die-saw".
# TODO(next step): this holds no history, so it cannot feed a windowed OEE calculation.
machines: dict[str, dict] = {}
clients: set[WebSocket] = set()

# Optional raw recording: RECORD_PATH=recordings/x.jsonl appends every message we receive
# and every command we send, one JSON object per line, for offline analysis and test fixtures.
RECORD_PATH = os.environ.get("RECORD_PATH")
recording = open(RECORD_PATH, "a", buffering=1) if RECORD_PATH else None  # line-buffered


def record(topic: str, data: dict, direction: str) -> None:
    if recording:
        rx = datetime.now(timezone.utc).isoformat()
        recording.write(json.dumps({"rx": rx, "dir": direction, "topic": topic, "data": data}) + "\n")


def on_message(topic: str, data: dict) -> None:
    """Called by the broker for every MQTT message. Raising here drops just this message."""
    record(topic, data, "in")  # before validation, so malformed messages are kept too
    if topic.endswith("/state"):
        msg = StateMessage.model_validate(data)
        update = {"state": msg.state, "stateSince": msg.timestamp}
    elif topic.endswith("/telemetry"):
        msg = TelemetryMessage.model_validate(data)
        update = {"sensors": msg.sensors, "telemetryAt": msg.timestamp}
    else:
        return

    machine = machines.setdefault(
        f"{msg.lineId}/{msg.machineType}",
        {"lineId": msg.lineId, "machineType": msg.machineType, "state": None, "sensors": {}},
    )
    machine.update(update, lastSeen=datetime.now(timezone.utc))


def snapshot() -> dict:
    return jsonable_encoder({
        "mqttConnected": broker.connected,
        "machines": sorted(machines.values(), key=lambda m: (m["lineId"], m["machineType"])),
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
    return {"mqttConnected": broker.connected, "machines": len(machines)}


@app.get("/api/machines")
def get_machines():
    return snapshot()


@app.post("/api/machines/{machine_type}/start")
async def start_machine(machine_type: str, params: dict):
    """Send cmd/start with new parameters to a machine on our own line."""
    try:
        payload = validate_start_command(machine_type, params)
    except ValueError as error:
        raise HTTPException(422, str(error))
    topic = f"factory/{broker.line_id}/{machine_type}/cmd/start"
    try:
        await broker.publish(topic, payload)
    except ConnectionError as error:
        raise HTTPException(503, str(error))
    record(topic, payload, "out")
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
