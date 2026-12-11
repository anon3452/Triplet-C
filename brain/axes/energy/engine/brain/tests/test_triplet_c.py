"""Triplet-C adapter, advisor and advice endpoint (advisory only)."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from energy_brain.adapters.base import PartnerError
from energy_brain.adapters.triplet_c import (GRID_OPTIONS, PRIORITY_ZONES, SUBSTATIONS, GridState, TripletCFeed,
                                             allowed_options, city_descriptor, translate)
from energy_brain.schemas import SwitchCommand, SwitchOperation
from energy_brain.triplet_c import MockTwin, TripletCAdvisor, create_app

T0 = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)
ADVICE_KEYS = {"zone", "load_mw", "forecast_mw", "horizon_s", "p_overload", "recommend", "reason"}


def reading(zone="zone-3", value=80.0, t=0, seq=None, **kw):
    n = zone.split("-")[1]
    r = {"reading_id": f"r-z{n}-pl1-{t}", "device_id": f"z{n}-pl1", "device_type": "power_load",
         "ts": (T0 + timedelta(seconds=t)).strftime("%Y-%m-%dT%H:%M:%SZ"), "seq": t if seq is None else seq,
         "value": value, "unit": "MW", "location": zone, "status": "ok", "sig": "c2ln"}
    r.update(kw)
    return r


def ramp(adv, zone, start, slope, n=40, t0=0):
    for i in range(n):
        adv.ingest([reading(zone, start + slope * i, t0 + i)])


# ------------------------------------------------------------------ adapter

def test_city_descriptor():
    c = city_descriptor()
    assert [z.zone_id for z in c.zones] == [f"zone-{i}" for i in range(1, 7)]
    assert all(z.capacity_kw == 120_000 for z in c.zones)
    assert [z.zone_id for z in c.zones if z.is_priority] == ["zone-5"]
    assert {s.switch_id for s in c.switches} == {f"z{i}-pl1" for i in range(1, 7)}
    assert SUBSTATIONS["z5-pl1"] == "zone-5"


def test_grid_options_model_all_switch_grid_states():
    assert {o.value for o in GRID_OPTIONS} == {"grid_a", "grid_b", "island", "shed", "standby"}
    assert GRID_OPTIONS[GridState.grid_b].factor == 0.85 and GRID_OPTIONS[GridState.shed].factor == 0.40
    z5 = {o.state for o in allowed_options("zone-5")}
    assert z5 == {GridState.grid_a, GridState.grid_b}            # never shed / island / standby
    assert GridState.shed in {o.state for o in allowed_options("zone-3")}


def test_translate_reading():
    rd, why = translate(reading(value=97.5))
    assert why is None and rd.zone_id == "zone-3" and rd.sensor_id == "z3-pl1" and rd.kw == pytest.approx(97500)
    assert translate(reading(device_type="traffic_camera"))[1].startswith("ignored")
    assert "does not match" in translate(reading(location="zone-4"))[1]
    assert "status" in translate(reading(status="quarantined"))[1]
    assert "unknown" in translate({**reading(), "device_id": "z9-pl1"})[1]
    assert "invalid" in translate({"device_id": "z1-pl1"})[1]
    assert translate({**reading(), "_replay": True})[1] is None   # debug markers ignored


def test_feed_never_commands_the_twin():
    feed = TripletCFeed()
    cmd = SwitchCommand(switch_id="z3-pl1", operation=SwitchOperation.open, decision_id="d", reason="test")
    with pytest.raises(PartnerError) as e:
        feed.send_command(cmd)
    assert not e.value.retryable


def test_replay_and_stale_rejected():
    adv = TripletCAdvisor()
    assert adv.ingest([reading(t=5)])["accepted"] == 1
    out = adv.ingest([reading(t=4, seq=4), reading(t=6, seq=5)])
    assert out["accepted"] == 0 and len(out["rejected"]) == 2


# ------------------------------------------------------------------ advice

def test_calm_zone_none():
    adv = TripletCAdvisor()
    ramp(adv, "zone-1", 80, 0.0)
    a = adv.advice("zone-1")
    assert set(a) == ADVICE_KEYS and a["horizon_s"] == 45
    assert a["recommend"] == "none" and a["p_overload"] < 0.05 and a["load_mw"] == pytest.approx(80, abs=0.1)


def test_rising_zone_grid_b():
    adv = TripletCAdvisor()
    ramp(adv, "zone-3", 96, 0.3)                 # 107.7 MW now, ~121 MW in 45 s
    a = adv.advice("zone-3")
    assert a["recommend"] == "grid_b" and a["p_overload"] > 0.3 and a["forecast_mw"] > 114


def test_overloaded_zone_shed_as_last_resort():
    adv = TripletCAdvisor()
    adv.set_grid_state("z3-pl1", GridState.grid_b)
    ramp(adv, "zone-3", 110, 0.25)               # still over 114 MW and rising on grid_b
    a = adv.advice("zone-3")
    assert a["recommend"] == "shed" and "last resort" in a["reason"]


def test_zone5_never_shed():
    adv = TripletCAdvisor()
    for state in (GridState.grid_a, GridState.grid_b):
        adv.set_grid_state("z5-pl1", state)
        adv.zones["zone-5"], adv.state_since["zone-5"] = adv._track(), None   # state held long ago
        ramp(adv, "zone-5", 112, 0.3)
        a = adv.advice("zone-5")
        assert a["recommend"] != "shed"
        assert a["recommend"] == ("grid_b" if state == GridState.grid_a else "none")
    assert "priority" in a["reason"]
    assert {o["state"] for o in adv.options("zone-5")["options"]} <= {"grid_a", "grid_b"}


def test_zone5_never_shed_whole_mock_run():
    adv = TripletCAdvisor()
    twin = MockTwin(adv, incidents={"zone-5": 20, "zone-3": 20})
    for t in range(400):
        adv.ingest(twin.step(1.0))
        a5 = adv.advice("zone-5")
        assert a5["recommend"] != "shed"
        if t == 200:   # orchestrator applies grid_b to zone-5 as advised; zone-5 still must not be shed
            adv.set_grid_state("z5-pl1", GridState.grid_b)


def test_restore_grid_a():
    adv = TripletCAdvisor()
    adv.set_grid_state("z2-pl1", GridState.shed)
    ramp(adv, "zone-2", 30, 0.0)                  # demand at grid_a ~75 MW
    assert adv.advice("zone-2")["recommend"] == "grid_a"


def test_no_restore_right_after_relief():
    adv = TripletCAdvisor()
    ramp(adv, "zone-2", 60, 0.0)
    adv.set_grid_state("z2-pl1", GridState.grid_b)       # just applied at t=39
    ramp(adv, "zone-2", 60, 0.0, n=60, t0=40)            # 60 s later: still inside the 120 s hold
    assert adv.advice("zone-2")["recommend"] == "none"
    ramp(adv, "zone-2", 60, 0.0, n=70, t0=100)           # 130 s after the change
    assert adv.advice("zone-2")["recommend"] == "grid_a"


def test_mock_incident_advice_progression():
    adv = TripletCAdvisor()
    twin = MockTwin(adv, incidents={"zone-3": 30})
    recs = []
    for _ in range(200):
        adv.ingest(twin.step(1.0))
        recs.append(adv.advice("zone-3")["recommend"])
    assert "grid_b" in recs and recs[0] == "none"
    assert all(adv.advice(z)["recommend"] == "none" for z in ("zone-1", "zone-6"))


# ------------------------------------------------------------------ HTTP

def test_http_contract():
    app = create_app(TripletCAdvisor())
    c = TestClient(app)
    r = c.post("/triplet-c/readings", json=[reading("zone-3", 96 + 0.3 * i, i) for i in range(40)]
               + [reading("zone-1", 70, 0, device_type="air_quality")])
    assert r.status_code == 200 and r.json()["accepted"] == 40 and r.json()["rejected"] == []
    a = c.get("/triplet-c/advice", params={"zone": "zone-3"}).json()
    assert set(a) == ADVICE_KEYS and a["zone"] == "zone-3" and a["recommend"] == "grid_b"
    assert isinstance(a["load_mw"], float) and isinstance(a["p_overload"], float) and a["horizon_s"] == 45
    allz = c.get("/triplet-c/advice").json()
    assert [z["zone"] for z in allz["zones"]] == [f"zone-{i}" for i in range(1, 7)]
    assert all(set(z) == ADVICE_KEYS and z["recommend"] in {"none", "shed", "grid_b", "grid_a"}
               for z in allz["zones"])
    assert c.get("/triplet-c/advice", params={"zone": "zone-9"}).status_code == 404
    assert c.post("/triplet-c/grid-state", json={"device_id": "z3-pl1", "state": "grid_b"}).status_code == 200
    assert c.post("/triplet-c/grid-state", json={"device_id": "z3-pl1", "state": "nope"}).status_code == 422
    assert c.get("/triplet-c/options", params={"zone": "zone-3"}).json()["grid_state"] == "grid_b"
    h = c.get("/triplet-c/health").json()
    assert h["mode"] == "advisory" and h["commands_twin"] is False


def test_http_never_calls_out(monkeypatch):
    """The advisor makes no outbound HTTP call while ingesting and advising."""
    import httpx

    def boom(*a, **k):
        raise AssertionError("advisor tried to call out")

    monkeypatch.setattr(httpx.Client, "send", boom)
    adv = TripletCAdvisor()
    twin = MockTwin(adv, incidents={"zone-3": 10})
    for _ in range(120):
        adv.ingest(twin.step())
        adv.all_advice()
