# Local integration run

## Git

Local branch `integration/local` was created from `origin/main` at `9b91208`. Guardian `4b8107f` was merged at `8799f95`, followed by City Brain `6fb259f` at `895b1e2`. Both were no-fast-forward merges and had zero conflicts. No manual merge resolution was needed.

## Run the local stack

Create an ignored, mode-600 root `.env` or supply the credentials already provisioned for the run. Set `MCP_AUTH_TOKENS` to the Twin's `principal:token` list, `MCP_BRAIN_TOKEN` and `MCP_GUARDIAN_TOKEN` to the corresponding bearer values, and `GUARDIAN_API_BEARER_KEY`, `BRAIN_TOKEN`, and `RED_TEAM_TOKEN` to separate generated values. Use the environment when authenticating requests. The values are omitted from this report.

```sh
docker compose -p tcit up -d --wait kafka
docker compose -p tcit exec -T kafka sh -c '
  for topic in twin.sensors guardian.verdicts brain.decisions; do
    /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:9092 \
      --create --if-not-exists --topic "$topic" --partitions 3 --replication-factor 1 || exit
  done'
docker compose -p tcit up -d --build twin_layer guardian guardian_runner brain
docker compose -p tcit ps
docker compose -p tcit down
```

The root stack uses a project-scoped bridge with a local PLAINTEXT broker. Host ports bind to loopback. Twin MCP is on `:8000/mcp`, Twin simulator REST on `:8100`, Guardian on `:5000`, Brain on `:8500`, and the host Kafka listener on `:19092`. The shared-broker TLS, SASL credentials, and ACLs in `infra/kafka` require a separate verification run.

To inspect Brain decisions through the Twin collector, start it after creating the Kafka topics.

```sh
VERDICT_TOPIC=brain.decisions VERDICT_LAYER=brain \
  docker compose -p tcit --profile verdicts up -d verdict-collector
COMPOSE_PROFILES=verdicts docker compose -p tcit down
```

## Contract differences and wiring

| Link | Finding and wiring |
| --- | --- |
| Twin → Guardian | Guardian's live Kafka runner understands the signed `twin.sensors` contract. It creates its own run identifier and verifies the original wire JSON using the Twin's public keys. Its legacy REST event shape has different field names and is a separate input path. |
| Guardian → Brain | Guardian's `guardian.verdict.v1` HTTPS webhook uses `sensor_id`, epoch `timestamp`, `trust_score`, and a reasons array. The Brain's Kafka consumer expects `device_id`, UTC simulation `ts`, `score`, and a reason string. The runner now publishes scored evaluations to `guardian.verdicts`, mapping `suspect` to `degraded` and `compromised` to `untrusted`. It checks broker delivery before committing input offsets. The existing webhook is still available. Brain's REST push route expects `citybrain.verdict/2`, so a URL change alone would not bridge the two payloads. A restart between delivery and offset commit can replay a verdict with the same ID. |
| Guardian → Twin MCP | Guardian takes a base URL and its own bearer key, and uses Streamable HTTP. Its live discovery uses `list_devices`, `get_city_state`, and `get_device_key`. Older fixture names such as `list_nodes` and `get_clock` are supplied internally by the Guardian adapter. |
| Brain → Twin MCP | Brain takes a full MCP URL and its own bearer token. It reads the devices and city state and sends actuator commands over MCP. Compose points it to `http://twin_layer:8000/mcp`. Operator and timer actions previously fell back to wall time on `brain.decisions`. They now use the simulation timestamp of the latest accepted reading when available. |
| Action approval | Guardian one-time token enforcement by Twin remains open. Guardian's action-authorization schemas still require a separate integration from the live Brain actuator path. |

## Evidence

- Kafka became healthy and reported `Created topic twin.sensors`, `Created topic guardian.verdicts`, and `Created topic brain.decisions`.
- Twin logged `Initialized CitySimulator with 42 devices across 6 zones.` and `Kafka stream publishing to kafka:9092 topic 'twin.sensors'`.
- An unauthenticated MCP request returned HTTP 401. The Guardian discovery client reported 16 tools, 42 devices, and 42 public keys. The Brain link checker reported `list_devices -> 42 devices` and obtained the simulation clock with `get_city_state`.
- An independent Kafka sample matched the device key and verified the Ed25519 signature on 1,000 of 1,000 frames spanning all 42 devices.
- The Twin image build timed out while resolving `python:3.11-slim` on Docker Hub. For this run, a temporary Compose override used a cached Twin dependency image and mounted the checked-out `twin/src` read-only. The Twin's runtime keystore used a temporary filesystem.
- A direct Guardian publisher check passed for all three label mappings, the routing key, UTC timestamp, skipping unscored rejections, and handling pending Kafka delivery.

- Guardian logs captured 19 completed batches with 1,900 readings processed, 1,900 verdicts published, zero skips, and zero duplicates. Brain's live status showed 125,832 Twin records and 2,700 Guardian verdicts with zero schema rejections at the traffic probe snapshot.
- Guardian runner briefly saw a connection refusal during startup. Its restart policy recovered when the API came up. Guardian's advisory model was available in the pinned Docker image.
- Guardian lagged by 11,918 readings at a broker snapshot, summed across the three `twin.sensors` partitions. Changing `SIM_SPEED` changes simulation time without reducing the producer's fixed wall-clock rate. The repeat stack still logged approximately 414 messages per second.

