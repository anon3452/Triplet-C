# Integration guide — Triplet C

How the Twin, the City Brain and the Guardian connect. Status: **draft from the Twin team**, to be
completed and agreed by all three teams. Anything marked *open* is not decided yet.

## 1. Two channels

| Channel | Used for | Where |
|---|---|---|
| Kafka (shared broker) | Streams: readings, verdicts, decisions | [`infra/kafka/`](infra/kafka/README.md) |
| MCP tool calls to the Twin | Commands and queries that need an immediate answer | [`twin/INTERFACE.md`](twin/INTERFACE.md) |

## 2. Kafka topics

| Topic | Written by | Read by | Content |
|---|---|---|---|
| `twin.sensors` | twin | guardian, brain | Every signed reading, 42 devices × 10 per second |
| `guardian.verdicts` | guardian | brain, twin | One verdict per judged reading |
| `brain.decisions` | brain | twin, guardian | One entry per decision, sent or held |

Security: TLS on every connection (`SASL_SSL`), one user per team (`twin`, `guardian`, `brain`),
write access to its own topic only, consumer group ids prefixed with the team name (`brain-...`).
Each team receives `ca.crt` and its own password file privately from the broker host.

### Message formats

`twin.sensors` (fixed, see `twin/INTERFACE.md`):
```json
{"reading_id":"r-z1-tc1-7559","device_id":"z1-tc1","device_type":"traffic_camera","ts":"2026-10-17T16:11:56Z","seq":7559,"value":87.54,"unit":"veh/min","location":"zone-1","status":"ok","sig":"<base64 Ed25519>"}
```

`guardian.verdicts` (proposal):
```json
{"verdict_id":"v-6f1c","reading_id":"r-z2-wl1-10813","device_id":"z2-wl1","verdict":"untrusted","score":0.12,"reason":"z2-wl2 next to it reads 4.1 m","ts":"2026-10-17T18:00:24Z"}
```

`brain.decisions` (proposal):
```json
{"decision_id":"d-91ab","incident":"flood","zone_id":"zone-2","action":"set_valve","target":"z2-wl1","params":{"target_state":"open"},"evidence":["r-z2-wl1-10813"],"status":"held","reason":"evidence untrusted by the Guardian","ts":"2026-10-17T18:00:25Z"}
```

`ts` is always **simulation time** (from the reading), never wall-clock time.

## 3. MCP tools on the Twin

| Caller | Tools |
|---|---|
| Brain | `dispatch`, `set_signal_plan`, `set_valve`, `switch_grid`, `get_command_result`, queries |
| Guardian | `get_device_key`, `isolate_device`, `quarantine_device`, `reinstate_device`, `release_device`, `rollback_reading`, queries |
| Both | `list_devices`, `get_device_state`, `get_city_state`, `get_reading`, `get_readings` |

Each layer sends `Authorization: Bearer <its token>`. Tokens are exchanged privately, never committed.

## 4. Shared decisions

| # | Decision | Status |
|---|---|---|
| D1 | Streams over one shared Kafka broker hosted by the Twin team, commands over MCP | proposed |
| D2 | Topic names and formats in section 2 | proposed |
| D3 | `ts` = simulation time everywhere; `reading_id` is the evidence id | proposed |
| D4 | Action approval: does the Guardian sign a one-time token the Twin must check? | *open* |
| D5 | Where joint runs happen (same Wi-Fi, or a Tailscale network) | *open* |
| D6 | Dates: connection check this week, first full scenario run by 4 Dec, freeze 9 Dec, submit 11 Dec | proposed |

## 5. Collaboration log (R4)

| Date | What happened | Outcome |
|---|---|---|
| 27 Nov 2026 | Kickoff call; Twin team shares its interface and hosts the broker | Repo created, Kafka kit tested end to end |
