# City Brain · Interface Card (R1) · Triplet C

The City Brain reads the Triplet C Twin's sensors from Kafka, takes the Guardian's verdict on each reading, decides
with four agents (emergency, transportation, pollution, energy) that ask each other for help (A2A, §5), and acts
only through the Twin's MCP tools. Every decision, executed or not, is published on `brain.decisions`.
Messages are validated by pydantic models (`brain/src/citybrain/contracts.py`, JSON Schema at `GET /v1/schemas`).
`ts` is always **simulation time** (from the reading); `reading_id` is the evidence id.

## The city (what the Twin has)

6 zones (`zone-1` Downtown Financial, `zone-2` Port & Coastal Harbor, `zone-3` North Industrial Park, `zone-4` West
Residential Hills, `zone-5` Central University & Med, `zone-6` South Logistics Hub) and **42 sensors**, 7 per zone:

| Device | Type | Unit | Brain acts with |
|---|---|---|---|
| `zN-tc1`, `zN-tc2` | traffic_camera | veh/min | `set_signal_plan` normal · green_wave · red_restriction · all_red · adaptive |
| `zN-wl1`, `zN-wl2` | water_level | meters | `set_valve` open · half · closed · `0%`..`100%` |
| `zN-pl1` | power_load | MW | `switch_grid` grid_a · grid_b · island · shed · standby |
| `zN-aq1` | air_quality | AQI | (no actuator: smoke → A2A → `dispatch(fire)`) |
| `zN-ec1` | emergency_call | call/min | `dispatch(incident_type, zone_id)`: medical_surge · medical_emergency · flood · traffic_accident · fire · blackout · air_hazard |

No fire cameras, parking barriers, bins, named switches, street lights or seismic sensors: commands for them are
refused before they leave the Brain (`ActionTarget`), and the phase-1 scenarios that needed them are mapped or
dropped in `TESTBOOK.md`. The contract is checked against the Twin's own published schemas in
`brain/tests/test_triplet_c_contract.py` (fixture: `brain/tests/fixtures/triplet_c_twin_contract.json`).

## Transports

| Who | How | Message |
|---|---|---|
| Twin → Brain | Kafka `twin.sensors` (consumer group `brain-citybrain-sensors`), 42 devices × 10/s; the Brain keeps the newest reading per device each pass | Twin reading → **Event** (§1) |
| Guardian → Brain | Kafka `guardian.verdicts` (group `brain-citybrain-verdicts`), newest verdict per device, valid `kafka.verdict_valid_s` | Guardian verdict → **Verdict** (§2) |
| Brain → Twin | MCP tool call on the Twin (`TWIN_MCP_URL`, streamable HTTP `/mcp` or SSE `/sse`), `Authorization: Bearer <MCP_BRAIN_TOKEN>`, with `idempotency_key` = the action id | **Action** (§3) |
| Twin → Brain (answer) | The tool's answer (`{"status":"ok",...}` or `{"status":"error","code":...}`) | **Event** `type: actuator_feedback`, same `trace_id` |
| Brain → Twin (queries) | MCP `list_devices`, `get_city_state` every `twin.registry_s`; `get_device_state`, `get_reading(s)`, `get_command_result` on demand | registry, actuator states, dispatches |
| Brain → Twin, Guardian | Kafka `brain.decisions` (acks=all, < 1 KB) | **decision** (§4): `sent`, `held` or `refused` |
| Agent → agent | `A2ABus` inside the Brain; partners `POST /v1/a2a/tasks` | **A2A task** (§5) |
| Partner → Brain (push, optional) | `POST /v1/events`, `POST /v1/verdicts`, Bearer `BRAIN_TOKEN` | Event / Verdict |
| Dashboard (read only) | `GET /v1/health`, `/v1/status`, `/v1/timeline?after=N`, `/v1/map`, `/v1/top`, `/v1/scenarios`, `/v1/schemas`, `/v1/a2a/agents` | JSON |

Kafka: `SASL_SSL` + `PLAIN`, user `brain`, password from `secrets/brain.password`, broker CA `secrets/ca.crt`, broker
`<IP>:9094` (`KAFKA_BOOTSTRAP_SERVERS`). The Brain writes only `brain.decisions`. `python brain/check_twin_link.py`
checks the whole link (§7).

## 1. Event (Twin → Brain)

