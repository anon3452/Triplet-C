# Phase 2 integration — Guardian ↔ current Twin

Date: 2026-12-06  
Branch: `guardian/phase2-integration`  
Base: `8b718d82902a510eb985c19f3366fbf67196bf3d`

## Update — 2026-12-11 (PR preparation)

- Layout flattened to the triplet skeleton: code under `guardian/src/`, tests under `guardian/tests/`, `guardian/README.md` and `guardian/INTERFACE.md` at the layer root. The imported `guardian/src/` nesting is gone.
- Removed Phase-1 leftovers from the tree: the synthetic sensor simulator (`mocks/simulation.py`, `/api/scenarios`, `/api/simulations/*`), its dashboard panel, and the reading-inspector playground (React `dist` rebuilt; the live pipeline now polls `/api/overview` + `/api/timeline` every 3s), duplicate `guardian_rf_features (1).py`, the training notebook, `run-logs/` (181 MB of local JSONL logs), `guardian.zip` + Zone.Identifier, and the duplicate `pnpm-lock.yaml`. Removed artifacts were moved to a local backup outside the repo, not committed.
- Docker wiring added and verified 2026-12-11: `guardian/Dockerfile` + `guardian`/`guardian_runner` services in root Compose (`docker compose config` OK; image builds; containerized API health OK; container runner processed live batches — 1,606 readings on host port 5001, 0 rejected, dashboard HTTP 200). `run.py` gained a `HOST` env (default unchanged 127.0.0.1) so the API is reachable inside a container.
- Tests after removal: **67 passed, 2 skipped** (`PYTHONPATH=src .venv/bin/python -m pytest -q tests` from `guardian/`). The 14 removed tests exercised only the deleted simulator routes; Twin wire/discovery/containment tests are unchanged.
- Still open (unchanged): D4 Twin-side token enforcement, Brain↔Twin action-schema bridge, `guardian.verdicts` Kafka publication, RF unit coverage, in-memory state durability, and a joint three-layer live run.

## Current status

The imported Guardian implementation has been adapted locally to the existing Twin interface. The Twin is treated as the source of truth; Guardian does not require Twin telemetry schema or MCP changes.

**Verified locally:** 81 passed, 2 skipped. The skipped tests require live Twin connectivity and credentials. No live Kafka broker, live Twin MCP service, or Brain endpoint has been exercised from this workspace yet.

## Implemented

### Telemetry transport

- Added `guardian/src/twin_kafka.py`, a `confluent-kafka` consumer for `twin.sensors`.
- Uses a Guardian-specific consumer group, configurable batch consumption, disabled auto-commit, and explicit offset commit after Guardian accepts the batch.
- Supports `PLAINTEXT`, `SASL_PLAINTEXT`, and `SASL_SSL`, including password-file and CA configuration. Twin-specific variables use the `TWIN_KAFKA_` prefix and fall back to the corresponding `KAFKA_` variables.
- Malformed JSON/non-object messages are surfaced as skipped records so a poison message does not permanently block a partition.
- `twin_runner.py` now consumes Kafka, batches readings into the Guardian API, and commits offsets after successful API delivery. It no longer treats Twin's MCP SSE transport as a telemetry stream.

### Current Twin MCP discovery

- Replaced the production discovery path with the actual `list_devices`, `get_city_state`, and `get_device_key` tools.
- Caches Twin inventory and every registered device's public key for the current Guardian ingestion session.
- Uses `get_city_state.sim_time` as the Twin simulation clock.
- Maps Twin's inventory/status into the previous internal discovery shape where needed by existing Guardian policy code. The old peer fixture path remains for regression compatibility only.
- Added a guarded generic MCP call helper for Twin containment operations.

### Wire schema, authenticity and physical bounds

- Added a native Twin wire adapter for `reading_id`, `device_id`, `device_type`, `ts`, `seq`, `value`, `unit`, zone `location`, `status`, and `sig`.
- Verifies the original, unmodified Twin JSON envelope with Ed25519 and the per-device public key before normalization.
- Enriches zone-only location and per-device min/max from the authenticated `list_devices` inventory.
- Twin does not include `run_id`; Guardian generates a local ingestion-session ID for replay/reputation/token scoping. This is explicitly Guardian-local, not a claimed Twin run ID.
- Authenticated Twin physical min/max are used for Layer B bounds. Original unit semantics are preserved.
- The existing RF model is not given invented conversions: traffic `veh/min`, power `MW`, and air `AQI` remain unsupported by the current trained feature quantities. Water `meters` is supported by the existing explicit conversion. Emergency `call/min` is normalized for Guardian's deterministic layer but is not assumed to be in the RF training range.

