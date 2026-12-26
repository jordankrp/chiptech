"""Wiring: MQTT in -> in-memory store -> WebSocket out, plus the command endpoint.

Run from this folder:  uv run uvicorn main:app --reload
(Only one process may hold the line8 client id: a second one kicks the first.)
"""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.staticfiles import StaticFiles

from broker import Broker, load_config
from factory import StateMessage, TelemetryMessage, validate_start_command
from store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("backend")

PUSH_INTERVAL_S = 1.0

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


def on_message(topic: str, data: dict) -> None:
    """Called by the broker for every MQTT message. Raising here drops just this message."""
    record(topic, data, "in")  # before validation, so malformed messages are kept too
    if topic.endswith("/state"):
        store.add_state(StateMessage.model_validate(data), datetime.now(UTC))
    elif topic.endswith("/telemetry"):
        store.add_telemetry(TelemetryMessage.model_validate(data), datetime.now(UTC))


def snapshot() -> dict:
    now = datetime.now(UTC)
    return jsonable_encoder({
        "mqttConnected": broker.connected,
        "generatedAt": now,
        "windowSeconds": store.window.total_seconds(),
        "lines": store.snapshot(now),  # worst OEE first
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


# The dashboard: plain static files, mounted last so the API and /ws routes above take precedence.
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
