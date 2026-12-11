# Guardian (9antra)

Guardian evaluates sensor trust, checks action intent against policy, and coordinates containment through Twin. Brain plans responses; Twin remains authoritative for device state and physical action execution. The Random Forest output is advisory and has zero numeric weight in Guardian trust.

## Phase 2 Twin integration

The current Twin contract is authoritative:

- **Telemetry:** consume signed messages from Kafka topic `twin.sensors` using `twin_kafka.py`.
- **Metadata and keys:** query Twin MCP tools `list_devices`, `get_city_state`, and `get_device_key` over Streamable HTTP `/mcp`.
- **Containment:** call `isolate_device`, `quarantine_device`, `reinstate_device`, and `rollback_reading` through Twin MCP.
- **Guardian-local run identity:** Twin wire readings have no `run_id`; the Kafka runner creates a local session ID to scope Guardian replay/reputation state. It is not represented as a Twin run ID.

`normalize_twin_wire_reading` verifies the untouched Twin envelope's Ed25519 signature before translating fields. It enriches coordinates and physical limits from Twin's authenticated inventory. Unknown devices, missing keys and invalid signatures are rejected. Twin's physical bounds are used for Layer B checks.

The model is not fed invented unit conversions. Its current synthetic training artifact expects traffic congestion percent, power kW and PM2.5; Twin sends veh/min, MW and AQI. Those domains remain unavailable to RF inference until a compatible model is trained. Water-level conversion is explicit and supported.

## Configure and run

Install the project dependencies, including `confluent-kafka>=2.16.0`:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r src/requirements.txt
```

Configure Guardian's Twin MCP URL and bearer principal:

```text
TWIN_BASE_URL=http://<twin-host>:8000
GUARDIAN_TWIN_BEARER_KEY=<guardian-mcp-bearer>
```

Configure Kafka using `TWIN_KAFKA_*` variables (or the corresponding `KAFKA_*` variables):

```text
TWIN_KAFKA_BOOTSTRAP_SERVERS=<broker-host:port>
TWIN_KAFKA_TOPIC=twin.sensors
TWIN_KAFKA_GROUP_ID=guardian-twin-ingest
TWIN_KAFKA_SECURITY_PROTOCOL=SASL_SSL
TWIN_KAFKA_SASL_MECHANISM=PLAIN
TWIN_KAFKA_USERNAME=<guardian-kafka-principal>
TWIN_KAFKA_PASSWORD_FILE=<path-to-secret-file>
TWIN_KAFKA_SSL_CA_LOCATION=<path-to-ca-certificate>
```

Keep secrets and certificates outside Git. Use the broker-provided TLS CA and never disable certificate verification. `TWIN_KAFKA_AUTO_OFFSET_RESET` defaults to `latest`; set it deliberately if an initial historical replay is required.

Run the API in one process and the Kafka bridge in another:

```bash
python src/run.py
python src/twin_runner.py
```

The runner commits Kafka offsets only after the Guardian API has accepted the batch. Malformed JSON records are reported as skipped so they do not permanently block a partition.

## Containment routes

- `POST /quarantine_device/{device_id}` → Twin `quarantine_device`
- `POST /isolate_sensor/{sensor_id}` → Twin `isolate_device`
- `POST /reinstate_device/{device_id}` → Twin `reinstate_device`
- `POST /rollback_reading` → Twin `rollback_reading`

When Twin is configured, Guardian mirrors local reputation state only after Twin confirms success. Local-only containment is allowed only in explicit `DEMO_MODE`; production requests fail closed if Twin is unavailable.

## Known integration limits

- A joint live run (all three layers, shared SASL_SSL broker, real credentials) is still outstanding. The standalone Twin stack was exercised locally on 2026-12-06: MCP discovery returned 42 devices/keys and 100/100 consumed `twin.sensors` records passed Ed25519 verification and ingestion. That bounded smoke test is not a joint three-layer acceptance run.
- Twin does not currently document verification of Guardian-signed one-time action tokens. MCP bearer identity is not a substitute for per-action token enforcement. D4 remains open.
- Guardian authorization parameter shapes and Twin MCP action schemas are not yet bridged; no end-to-end Brain→Guardian→Twin actuation claim is made.
- The runner can deliver verdicts to a configured Brain HTTP endpoint with retry outbox; the shared `guardian.verdicts` Kafka contract is not yet implemented.
- Replay/reputation/evaluation state is in memory and is lost on Guardian restart.
- The Phase-1 synthetic sensor simulator, its dashboard scenario panel, and the reading-inspector playground were removed on 2026-12-11. Guardian consumes Twin telemetry only; the dashboard shows the live overview/timeline and auto-refreshes every 3 seconds.

## Docker (with the Twin stack)

From the repository root, Guardian runs as two services (`guardian` API/dashboard
and `guardian_runner` Kafka bridge) on the shared `city_network`:

```bash
docker compose up -d --build guardian guardian_runner
# dashboard: http://localhost:5000  (override with GUARDIAN_HOST_PORT)
```

Key env: `GUARDIAN_API_BEARER_KEY`, `GUARDIAN_TWIN_BEARER_KEY` (Guardian → Twin MCP),
`GUARDIAN_DEMO_MODE=true` for local demo only, `GUARDIAN_KAFKA_GROUP_ID`,
`TWIN_KAFKA_BOOTSTRAP_SERVERS` / `TWIN_KAFKA_TOPIC` / `TWIN_KAFKA_SECURITY_PROTOCOL`
for the runner. Verified locally 2026-12-11: image builds, both services start,
and the containerized runner processed live `twin.sensors` batches into the API.

## Verify

From this directory:

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests
```

Latest local result (2026-12-11, after the simulator removal): **67 passed, 2 skipped**. Skipped tests require a live Twin. Local tests are not proof of a joint live integration.
