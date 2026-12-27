# ChipTech Factory Control — Line 8

## Who this is for

The shift supervisor. The UI screen shows which line needs
attention right now and why. Lines are sorted by worst OEE first, the machines that are down
or silent are named with how long and numbers we can't trust yet (warming up, stale) are
greyed out instead of looking healthy. For our own line (line 8) the supervisor can also
adjust machine settings and see the before/after OEE.


## Running it

Requires Python 3.14 and [uv](https://docs.astral.sh/uv/). Certificates go in `certs/`
(never commit `certs/private.pem.key`), and `config.json` holds the broker endpoint and
client id `line8`.

```bash
cd app/backend
uv run uvicorn main:app                                        # dashboard at http://localhost:8000
RECORD_PATH=recordings/baseline.jsonl uv run uvicorn main:app  # same, also records raw messages
uv run pytest                                                  # tests, no broker needed
uv run python analyze.py recordings/baseline.jsonl --compare  # before/after analysis of a recording
```

Only one connection per client id is allowed: a second running instance kicks the first.

## Layout

| Path | Purpose |
| --- | --- |
| `app/backend/factory.py` | Machine types, states, ideal throughput, parameter ranges, message models |
| `app/backend/oee.py` | Pure OEE calculation (availability, performance, quality) per machine and line |
| `app/backend/store.py` | Bounded per-machine history, staleness, snapshots sorted worst first |
| `app/backend/broker.py` | MQTT over mTLS: subscribe, reconnect, publish restricted to line 8 |
| `app/backend/commands.py` | Tracks each command: sent, accepted (inferred from telemetry), before/after measurement |
| `app/backend/optimizer.py` | Automatic per-machine coordinate search over line 8's settings |
| `app/backend/main.py` | FastAPI app: WebSocket push every second, command endpoint, serves the frontend |
| `app/backend/analyze.py` | Offline analysis of recordings: baseline ranking and before/after per command |
| `app/frontend/index.html` | The supervisor dashboard |
| `src/` | Original TypeScript starter, kept for reference |
