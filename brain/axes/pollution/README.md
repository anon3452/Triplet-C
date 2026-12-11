# Pollution (air quality and waste) axis

```
brain/axes/pollution/
├── agent/     the orchestrator's pollution agent (PollutionAgent): live Twin data, decisions sent to the Twin
└── engine/    the waste and air-quality Brain: own simulation, own dashboard
```

## agent/ (live Twin)

`PollutionAgent` follows the City Brain pattern detect → decide → act → explain (`brain/src/citybrain/agents/base.py`).
The orchestrator gives it every trusted Twin event it handles and sends its actions to the Twin's actuators.

- Reads: air AIR-*, noise NOISE-*, bins WGT-*, garbage-truck rounds
- Acts on: WGT-* empty above 90 %, INCIDENTS trigger garbage_collection when 3 bins pass 75 %
- Asks (A2A): transportation `close_car_parks` when a zone's air risk score passes 100, `reopen_car_parks` under 70
- Offers (A2A skill): `air_status` {zone} — the zone's risk score and level, answered at once
- Thresholds: `agents.pollution` in `brain/config/brain.yaml`
- Shown on: the control center's City map, the top bar and the **Live Twin** tab of the domain page

## engine/ (the axis team's Brain)

the waste and air-quality Brain (bin fill forecasting and truck routing, air risk score), with its own mock Twin and mock Guardian. Moved here unchanged by `brain/reorganize.sh`. Its own README, INTERFACE and tests are inside.

- Run: started by `./start_city.sh` or `brain/axes/start_engines.sh` (`python -m demo.live` in `engine/brain`, port 8100)
- Shown on: the **Axis Brain (own simulation)** tab of the control center (port 8100)

### Triplet-C air feed (optional advisor)

The engine can read the Triplet-C Twin's AQI and give the team's air risk score per zone. It only advises: the City Brain orchestrator stays the only component that commands the Twin, and this feed never calls the Twin. The truck planner keeps its own mock bins.

- Start: `cd brain/axes/pollution/engine/brain && pip install -r requirements.txt && python -m demo.live` (port 8100; or `python -m src.service --config config/brain.json`)
- `POST /triplet-c/readings` — JSON list of Triplet-C reading objects; only `air_quality` readings (zN-aq1, AQI) with status `ok` are used. Answer `{"accepted": n, "skipped": [{"reading","why"}]}`. No Bearer token on this route (advisory input, not the Twin push path `/v1/readings`).
- `GET /triplet-c/air?zone=zone-N` → `{"zone": "zone-N", "aqi": float, "risk": float, "level": "normal|warning|high|critical", "reason": "short sentence"}`. A zone with no fresh reading answers `"level": "unknown"`, `aqi`/`risk` null: clean air is never assumed.
- Method (mock feeder, `src/triplet_c_air.py`): the AQI is turned back into concentrations with the inverse US EPA AQI breakpoints, `C = (I − I_lo)·(C_hi − C_lo)/(I_hi − I_lo) + C_lo` (PM2.5 24 h with the 2024 table, O3 8 h ppb — 1 h above AQI 300 — and NO2 1 h ppb). Since an AQI is the maximum of the sub-indices, PM2.5 is assumed dominant (sub-index = AQI) and O3 and NO2 at 0.3 × AQI each (`TripletCAirConfig`). The concentrations then go through `src/air.py` unchanged (Ox, smoothing with t−1, season thresholds, `Risk = max(R_pm, R_ox) + 0.10·min`). The season and the 15 min silence window follow the Twin's sim clock (`ts`). Roughly, in the cold season: AQI < 50 normal, ~55–70 warning, ~70–85 high, above ~88 critical.
- Tests: `tests/test_triplet_c_air.py`
