"""Triplet-C air feed: AQI -> inverse EPA AQI -> PM2.5/O3/NO2 -> risk, and /triplet-c/* over HTTP."""
import json
import urllib.error
import urllib.request

import pytest

from mocks import serve as mocks
from src.config import BrainSettings
from src.service import BrainService
from src.triplet_c_air import (NO2_BP, O3_BP, PM25_BP, TripletCAirFeed, aqi_to_pollutants,
                               inverse_aqi)

T0 = "2026-10-17T12:00:00Z"          # Triplet-C sim clock start (cold season)


def aq(dev, zone, value, ts=T0, status="ok", seq=1):
    return {"reading_id": f"r-{dev}-{seq}", "device_id": dev, "device_type": "air_quality",
            "ts": ts, "seq": seq, "value": value, "unit": "AQI", "location": zone,
            "status": status, "sig": "x"}


def forward_aqi(c, table):
    for i_lo, i_hi, c_lo, c_hi in table:
        if c <= c_hi:
            return i_lo + (c - c_lo) * (i_hi - i_lo) / (c_hi - c_lo)
    return 500.0


@pytest.mark.parametrize("table", [PM25_BP, O3_BP, NO2_BP])
@pytest.mark.parametrize("aqi", [0, 10, 35, 50, 75, 100, 150, 200, 250, 350, 500])
def test_inverse_matches_epa_breakpoints(table, aqi):
    c = inverse_aqi(aqi, table)
    if table is O3_BP and aqi > 300:
        return       # 1-hour O3 row: not continuous with the 8-hour rows
    assert forward_aqi(c, table) == pytest.approx(aqi, abs=1e-6)


def test_known_points():
    assert inverse_aqi(50, PM25_BP) == pytest.approx(9.0)
    assert inverse_aqi(100, PM25_BP) == pytest.approx(35.4)
    assert inverse_aqi(150, NO2_BP) == pytest.approx(360)
    assert inverse_aqi(900, PM25_BP) == pytest.approx(325.4)       # clamped at 500
    p = aqi_to_pollutants(100)
    assert p["pm25"] == pytest.approx(35.4)
    assert p["o3"] == pytest.approx(inverse_aqi(30, O3_BP), abs=0.01)
    assert p["no2"] == pytest.approx(inverse_aqi(30, NO2_BP), abs=0.01)


@pytest.mark.parametrize("aqi,level", [(35, "normal"), (60, "warning"), (75, "high"), (150, "critical")])
def test_levels_rise_with_aqi(aqi, level):
    feed = TripletCAirFeed()
    feed.ingest([aq("z1-aq1", "zone-1", aqi)])
    out = feed.assess("zone-1")
    assert out["zone"] == "zone-1" and out["aqi"] == aqi
    assert out["level"] == level
    assert f"AQI {aqi}" in out["reason"] and "cold season" in out["reason"]


def test_smoothing_uses_previous_reading_and_zone_isolation():
    feed = TripletCAirFeed()
    feed.ingest([aq("z2-aq1", "zone-2", 40, ts="2026-10-17T12:00:00Z", seq=1)])
    feed.ingest([aq("z2-aq1", "zone-2", 200, ts="2026-10-17T13:00:00Z", seq=2)])
    out = feed.assess("zone-2")
    single = TripletCAirFeed()
    single.ingest([aq("z2-aq1", "zone-2", 200)])
    assert out["risk"] < single.assess("zone-2")["risk"]       # 0.9*PM(t) + 0.1*PM(t-1)
    assert feed.assess("zone-3")["level"] == "unknown"


def test_skips_untrusted_other_types_and_silent_sensors():
    feed = TripletCAirFeed()
    res = feed.ingest([aq("z4-aq1", "zone-4", 300, status="isolated"),
                       {"device_type": "water_level", "device_id": "z4-wl1", "value": 3},
                       aq("z4-aq1", "zone-4", -5), "nope"])
    assert res["accepted"] == 0 and len(res["skipped"]) == 4
    feed.ingest([aq("z4-aq1", "zone-4", 300, ts="2026-10-17T12:00:00Z"),
                 aq("z5-aq1", "zone-5", 30, ts="2026-10-17T13:00:00Z")])
    out = feed.assess("zone-4")             # silent for 1 h on the Twin clock
    assert out["level"] == "unknown" and out["aqi"] is None


# ---- over HTTP, on the real service ------------------------------------------------------
@pytest.fixture
def base(monkeypatch):
    monkeypatch.setenv("BRAIN_TOKEN", "brain-token-0123456789")
    monkeypatch.setenv("TWIN_TOKEN", "twin-token-0123456789")
    c = mocks.MockCity("http://unset", "brain-token-0123456789", "twin-token-0123456789", tick_real_s=1.0)
    twin_srv, guardian_srv = mocks.start(c, ("127.0.0.1", 0), ("127.0.0.1", 0), run_clock=False)
    settings = BrainSettings(
        listen={"host": "127.0.0.1", "port": 0},
        twin={"url": f"http://127.0.0.1:{twin_srv.server_address[1]}"},
        guardian={"url": f"http://127.0.0.1:{guardian_srv.server_address[1]}", "retry_after_s": 0},
        city={"depot_node": "r0c0", "truck_capacity_kg": 200, "reading_interval_s": 300},
        cycle_s=1000)
    service = BrainService(settings)
    httpd = service.serve(block=False)
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    service.stop()
    for s in (twin_srv, guardian_srv):
        s.shutdown()
        s.server_close()


def call(url, body=None, raw=None):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_http_endpoints(base):
    code, res = call(f"{base}/triplet-c/readings", [aq("z6-aq1", "zone-6", 180)])
    assert code == 200 and res["accepted"] == 1
    code, out = call(f"{base}/triplet-c/air?zone=zone-6")
    assert code == 200
    assert set(out) == {"zone", "aqi", "risk", "level", "reason"}
    assert out["zone"] == "zone-6" and out["aqi"] == 180.0 and out["level"] == "critical"
    assert out["risk"] > 130


def test_http_errors(base):
    assert call(f"{base}/triplet-c/air")[0] == 400
    assert call(f"{base}/triplet-c/readings", {"not": "a list"})[0] == 400
    assert call(f"{base}/triplet-c/readings", raw=b"{oops")[0] == 400