### Containment

- Guardian quarantine/isolation/rollback routes now call Twin's actual `quarantine_device`, `isolate_device`, and `rollback_reading` MCP tools when Twin is configured.
- Added a reinstatement route backed by Twin's `reinstate_device` tool.
- Guardian mirrors containment state only after Twin confirms success. With no Twin configured, local-only behavior is retained only in explicit demo mode; production requests fail closed.

## Important remaining integration boundaries

1. **Kafka runtime dependency/configuration:** `confluent-kafka>=2.16.0` is now in Guardian requirements, but it is not installed in the current local virtual environment. Install project requirements in the deployment environment and configure broker address, topic, SASL principal/password file, CA and consumer group. No live broker test has been performed.
2. **Twin action-token enforcement (D4):** Guardian can issue its existing Brain-facing Ed25519 `g1` tokens, but the current Twin MCP execution tools do not document or enforce those tokens. MCP bearer authentication identifies Guardian as a principal; it is not equivalent to per-action authorization. Do not claim end-to-end token enforcement.
3. **Brain↔Twin action contract:** Guardian's current authorization parameter shapes are not identical to Twin's MCP tool argument schemas (for example, Guardian `set_signal_plan` uses a `plan` field while Twin expects `device_id` and `target_state`). No actuation bridge or Twin-side token verification has been implemented here.
4. **Verdict delivery:** the current runner can deliver Guardian verdicts to a configured Brain HTTP endpoint with its retry outbox. Publishing the agreed `guardian.verdicts` Kafka schema/topic has not been implemented or verified.
5. **Model coverage:** the attached RF artifact is synthetic and expects quantities that do not match all Twin device units. Unsupported domains/units must remain advisory-unavailable until the model/features are retrained or formally redefined.
6. **State durability:** Guardian replay, reputation and evaluation state remain in memory. A Guardian process restart creates a new local stream ID and loses that in-memory history.

## Verification

Run from `guardian/src/`:

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests
```

Latest result: **81 passed, 2 skipped in 20.15s**. Coverage includes native Twin wire signature verification, inventory matching, actual MCP discovery shape, manual Kafka commit behavior, malformed-record handling, containment success/failure mirroring, and the imported Guardian regression suite.

## Safety and repository state

- Local branch: `guardian/phase2-integration`.
- `main` unchanged; no commits or remote pushes made.
- `guardian/guardian.zip`, its Windows Zone.Identifier sidecar, and `guardian/src/.venv/` are local artifacts and must not be committed.
- No real Kafka credentials, bearer tokens, private keys or secret values are recorded in this document.


## Live verification update — 2026-12-06

The first bounded live smoke test against the standalone Twin Compose stack passed:

- Guardian MCP discovery retrieved 42 devices and 42 public keys from the live Twin.
- The Guardian Kafka consumer dependency was installed in the project-local virtual environment (`confluent-kafka 2.16.2`).
- Guardian's Kafka consumer read a 100-record `twin.sensors` batch from `127.0.0.1:19092` using an isolated group, `latest` offset reset, and auto-commit disabled.
- The actual Guardian `POST /api/integrations/twin/event` route processed all 100 records: 100 Layer A passes, 100 Ed25519 signature verifications, 0 skipped, 0 duplicates. First batch verdicts: 95 Trusted, 5 Suspect.
- A second isolated batch also processed 100/100; 19 Suspect readings carried `rate_of_change_exceeded`. Both runs had fresh in-memory Guardian state, so persistent-history warm-up and threshold calibration remain unverified.
- A single actual Kafka envelope also passed standalone signature verification, Twin inventory enrichment and physical-bounds validation.
- Kafka offsets were not committed; no long-running Guardian runner was left active. No Brain, action, actuator or containment operation was tested.

This is a **bounded read-only data-path integration pass**, not production acceptance. The test used the standalone PLAINTEXT broker and the Twin's current open MCP mode. Shared TLS/SASL broker, sustained runner behavior, Brain verdict delivery, D4 action-token enforcement, Brain↔Twin action mapping and MCP hardening remain outstanding. See the dated Obsidian Machine session log for exact steps and limitations.
