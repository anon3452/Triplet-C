# Energy axis

```
brain/axes/energy/
├── agent/     the orchestrator's energy agent (EnergyAgent): live Twin data, decisions sent to the Twin
└── engine/    the energy team's Brain: own simulation, own dashboard
```

## agent/ (live Twin)

`EnergyAgent` follows the City Brain pattern detect → decide → act → explain (`brain/src/citybrain/agents/base.py`).
The orchestrator gives it every trusted Twin event it handles and sends its actions to the Twin's actuators.

- Reads: GRID-01 reserve, service zones ZONE-*, power meters PWR-*, utility gateways UTIL-*, switches SWT-*
- Acts on: LIGHTS dim at 25 % reserve, ZONE-* cut_power to shed load under 15 % (never a protected zone, vetoed where an emergency is active), restore_power afterwards
- Offers (A2A skills, asked by the emergency agent or a partner): `isolate_feeder` / `restore_feeder` (building fire; rejected in a protected hospital zone), `cut_zone_power` / `restore_zone_power` (critical flood), `street_lights_on` (wins over dimming) / `street_lights_auto`
- Thresholds: `agents.energy` in `brain/config/brain.yaml`
- Shown on: the control center's City map, the top bar and the **Live Twin** tab of the domain page

## engine/ (the axis team's Brain)

the energy team's Brain (FastAPI, grid simulation and forecasting, MCP agent). Moved here unchanged by `brain/reorganize.sh`. Its own README, INTERFACE and tests are inside.

- Run: started by `./start_city.sh` or `brain/axes/start_engines.sh` (`python -m sim.server --port 8400` in `engine/brain`)
- Shown on: the **Axis Brain (own simulation)** tab of the control center (port 8400)

## engine/ as the Triplet-C advisor

For the Triplet-C Twin (6 zones `zone-1`..`zone-6`, one substation `zN-pl1` each, 120 MW rating, blackout above
114 MW for 60 s) the engine runs as an **advisor only**: it never calls the Twin. The orchestrator pushes it the
`power_load` readings, asks for advice, and sends `switch_grid` itself.

```bash
cd brain/axes/energy/engine/brain
PYTHONPATH=src:. ../../../../../.venv/bin/python -m energy_brain.triplet_c --port 8400            # fed over HTTP
PYTHONPATH=src:. ../../../../../.venv/bin/python -m energy_brain.triplet_c --port 8400 --mock \
    --mock-speed 10 --mock-incident zone-3@60                                                     # standalone demo
```

(`--mock` drives a small built-in model of the Twin's power loads; don't push real readings into a mock run.)

| Endpoint | |
|---|---|
| `POST /triplet-c/readings` | list of Triplet-C readings `{"reading_id","device_id","device_type","ts","seq","value","unit","location","status","sig"}` (or `{"readings":[...]}`). Non-`power_load` devices are ignored; bad, `status`≠`ok`, mislocated, stale or replayed readings are rejected with a reason. `sig` is the Guardian's job and is not checked here. |
| `GET /triplet-c/advice?zone=zone-N` | `{"zone","load_mw","forecast_mw","horizon_s":45,"p_overload","recommend":"none\|shed\|grid_b\|grid_a","reason"}` |
| `GET /triplet-c/advice` | `{"zones":[...the same objects, zone-1..zone-6...]}` |
| `POST /triplet-c/grid-state` | optional: the orchestrator reports a `switch_grid` it executed, `{"device_id":"z3-pl1","state":"grid_b"}`, so the advice follows the real state (default `grid_a`) |
| `GET /triplet-c/options?zone=zone-N` | all ranked grid states with forecast, P(overload), score and why not |
| `GET /triplet-c/health`, `GET /triplet-c/city` | status (`"mode":"advisory"`), city descriptor |

How it advises (`src/energy_brain/triplet_c.py`, adapter in `src/energy_brain/adapters/triplet_c.py`):
- 45 s forecast per zone with the engine's `AdaptiveForecaster`; P(overload) against **114 MW** (`decision.p_overload`).
- Each `switch_grid` state scales the zone's demand (grid_a 1.0, grid_b 0.85, island 0.6, shed 0.4, standby 0.2;
  load follows with tau = 120 s). Options are scored with `decision.expected_exposure` plus a service cost.
- Act at P(overload) ≥ 30 % or when measured over 114 MW. Prefer `grid_b`. `shed` only as last resort: grid_b
  not enough **and** measured over 114 MW. `island` / `standby` are modelled but never recommended.
- **Zone-5 (University & Hospital) is never shed** (nor islanded / put on standby); if grid_b is not enough the
  advice is `none` with "operator action needed".
- `grid_a` (restore) once the relief state has held ≥ 120 s and demand at grid_a is under 85 % of 114 MW.

Tests: `cd engine/brain && ../../../../../.venv/bin/python -m pytest tests/test_triplet_c.py`
(the whole engine suite also passes, ~4 min).
