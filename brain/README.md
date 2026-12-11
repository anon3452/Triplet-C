# City Brain

Detects incidents in the Triplet C Twin city (42 sensors in 6 zones) and acts through the Twin's four MCP tools. One orchestrator routes every input to
four agents (emergency, transportation, pollution, energy). Each agent follows the same steps:
detect → decide → act → explain. Every decision is logged with its reason.

```
brain/
├── README.md               this file: how to run the Brain alone
├── INTERFACE.md            Interface Card: messages in and out, examples, configuration, authentication
├── run_brain.py            start the orchestrator (HTTP API on :8500); reads the project's .env
├── check_twin_link.py      link check: Kafka login + twin.sensors + guardian.verdicts, then the Twin's MCP server
├── requirements.txt        pydantic, pyyaml, pytest, confluent-kafka, mcp
├── start_brain.bat / stop_brain.bat    Windows: orchestrator + engines + control center; --live = Triplet C Twin
├── config/brain.yaml       source: live | mock, partner addresses, policies, agent thresholds
├── src/citybrain/          the orchestrator core
│   ├── contracts.py        the 42 devices, 6 zones, 4 MCP tools; Event, Verdict, Action, A2A task (pydantic)
│   ├── sources.py          LiveSource (Kafka twin.sensors in, MCP out) and MockSource (stand-in); the reading normaliser
│   ├── kafka_io.py         Kafka clients (SASL_SSL, secrets/), brain.decisions publisher
│   ├── mcp_client.py       blocking MCP client for the Twin's tools (streamable HTTP /mcp or SSE)
│   ├── guardian.py         GuardianSource: kafka (guardian.verdicts), mock, http or off
│   ├── orchestrator.py     classify -> trust gate -> agents -> situations -> arbitration -> act -> audit
│   ├── a2a.py              A2A: the agents ask each other (road_status, green_wave, dispatch_unit ...), task states
│   ├── agents/             base.py (detect -> decide -> act -> explain) and the registry of the four axis agents
│   ├── scenario.py         Test Book runner (R2): mocks/scenarios/index.json (T01-T11, EN01-02, SY01-04)
│   ├── audit.py            JSON-lines audit log (logs/); scenario.py also writes a plain-text report per run
│   ├── brain.py            the loop, the status, the live -> mock fallback
│   └── server.py           HTTP API (standard library)
├── axes/                   one folder per axis (see axes/README.md)
│   ├── emergency/          agent/ (orchestrator, live Twin)   engine/ (emergency team's Brain)
│   ├── transportation/     agent/                              engine/ (transport team's Brain, port 8000)
│   ├── pollution/          agent/                              engine/ (waste and air Brain, port 8100)
│   ├── energy/             agent/                              engine/ (energy Brain, port 8400)
│   └── start_engines.sh    start only the engines
├── control_center/         the unified dashboard (port 8765): top bar, City map, Live Twin tabs, engines' tabs
├── mocks/                  Triplet C Twin stand-in (same MCP tools and answers), Guardian stand-in, scenarios/*.json
└── tests/                  test_brain.py (agents, trust gate, A2A, HTTP, live source over a real MCP server),
                            test_kafka.py (broker settings, verdicts, decisions), test_link_check.py,
                            test_triplet_c_contract.py (the Twin's published schemas, every command, the secrets)
```

## Run it alone (R1)

```bash
pip install -r brain/requirements.txt
python brain/run_brain.py                 # source from config (mock by default): http://127.0.0.1:8500/v1/status
python scenarios/run.py --all             # the 24 Test Book scenarios, one .jsonl log + one .txt report each in logs/
python -m pytest brain/tests brain/control_center/tests -q
```

With the Triplet C Twin: see "On the Triplet C Twin" below (`brain\start_brain.bat --live` on Windows).

The control center (`brain/control_center`, `python server.py`, http://127.0.0.1:8765)
shows the top bar (3 situations per axis), the LIVE/MOCK badge and the **City map** page (the Twin city, every
event received and action sent, the inspector, the live timeline and the Test Book buttons).

## How the orchestrator decides

1. **Classify**: by the Twin family (`flood`, `air`, `traffic` ...) or the incident kind. One event can wake
   several agents (a building fire: emergency dispatches, transportation holds the junction). An unknown family is
   logged as unrouted.
2. **Trust gate**: the Guardian's verdict decides whether the event is used, used in degraded mode (reversible
   actions only) or ignored.
3. **Agents**: detect (with persistence and hysteresis, so a calm city produces no action), decide, act, explain.
4. **Arbitration**: quarantined actuators are never commanded. A power cut by another axis in a zone with an
   active emergency is vetoed, and the energy agent then picks the next zone. On a shared resource, axis priority
   wins (`emergency > energy > pollution > transportation`) and the resource stays locked for `resource_lock_s`.
   An actuator already in the requested state is not commanded again. The same command waits `cooldown_s`.