On the wire (`twin.sensors`, the Twin's `TwinSensorReading`):

```json
{"reading_id":"r-z2-wl1-706","device_id":"z2-wl1","device_type":"water_level","ts":"2026-10-17T12:23:32Z","seq":706,
 "value":7.3,"unit":"meters","location":"zone-2","status":"ok","sig":"<base64 Ed25519>"}
```

Inside the Brain (from `logs/T03-*.jsonl`):

```json
{"schema":"citybrain.event/2","event_id":"r-z2-wl1-706","trace_id":"tr-mx3tgqu6aa53","ts":"2026-10-17T12:23:32Z",
 "source":"live","type":"reading","origin":{"layer":"twin","device_id":"z2-wl1","family":"water_level","kind":"sensor"},
 "location":{"zone":"zone-2","lat":36.8185,"lon":10.305},"readings":{"level":{"value":7.3,"unit":"meters"}},
 "reading_id":"r-z2-wl1-706","seq":706,"twin_status":"ok"}
```

`location` may be `"zone-2"` or `{"zone_id":"zone-2","lat":..,"lon":..}`. `status` is the Twin's device status:

| Twin `status` | Brain |
|---|---|
| `ok` | judged by the Guardian's verdict |
| `modelled` | estimate, not a measurement: reversible actions only |
| `isolated` | not used (contained by the Guardian) |
| `quarantined` | not used, and the device is never commanded |
| `rolled_back` | not used (the Guardian flagged the reading as falsified) |

Refused, with the reason in the audit log and `/v1/status` (`twin.rejected_messages`): a device the Twin did not
register (`list_devices`), a `device_type` or zone that does not match the registry, a non-RFC 3339 `ts`, a value
that is not a finite number, an unknown status, a `seq` not newer than the last one (replay) or a frame lagging the
stream by more than 15 s (delay). The signature is the Guardian's job; the Brain keeps `sig` for the audit.

## 2. Verdict (Guardian → Brain)

On the wire (`guardian.verdicts`, INTEGRATION.md proposal):

```json
{"verdict_id":"v-6f1c","reading_id":"r-z2-wl1-10813","device_id":"z2-wl1","verdict":"untrusted","score":0.12,
 "reason":"z2-wl2 next to it reads 4.1 m","ts":"2026-10-17T18:00:24Z"}
```

| `verdict` | What the Brain does |
|---|---|
| `trusted` | uses the data |
| `degraded` | uses it, but sends only reversible actions (no dispatch) |
| `untrusted` | ignores the device's readings and logs why |
| no verdict yet | `guardian.on_missing`: `degraded` (default), `ignore` or `trust` |

## 3. Action (Brain → Twin)

```json
{"schema":"citybrain.action/2","action_id":"act-mx3tgqu737ce","trace_id":"tr-mx3tgqu6aa53",
 "caused_by":["r-z2-wl2-706","r-z2-wl1-706"],"sim_ts":"2026-10-17T12:23:32Z","source":"live","agent":"emergency",
 "action_type":"open_valve","target":{"tool":"set_valve","device_id":"z2-wl1","target_state":"open"},
 "location":{"zone":"zone-2"},"severity":"alert","priority":0,"reversible":true,"confidence":0.9,
 "situation_id":"emergency:flood:zone-2",
 "reason":"both water sensors of zone-2 above 7 m and rising for 3 readings (z2-wl1 7.30 m, z2-wl2 7.01 m, 0.29 m apart): open the drainage valve at z2-wl1"}
```

Sent as the MCP call `set_valve({"device_id":"z2-wl1","target_state":"open","idempotency_key":"act-mx3tgqu737ce"})`;
`dispatch` takes `{"incident_type","zone_id","idempotency_key"}`. The Twin's answer comes back as an
`actuator_feedback` Event on the same trace (`state.ok`, `state.applied` or `state.error.code`, e.g. `DEVICE_CONTAINED`).

What each agent does (thresholds in `agents:` of `brain/config/brain.yaml`):

| Agent | Detects | Acts |
|---|---|---|
| emergency | both water sensors of a zone > 7 m and rising (never one sensor alone) | `set_valve open` on both, `half` below 6 m |
| emergency | `zN-ec1` ≥ 6 calls/min **and** a camera of the zone collapsed (A2A `road_status`) | `dispatch(medical_emergency)` + green wave for responders |
| emergency | water still rising after the valves opened (valve did not move) | `dispatch(flood)` |
| transportation | a camera > 140 veh/min for 3 readings | `set_signal_plan green_wave`, `normal` below 110 |
| pollution | AQI > 150 and rising for 3 readings (smoke) | A2A → emergency `dispatch(fire)` |
| energy | a substation > 108 MW, or its trend reaching 114 MW within 45 s | `switch_grid shed`; `grid_b` in the hospital zone (`zone-5`) or a flooded zone; `grid_a` below 90 MW |
| energy | a substation collapses under 15 MW without being shed | A2A → emergency `dispatch(blackout)` |

## 4. Decision (Brain → `brain.decisions`)

```json
{"decision_id":"d-act-mx3tgqu737ce","incident":"flood","zone_id":"zone-2","action":"set_valve","target":"z2-wl1",
 "params":{"target_state":"open"},"evidence":["r-z2-wl2-706","r-z2-wl1-706"],"status":"sent",
 "reason":"both water sensors of zone-2 above 7 m and rising ...","ts":"2026-10-17T12:23:32Z","agent":"emergency"}
```

`sent` (the Twin applied it), `held` (the Brain withheld it: untrusted evidence, Guardian unreachable for an
irreversible action, a conflict, a quarantined actuator, or the Twin unreachable) or `refused` (the Twin answered an
error). The INTEGRATION.md fields plus `agent`.

## 5. A2A task (agent → agent)

An axis never commands another axis's actuators: it sends an A2A task to the agent that owns them (states
`submitted → working → completed | rejected | failed | canceled`). The actions planned for a task go through the
same trust gate, arbitration and audit as any other action.

