# Emergency axis

```
brain/axes/emergency/
├── agent/     the orchestrator's emergency agent (EmergencyAgent): live Twin data, decisions sent to the Twin
└── engine/    the emergency team's Brain: own simulation, own dashboard
```

## agent/ (live Twin)

`EmergencyAgent` follows the City Brain pattern detect → decide → act → explain (`brain/src/citybrain/agents/base.py`).
The orchestrator gives it every trusted Twin event it handles and sends its actions to the Twin's actuators.

- Reads: seismic, flood, weather; Twin incidents (fires, crashes, water-main breaks)
- Acts on: INCIDENTS dispatch (extra fire / ambulance / police / tow units), ZONE-* cut/restore water after a confirmed earthquake, VLV-* close for a water-main break
- Building fire: one more fire engine, an ambulance and a police car (every kind of emergency vehicle). Flood: an ambulance on standby next to the water (INCIDENTS send_unit), recalled when it is over. Earthquake: the epicentre is fixed once confirmed, everything happens in that zone.
- Asks the other axes (A2A, `brain/src/citybrain/a2a.py`): transportation `green_wave` for every fire engine, ambulance and police car on its way to a scene (and an ambulance carrying a patient to hospital), `stop_traffic` / `resume_traffic` (zone only) for a confirmed earthquake, `close_car_parks` / `reopen_car_parks` and `detour_traffic` / `end_detour` for a flood; energy `isolate_feeder` / `restore_feeder` for a building fire, `cut_zone_power` / `restore_zone_power` for a critical flood, `street_lights_on` / `street_lights_auto` for a storm
- Offers (A2A skill): `dispatch_unit` {incident, kind} — one more unit to an open incident
- Thresholds: `agents.emergency` in `brain/config/brain.yaml`
- Shown on: the control center's City map, the top bar and the **Live Twin** tab of the domain page

## engine/ (the axis team's Brain)

the emergency team's Brain (LangGraph orchestrator with PLUM earthquake, flood, storm, tsunami and crime engines, SQLite audit, own dashboard). It works on its own data in Tunis lat/lon. Moved here unchanged by `brain/reorganize.sh`. Its own README, INTERFACE and tests are inside.

- Run: `cd brain/axes/emergency/engine && pip install -r requirements.txt && python src/city_brain_dashboard.py` (see its README.md)
- Shown on: the **Axis Brain (own simulation)** tab of the control center (port its own dashboard)

### Triplet-C flood feed (optional advisor)

The engine can read the Triplet-C Twin's water levels and give a flood risk per zone. It only advises: the City Brain orchestrator stays the only component that commands the Twin, and this engine never calls the Twin.

- Start: `cd brain/axes/emergency/engine && pip install -r requirements.txt && python src/city_brain_dashboard.py` (port 8085)
- `POST /triplet-c/readings` — JSON list of Triplet-C reading objects (`{"reading_id","device_id","device_type","ts","seq","value","unit","location":"zone-N","status","sig"}`). Only `water_level` readings with status `ok` are kept (latest per device); the answer is `{"accepted": n, "skipped": [{"reading","why"}]}`.
- `POST /triplet-c/mock/rain` — `{"zone": "zone-N", "intensity": 1..5}` sets a mock `rain_storm` in that zone (`0` clears it). Without it the mock rain/soil/forecast is a constant dry baseline.
- `GET /triplet-c/flood?zone=zone-N` → `{"zone": "zone-N", "risk_index": 0..1, "level": "normal|watch|alert|critical", "drivers": [{"factor","value","contribution","source"}], "reason": "short sentence"}`
- Method: `src/modules/flood_engine.py` unchanged. The zone's highest fresh water level becomes `river_level_m` against a flood stage of 8 m (the Twin's danger mark); rainfall, soil saturation and the 24 h forecast come from the mock provider (`src/modules/triplet_c_flood.py`, table `RAIN_TABLE`). Levels: low→normal, watch→watch, warning→alert, critical→critical, and water above 8 m is at least `alert`. Freshness (60 min) is measured on the Twin's own sim clock (the newest `ts` received), not wall time.
- Quake, tsunami, storm and crime hotspot stay on their existing mock feeds.
- Tests: `tests/test_triplet_c_flood.py`