## Simulated scenarios

**Traffic accident.** The Twin accepted a normal zone-1 simulator event. The sample recorded camera flow as low as 19.78 veh/min and emergency calls as high as 9/min. Guardian issued 11 trusted verdicts for the sampled call-sensor readings and 3 trusted and 9 degraded verdicts for the sampled camera readings. Brain reported that no trusted camera confirmed the traffic collapse, so it withheld dispatch. The Twin journal contained the incident start and no matching dispatch. The traffic test did not meet the expected dispatch outcome. The fake-port-flood spoofing scenario was left unrun.

**Operator signal plan.** A separate authenticated Brain API request returned HTTP 202. Brain published two `set_signal_plan` decisions with status `sent`. The Twin journal showed caller `brain` and `executed: true` on both zone-1 devices. The Twin collector reported `consumed=2, written=2, skipped_invalid=0, unresolved=0` and correlated both decisions to its ledger. After the timestamp fix, a zone-2 repeat executed two more commands. Both Kafka decisions carried Twin simulation time `2026-10-17T12:10:45Z`. The Twin collector wrote all four decisions across the two checks.

## Tests

| Suite | Result |
| --- | --- |
| Twin, `cd twin && pytest -q` | 251 passed, 1 skipped. |
| Brain, `pytest -q brain/tests brain/control_center/tests` | 90 passed, 3 skipped, 1 failed. The test-book comparison could not import `make_testbook` from the root scenario directory. |
| Guardian, `python -m pytest -q /app/tests` in the pinned Guardian image | 67 passed, 2 skipped. An initial host run with an incompatible newer scikit-learn produced four advisory-model failures. The pinned container run passed those tests. |

The Brain and Kafka tests were repeated after the simulation timestamp fix. All 27 tests passed.

## Teardown

The scoped Compose shutdown removed the `tcit` containers and bridge. The pre-existing container IDs and states matched the initial inventory. The run used temporary storage for Twin device private keys, an ignored mode-600 `.env` for generated tokens, and standard Compose shutdown without volume deletion. The Twin source tree was untouched.

## Joint-integration report paragraph

The local integration connected the Twin, Guardian, and City Brain through a shared development Kafka broker and authenticated Twin MCP. An independent sample verified 1,000 signed readings from all 42 devices. Guardian evaluated live telemetry and published verdicts that Brain accepted. The traffic incident produced a Brain decision to withhold dispatch because the required camera corroboration was unavailable to its trust gate. In a separate operator check, Brain published four signal-plan decisions, the Twin executed all four through MCP, and the Twin collector correlated each decision to simulation time. The shared SASL_SSL deployment and the adversarial scenario remain unverified.

## Secure broker run

All three layers ran together over the shared broker using TLS with certificate verification and SASL/PLAIN. The layer containers used `kafka:19094` on `triplet_c`. The host connection checks used `127.0.0.1:9094` and the kit CA. Broker initialization exited successfully after creating the topics and ACLs. Each of `twin`, `guardian`, and `brain` passed `clients/check_connection.py` with one acknowledged write and one authorized read. A separate `brain` write to `twin.sensors` returned `TOPIC_AUTHORIZATION_FAILED`.

| Topic | Layer records | Verified path |
| --- | ---: | --- |
| `twin.sensors` | 30,660 | Twin produced as `twin`. The sample contained signed envelopes from all 42 devices. The `guardian-tcsec-ingest` and `brain-citybrain-sensors` groups committed offsets. |
| `guardian.verdicts` | 5,500 | Guardian processed and published 5,500 readings in 55 completed batches with zero skips or duplicates. An independent sample matched 4,320 verdicts to their signed Twin reading IDs and device IDs. The `brain-citybrain-verdicts` group committed offsets. |
| `brain.decisions` | 2 | Brain published both `set_signal_plan` decisions with status `sent`. The operator request returned HTTP 202, and the Twin command journal recorded both executions. |

Counts come from the admin client's partition end offsets after the layer containers stopped, with the post-probe baseline subtracted. One connection-check record per topic was excluded. The last live Brain status showed 29,141 sensor records and 5,400 Guardian verdicts received, with zero malformed messages on either consumer, zero recorded verdict schema rejections, and two successful decision deliveries. Guardian runner logged one connection refusal during API startup and recovered on restart.

The existing layer clients supported all five Kafka security settings, so application code changes were unnecessary. The ignored `docker-compose.secure.override.yml` supplied each layer's username and its own read-only password-file and CA mounts. Cached images ran the checked-out source. The broker override in `infra/kafka/.tcsec/` used the kit's `triplet-c-kafka` project and separate service names and storage to protect the stopped broker containers already registered under that project. The existing certificates and passwords were reused. Broker and initializer configuration containing credentials was held in mode-restricted `*.password` files on container tmpfs. A scan of the run's container logs found zero stored Kafka password values.

Both Compose runs were torn down without volume deletion. The pre-existing broker containers stayed stopped, the existing network was preserved, and the unrelated running container was still running.