| Asked of | Skill | Input | Who asks, when |
|---|---|---|---|
| transportation | `road_status` | `zone` | emergency: calls surge in a zone; is a camera's flow collapsed? (answered at once) |
| transportation | `green_wave` / `end_green_wave` | `zone`, `avoid` | emergency: responders on their way to a zone (the crash camera is avoided) |
| emergency | `dispatch_unit` | `zone`, `incident_type`, `reason` | pollution (smoke → fire), energy (blackout), partners |
| energy | `zone_load` | `zone` | any axis: load and grid state of the zone's substation |
| pollution | `air_status` | `zone` | any axis: the zone's AQI and level |

Over HTTP: `POST /v1/a2a/tasks` with `{from_agent, to_agent, skill, input, reason}` (Bearer token) → `202` with the
task; `GET /v1/a2a/tasks/<id>`; `GET /v1/a2a/agents` lists every agent's skills.

## 6. Configuration (never code)

`brain/config/brain.yaml` (`source: mock | live`, `twin:`, `guardian:`, `kafka:`, `policy:`, `agents:`), then the
project's `.env` (copy `.env.example`; a variable set in the shell wins):

```
KAFKA_BOOTSTRAP_SERVERS=<IP>:9094            KAFKA_PASSWORD_FILE=secrets/brain.password
KAFKA_SSL_CA_LOCATION=secrets/ca.crt         KAFKA_USERNAME=brain
TWIN_MCP_URL=http://<IP>:8000/mcp            MCP_BRAIN_TOKEN=<brain token from the Twin team>
```

`secrets/` and `.env` are git-ignored. Start live: `brain\start_brain.bat --live` (Windows CMD),
`./start_brain.sh --live`, or `python brain/run_brain.py --source live` (Guardian on Kafka too).

## 7. Authentication, errors, link check

- Kafka: SASL_SSL with the `brain` user only; consumer groups must start with `brain-`; the password is never logged.
- MCP: `Authorization: Bearer <MCP_BRAIN_TOKEN>`; a refused token shows as `unauthorized` in `/v1/status`.
- Brain push endpoints: `Authorization: Bearer <BRAIN_TOKEN>`, compared in constant time; `401` + `auth_refused` in the log.

| Situation | Brain behaviour |
|---|---|
| Malformed or unknown reading | refused with the reason, nothing used, the Brain keeps running |
| No reading on `twin.sensors` for `kafka.stale_after_s` | `/v1/status` `twin.connected: false` with the reason |
| Twin MCP unreachable | decisions published as `held`; retried on the next decision after `policy.cooldown_s` |
| Twin refuses a command | `actuator_feedback` with `state.error`; decision `refused` |
| Guardian silent | `guardian.on_missing` (degraded by default: reversible actions only) |
| Two axes want the same actuator | `policy.axis_priority` (emergency > energy > pollution > transportation), logged as a conflict |

`python brain/check_twin_link.py` logs in to the broker, reads `twin.sensors` and `guardian.verdicts` through the
Brain's own normaliser (and says which messages it would refuse), then calls `list_devices` and `get_city_state` on
the Twin. Read-only (its own consumer group, no write unless `--write`). Last line `LINK CHECK PASSED` or
`LINK CHECK FAILED` with what to fix; `--skip-mcp` while the MCP address is not known.
