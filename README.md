# ChipTech OEE Starter

Connection scaffolding for the ChipTech factory assignment. It connects to the Virtual
Factory over MQTT with your certificates and prints incoming messages, so you can spend
your time on OEE, the dashboard and the controls instead of on TLS plumbing.

Everything here is a starting point, not a constraint — restructure, rename or delete
any of it, or start from scratch in another stack if you prefer.

## Setup

1. **Certificates** — put your three files in `certs/` (see `certs/README.md`).
2. **Your line** — set `mqtt.clientId` in `config.json` to your assigned line id, e.g. `"line3"`.
   This is also the only line you may send commands to.
3. **Install and run:**

```bash
npm install
npm run dev
```

You should see state and telemetry messages from all 12 production lines within a few seconds.

## What's here

| File | Purpose |
| --- | --- |
| `src/config.ts` | Loads `config.json`, resolves certificate paths |
| `src/mqtt/client.ts` | AWS IoT MQTT client: connect, subscribe, publish, reconnect-safe |
| `src/types.ts` | Wire format of the `state` and `telemetry` messages, and the command payload |
| `src/main.ts` | Smoke test — connects, subscribes, prints what arrives |

## Two gotchas that cost people time

- **One connection per client id.** Your certificate is bound to your line id, and a
  second connection with the same id kicks the first. If you see a reconnect loop,
  something else is already connected as you (an old terminal, a hot-reloading dev server).
- **Only these two subscribe filters are permitted:** `factory/+/+/state` and
  `factory/+/+/telemetry`. A broader wildcard like `factory/#` is refused by the broker
  policy and closes your connection — which looks exactly like a broken certificate.

## Where to go next

Read the assignment for what to build. The factory reference documents every topic,
sensor field, parameter and valid range you need.