5. **Act and audit**: the command goes to the Twin. The Twin's answer comes back on the same trace.

**Importance rule for the top bar** (`GET /v1/top`): per axis, unresolved situations come first (active, then
contained, then blocked untrusted data), then higher severity (critical > alert > watch > info), then the most
recently updated. Resolved situations stay visible for 10 minutes.

## On the Triplet C Twin

Readings come over Kafka (`twin.sensors`), commands are MCP tools on the Twin (`dispatch`, `set_signal_plan`,
`set_valve`, `switch_grid`), the Guardian's verdicts come over Kafka (`guardian.verdicts`), and every decision goes
out on `brain.decisions`. No REST actuator URL is used.

1. **Secrets** (sent privately by the broker host): put `ca.crt` and `brain.password` in `secrets/` at the project
   root (next to `brain/`). The folder is git-ignored, like `.env`, `*.crt` and `*.password`.
2. **Addresses**: copy `.env.example` to `.env` and set `KAFKA_BOOTSTRAP_SERVERS=<IP>:9094`, `TWIN_MCP_URL=http://<IP>:8000/mcp`
   and `MCP_BRAIN_TOKEN`. A variable set in the shell wins over `.env`.
3. **Check the link**: `python brain/check_twin_link.py` (add `--skip-mcp` while the MCP address is not known).
   It logs in with SASL_SSL, reads `twin.sensors` and `guardian.verdicts` through the Brain's own normaliser, calls
   `list_devices` and `get_city_state`, and ends with `LINK CHECK PASSED` or what to fix. It writes nothing.
4. **Run live**: Windows CMD `brain\start_brain.bat --live`; bash `./start_brain.sh --live`; or
   `python brain/run_brain.py --source live`. `/v1/status` shows the Kafka consumers, the MCP endpoint and the
   last error of each.

- **In:** each reading is checked against the Twin's registry (`list_devices`), its zone and type, its `seq` (replay)
  and its lag (delay), then becomes an Event. `location` may be a zone string or `{zone_id, lat, lon}`. The Twin's
  `status` is respected: `isolated`, `quarantined` and `rolled_back` readings are never used, `modelled` ones allow
  reversible actions only. The agents see the newest reading per device each pass.
- **Trust:** the newest `guardian.verdicts` entry for the device, valid `kafka.verdict_valid_s`. No verdict yet:
  `guardian.on_missing` (degraded by default: no dispatch).
- **Out:** `set_valve`, `set_signal_plan`, `switch_grid` on `zN-wl*`, `zN-tc*`, `zN-pl1`, and `dispatch(incident_type,
  zone_id)`, each with `idempotency_key` = the action id. The decision is `sent` (applied), `held` (withheld, or
  the Twin could not be reached) or `refused` (the Twin answered an error).
- **The city we have:** traffic, water, power, air and emergency-call sensors only. Commands for anything else (fire
  cameras, parking barriers, bins, named switches, street lights, earthquakes) are refused before they leave the
  Brain; TESTBOOK.md says how each phase-1 scenario maps to the Twin, or why it was dropped.
- **Contract tests:** `brain/tests/test_triplet_c_contract.py` checks every command the Brain can send against the
  Twin's published tool schemas and every reading shape against its Kafka schema
  (`brain/tests/fixtures/triplet_c_twin_contract.json`, copied from the Triplet C repo: refresh it when the Twin changes).

## Known limitations

- The readings' Ed25519 signatures are not checked by the Brain: that is the Guardian's job (`sig` is kept in the audit).
- `policy.protected_zones` (the hospital zone, `zone-5`) is set by hand.
- `emergency_call` readings drive the accident rule only together with a collapsed camera; calls alone never dispatch.
- Some Test Book scenarios are mock only (fault injection the Twin cannot do on request); TESTBOOK.md marks them.
- EM03 (earthquake), TR01 (rush-hour jam), PO02 and PO03 (bins, garbage truck) are phase-1 scenarios that run only on
  the mock Twin's phase-1 extension (`"city": "phase1"`: seismic stations `zN-ss1`, bins `zN-bn1/bn2`, `empty_bin`,
  `dispatch(earthquake | waste_collection)`). It is on only during those runs; the live path never sees it.
- EM04 (several fires, 2 crews), TR02 (junction crash, reroute) and CF01 (conflicting goals) also run only on the mock
  city. The fire ranking applies only when the Twin reports a limited fire service (the mock city does); the reroute
  and the flooded-road closure are agent options off by default (`reroute_on_crash`, `close_roads_on_flood`).
- Garbage bins are not in the Twin yet; the pollution engine's waste features stay in its own tab until they are.
