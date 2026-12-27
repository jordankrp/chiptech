# Production readiness

**Built** = in the code now. **Deferred** = the plan, not built.

**1. One connection per client id.** A second instance, an overlapping deploy or a
developer's laptop kicks production offline.
*Built:* single process, no `--reload`. *Deferred:* one ingest process holds the MQTT
connection and republishes onto an internal bus (e.g. NATS); API, dashboard and optimizer
subscribe and can be replicated.

**2. Connection loss and restarts.**
*Built:* reconnect every 5 s with resubscribe; "Factory disconnected" / "No live data"
shown on screen. *Gap:* a restart empties the 5-minute window ("warming up" until full).
*Deferred:* rebuild the window from stored history at startup; backoff with jitter.

**3. Stale data.**
*Built:* a machine silent for 15 s is flagged and its line greyed out; a missing machine
means no line OEE, never a number from four machines. *Deferred:* flag implausible sensor
values.

**4. Commands.**
*Built:* range validation, publishing outside line 8 refused in code, duplicates harmless
(absolute values), acceptance inferred from telemetry, manual commands blocked while the
optimizer runs, best settings re-applied when it stops. *Deferred:* API login and an audit
log (today anyone reaching the port can change line 8; it listens on localhost only);
holding a command until a faulted machine is running again.

**5. Failure containment.**
*Built:* a bad message is logged and dropped, not fatal; an optimizer error stops only the
optimizer. *Gap:* an error while building the snapshot stops the dashboard updates.

**6. Resource bounds.**
*Built:* history per machine capped at the window plus one minute. *Gap:* the raw
recording grows by about 500 MB a day and needs rotation.

**7. Observability.**
*Built:* logs for connects, dropped messages, commands and optimizer rounds; `/health`.
*Deferred:* alerts on no messages for 30 s, repeated reconnects, a stale line, optimizer
failure. "The OEE looks wrong": check coverage and staleness on screen, then recompute the
window offline from the recording with `analyze.py`.

**8. Secrets and config.**
*Built:* certificates git-ignored, endpoint and client id in `config.json`. *Deferred:*
secrets manager, per-environment config, certificate rotation.
