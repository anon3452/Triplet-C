"""Triplet-C flood feed: water_level readings + mock rain -> /triplet-c/flood."""
import http.server
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from modules.triplet_c_flood import MockRainProvider, TripletCFloodFeed


def wl(dev, zone, value, ts=None, status="ok", seq=1):
    return {"reading_id": f"r-{dev}-{seq}", "device_id": dev, "device_type": "water_level",
            "ts": time.time() if ts is None else ts, "seq": seq, "value": value, "unit": "meters",
            "location": zone, "status": status, "sig": "x"}


def test_baseline_low_water_is_normal():
    feed = TripletCFloodFeed()
    feed.ingest([wl("z1-wl1", "zone-1", 2.5), wl("z1-wl2", "zone-1", 2.0)])
    out = feed.assess("zone-1")
    assert out["zone"] == "zone-1"
    assert out["level"] == "normal"
    assert 0.0 <= out["risk_index"] < 0.30
    factors = {d["factor"]: d for d in out["drivers"]}
    assert factors["river_level_ratio"]["source"] == "triplet-c"
    assert factors["river_level_ratio"]["value"] == pytest.approx(2.5 / 8.0, abs=0.01)
    assert "2.5 m" in out["reason"]


def test_water_above_danger_is_at_least_alert():
    feed = TripletCFloodFeed()
    feed.ingest([wl("z2-wl1", "zone-2", 9.2)])
    out = feed.assess("zone-2")
    assert out["level"] in ("alert", "critical")
    assert "danger" in out["reason"]


def test_storm_raises_risk_and_heavy_storm_plus_high_water_is_critical():
    feed = TripletCFloodFeed()
    feed.ingest([wl("z3-wl1", "zone-3", 9.0)])
    calm = feed.assess("zone-3")["risk_index"]
    feed.rain.set_storm("zone-3", 5)
    out = feed.assess("zone-3")
    assert out["risk_index"] > calm
    assert out["level"] == "critical"
    feed.rain.set_storm("zone-3", 0)              # cleared -> back to baseline
    assert feed.assess("zone-3")["risk_index"] == pytest.approx(calm)


def test_skips_untrusted_stale_and_other_types():
    feed = TripletCFloodFeed()
    res = feed.ingest([
        wl("z4-wl1", "zone-4", 11.0, status="quarantined"),
        {"device_type": "air_quality", "device_id": "z4-aq1", "location": "zone-4", "value": 90},
        wl("z4-wl2", "zone-4", "oops"),
        "not a dict",
    ])
    assert res["accepted"] == 0 and len(res["skipped"]) == 4
    t0 = time.time()
    feed.ingest([wl("z4-wl1", "zone-4", 11.0, ts=t0 - 7200),     # 2 h older than the Twin clock
                 wl("z1-wl1", "zone-1", 3.0, ts=t0)])
    out = feed.assess("zone-4")
    assert out["level"] == "normal"
    assert "no fresh Triplet-C water reading" in out["reason"]


def test_iso_timestamps_and_latest_reading_wins():
    feed = TripletCFloodFeed()
    feed.ingest([wl("z5-wl1", "zone-5", 9.5, ts="2020-01-01T00:00:00Z"),
                 wl("z5-wl1", "zone-5", 3.0)])
    assert "3.0 m" in feed.assess("zone-5")["reason"]


def test_freshness_follows_the_twin_sim_clock():
    feed = TripletCFloodFeed()
    feed.ingest([wl("z1-wl1", "zone-1", 9.4, ts="2026-10-17T12:00:00Z")])   # Twin sim start
    out = feed.assess("zone-1")
    assert "9.4 m" in out["reason"] and out["level"] in ("alert", "critical")


def test_mock_rain_rejects_bad_intensity():
    with pytest.raises(ValueError):
        MockRainProvider().set_storm("zone-1", 7)


# ---- over HTTP, on the real dashboard server ---------------------------------------------
@pytest.fixture
def server(monkeypatch):
    import city_brain_dashboard as dash
    monkeypatch.setattr(dash, "TRIPLET_C_FLOOD", TripletCFloodFeed())
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), dash.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def call(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_http_endpoints(server):
    code, res = call(f"{server}/triplet-c/readings", [wl("z6-wl1", "zone-6", 8.6), wl("z6-wl2", "zone-6", 7.9)])
    assert code == 200 and res["accepted"] == 2
    code, out = call(f"{server}/triplet-c/flood?zone=zone-6")
    assert code == 200
    assert set(out) == {"zone", "risk_index", "level", "drivers", "reason"}
    assert out["zone"] == "zone-6" and out["level"] in ("alert", "critical")
    before = out["risk_index"]
    code, res = call(f"{server}/triplet-c/mock/rain", {"zone": "zone-6", "intensity": 4})
    assert code == 200 and res == {"zone": "zone-6", "intensity": 4}
    _, out = call(f"{server}/triplet-c/flood?zone=zone-6")
    assert out["risk_index"] > before


def test_http_errors(server):
    assert call(f"{server}/triplet-c/flood")[0] == 400
    assert call(f"{server}/triplet-c/readings", {"not": "a list"})[0] == 400
    assert call(f"{server}/triplet-c/mock/rain", {"zone": "zone-1", "intensity": 9})[0] == 400
    assert call(f"{server}/triplet-c/mock/rain", {"zone": "nowhere", "intensity": 2})[0] == 400
