"""
City Brain tests (Triplet C): contracts, the reading normaliser, the mock Twin, the trust gate, each agent's rule,
A2A, the HTTP API, and the live source end to end (Kafka readings in, MCP commands out) against a real MCP server.
Run: python -m pytest brain/tests -q
"""
import json
import os
import queue
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "src"), os.path.join(HERE, "..")]

from citybrain.brain import Brain  # noqa: E402
from citybrain.config import load_config  # noqa: E402
from citybrain.contracts import Action, ActionTarget, Event, all_devices  # noqa: E402
from citybrain.sources import ReadingNormaliser  # noqa: E402
from mocks.twin_standin import MockTwin  # noqa: E402

T0 = datetime(2026, 10, 17, 12, 0, 0, tzinfo=timezone.utc)


def cfg(tmp_path, **over):
    c = load_config(None, {"source": "mock", "guardian": {"mode": "mock"}, "logs": {"dir": str(tmp_path)}, **over})
    return c


def warm(b, seconds=300):
    for _ in range(int(seconds / b.cfg.mock.step_s)):
        b.step()


def run_for(b, seconds):
    for _ in range(int(seconds / b.cfg.mock.step_s)):
        b.step()


def reading(dev="z2-wl1", value=3.5, seq=1, ts=T0, **kw):
    fam = {"tc": "traffic_camera", "wl": "water_level", "pl": "power_load", "aq": "air_quality", "ec": "emergency_call"}[dev[3:5]]
    return {"reading_id": f"r-{dev}-{seq}", "device_id": dev, "device_type": fam, "ts": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "seq": seq, "value": value, "unit": "x", "location": f"zone-{dev[1]}", "status": "ok", "sig": "sig-ok", **kw}


def records(b, kind=None):
    return [r for r in b.audit.since(0, 1000000) if kind is None or r["kind"] == kind]


# ---------------------------------------------------------------- contracts
def test_device_ids_and_zones_follow_the_twin():
    devs = all_devices()
    assert len(devs) == 42 and "z1-tc1" in devs and "z6-ec1" in devs
    with pytest.raises(ValueError, match="not a Twin device id"):
        Event(source="mock", type="reading", origin={"layer": "twin", "device_id": "rg-p1", "family": "power_load",
                                                      "kind": "sensor"}, readings={"load": {"value": 1}})
    with pytest.raises(ValueError, match="not a Twin zone"):
        Event(source="mock", type="reading", location={"zone": "K"},
              origin={"layer": "twin", "device_id": "z1-tc1", "family": "traffic_camera", "kind": "sensor"},
              readings={"flow": {"value": 1}})


@pytest.mark.parametrize("target,msg", [
    ({"tool": "set_valve", "device_id": "z1-tc1", "target_state": "open"}, "water_level device"),
    ({"tool": "set_valve", "device_id": "z1-wl1", "target_state": "wide"}, "target_state 'wide'"),
    ({"tool": "switch_grid", "device_id": "z1-pl1", "target_state": "off"}, "target_state 'off'"),
    ({"tool": "dispatch", "zone_id": "zone-9", "incident_type": "fire"}, "zone_id"),
    ({"tool": "dispatch", "zone_id": "zone-1", "incident_type": "party"}, "incident_type 'party'"),
])
def test_action_target_refuses_what_the_twin_would_refuse(target, msg):
    with pytest.raises(ValueError, match=msg):
        ActionTarget(**target)


def test_action_maps_to_the_mcp_call_and_the_decision_message():
    a = Action(trace_id="tr-1", caused_by=["r-z2-wl1-10813", "ev-x"], source="mock", agent="emergency",
               action_type="open_valve", target=ActionTarget(tool="set_valve", device_id="z2-wl1", target_state="open"),
               severity="alert", priority=0, reason="both above 7 m", confidence=0.9, situation_id="emergency:flood:zone-2",
               sim_ts="2026-10-17T18:00:25Z")
    assert a.twin_request() == {"tool": "set_valve", "arguments": {"device_id": "z2-wl1", "target_state": "open",
                                                                   "idempotency_key": a.action_id}}
    d = a.decision("sent", "both above 7 m")
    assert d["action"] == "set_valve" and d["target"] == "z2-wl1" and d["zone_id"] == "zone-2" and d["incident"] == "flood"
    assert d["params"] == {"target_state": "open"} and d["evidence"] == ["r-z2-wl1-10813"] and d["ts"] == "2026-10-17T18:00:25Z"
    assert len(json.dumps(d)) < 1024


# ---------------------------------------------------------------- reading normaliser
def test_normaliser_refuses_rogue_mismatched_replayed_and_delayed_frames():
    n = ReadingNormaliser("mock")
    reg = {d: {"zone_id": f"zone-{d[1]}"} for d in all_devices()}
    ev = n.event(reading("z2-wl1", 4.2, 5), reg)
    assert ev.event_id == "r-z2-wl1-5" and ev.value() == 4.2 and ev.zone == "zone-2" and ev.origin.family == "water_level"
    with pytest.raises(ValueError, match="unregistered device 'rg-p1'"):
        n.event(dict(reading("z2-pl1"), device_id="rg-p1"), reg)
    with pytest.raises(ValueError, match="location"):
        n.event(dict(reading("z3-tc1", 10, 1), location="zone-4"), reg)
    with pytest.raises(ValueError, match="replayed or delayed"):
        n.event(reading("z2-wl1", 4.2, 5), reg)
    n.event(reading("z1-tc1", 30, 1, ts=T0 + timedelta(seconds=60)), reg)
    with pytest.raises(ValueError, match="lags the stream"):
        n.event(reading("z4-tc1", 30, 9, ts=T0 + timedelta(seconds=10)), reg)
    with pytest.raises(ValueError, match="not a number"):
        n.event(reading("z5-aq1", "�#", 2, ts=T0 + timedelta(seconds=60)), reg)


# ---------------------------------------------------------------- mock Twin
def test_mock_twin_answers_like_the_twin():
    t = MockTwin()
    rows = t.request("list_devices", {})
    assert len(rows) == 42 and rows[0]["actuator_state"] == {"signal_plan": "normal"}
    assert t.request("set_valve", {"device_id": "z2-wl1", "target_state": "open"})["valve_position"] == "open"
    from citybrain.mcp_client import TwinError
    with pytest.raises(TwinError) as e:
        t.request("set_valve", {"device_id": "z1-tc1", "target_state": "open"})
    assert e.value.code == "WRONG_DEVICE_TYPE"
    with pytest.raises(TwinError) as e:
        t.request("dispatch", {"incident_type": "fire", "zone_id": "zone-99"})
    assert e.value.code == "ZONE_NOT_FOUND"
    t.inject_event("grid_overload", "zone-3", intensity=1.5)
    t.step(200)                                            # (after 60 s above 114 MW the Twin blacks out)
    assert t.devices["z3-pl1"].value > 108
    t.request("switch_grid", {"device_id": "z3-pl1", "target_state": "shed"})
    assert not t.events and any(j.get("resolved_by") == "actuation:switch_grid" for j in t.journal)


# ---------------------------------------------------------------- the Brain on the mock city
def test_calm_city_produces_no_command(tmp_path):
    b = Brain(cfg(tmp_path))
    warm(b, 900)
    assert b.orch.stats["actions"] == 0 and b.source.twin.commands() == []


def test_flood_opens_both_valves_and_closes_them_back(tmp_path):
    b = Brain(cfg(tmp_path))
    warm(b)
    eid = b.source.twin.inject_event("rain_storm", "zone-2", intensity=3.0, duration_s=1500)
    run_for(b, 1500)
    cmds = [(c["device_id"], c["target_state"]) for c in b.source.twin.commands()]
    assert ("z2-wl1", "open") in cmds and ("z2-wl2", "open") in cmds
    b.source.twin.events.pop(eid, None)                   # the storm is over
    run_for(b, 2400)
    cmds = [(c["device_id"], c["target_state"]) for c in b.source.twin.commands()]
    assert ("z2-wl1", "half") in cmds and ("z2-wl2", "half") in cmds


def test_one_spoofed_sensor_never_opens_a_valve(tmp_path):
    b = Brain(cfg(tmp_path))
    warm(b)
    b.source.twin.inject_attack("device_physical", "z2-wl1", {"value": 9.5})
    run_for(b, 600)
    assert not [c for c in b.source.twin.commands() if c["tool"] == "set_valve"]
    assert b.source.twin.devices["z2-wl1"].status == "isolated"          # the mock Guardian contained it


def test_calls_alone_never_dispatch(tmp_path):
    b = Brain(cfg(tmp_path))
    warm(b)
    # 12 calls/min in zone-6 with normal traffic: emergency asks for camera evidence, gets none, does not dispatch
    orig = b.source.twin._physics

    def more_calls(dt):
        orig(dt)
        b.source.twin.devices["z6-ec1"].value = 12.0
    b.source.twin._physics = more_calls
    run_for(b, 300)
    assert not [c for c in b.source.twin.commands() if c["tool"] == "dispatch"]
    assert any("road_status completed: no trusted camera" in r["summary"] for r in records(b, "a2a"))


def test_hospital_zone_is_transferred_not_shed(tmp_path):
    b = Brain(cfg(tmp_path))
    warm(b)
    b.source.twin.inject_event("grid_overload", "zone-5", intensity=1.5)
    run_for(b, 300)
    states = [c["target_state"] for c in b.source.twin.commands() if c.get("device_id") == "z5-pl1"]
    assert "grid_b" in states and "shed" not in states


def test_degraded_trust_withholds_an_irreversible_dispatch(tmp_path):
    b = Brain(cfg(tmp_path))
    warm(b)
    b.guardian.g.down = True
    b.source.twin.inject_event("traffic_accident", "zone-1", device_id="z1-tc1", intensity=2.0)
    run_for(b, 600)
    assert not [c for c in b.source.twin.commands() if c["tool"] == "dispatch"]
    held = [r for r in records(b, "decision_out") if r["payload"]["status"] == "held"]
    assert held and held[0]["payload"]["action"] == "dispatch"


def test_quarantined_device_is_never_actuated(tmp_path):
    b = Brain(cfg(tmp_path))
    warm(b)
    b.guardian.g.force("z3-pl1", "quarantined", "test: compromised substation")
    b.source.twin.inject_event("grid_overload", "zone-3", intensity=1.5)
    run_for(b, 300)
    assert not [c for c in b.source.twin.commands() if c.get("device_id") == "z3-pl1"]


def test_malformed_push_is_refused_and_brain_keeps_running(tmp_path):
    b = Brain(cfg(tmp_path))
    ok, why = b.orch.ingest_raw("{oops")
    assert not ok and "not JSON" in why
    ok, why = b.orch.ingest_raw({"type": "reading"})
    assert not ok and "origin" in why
    warm(b, 20)
    assert b.orch.stats["malformed"] == 2 and b.orch.stats["events"] > 0


def test_energy_trend_forecast_sheds_early():
    from axes.energy.agent.energy import trend_forecast
    pts = [(i * 2.0, 95 + i * 0.6) for i in range(12)]             # +0.3 MW/s
    f, low = trend_forecast(pts, 45)
    assert 114 < f < 117 and low <= f
    assert trend_forecast([(i * 2.0, 99.0) for i in range(12)], 45)[0] == pytest.approx(99.0)


# ---------------------------------------------------------------- A2A and HTTP
def serve(b):
    from http.server import ThreadingHTTPServer
    from citybrain.server import make_handler
    handler, _ = make_handler(b)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def post(base, path, body, token):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_http_api_auth_validation_and_city_view(tmp_path):
    b = Brain(cfg(tmp_path))
    warm(b, 10)
    srv, base = serve(b)
    tok = b.cfg.brain.token()
    try:
        assert json.loads(urllib.request.urlopen(base + "/v1/health").read())["status"] == "ok"
        ev = b.orch.city.latest["z1-tc1"].model_copy(update={"event_id": "r-z1-tc1-99999", "seq": None}).dump()
        assert post(base, "/v1/events", ev, "wrong")[0] == 401
        code, body = post(base, "/v1/events", {"type": "reading"}, tok)
        assert code == 400 and "origin" in body["error"]["message"]
        assert post(base, "/v1/events", ev, tok)[0] == 202
        city = json.loads(urllib.request.urlopen(base + "/v1/city").read())
        assert set(city["zones"]) == {f"zone-{i}" for i in range(1, 7)}
        assert len(city["zones"]["zone-2"]["devices"]) == 7 and city["source"] == "mock"
        st = json.loads(urllib.request.urlopen(base + "/v1/status").read())
        assert st["source"] == "mock" and st["twin"]["devices"] == 42
        sc = json.loads(urllib.request.urlopen(base + "/v1/scenarios").read())
        assert {"T01", "T03", "T11", "SY04"} <= {s["id"] for s in sc["scenarios"]}
    finally:
        srv.shutdown()


def test_http_a2a_send_and_answer(tmp_path):
    b = Brain(cfg(tmp_path))
    warm(b, 20)
    srv, base = serve(b)
    tok = b.cfg.brain.token()
    try:
        assert post(base, "/v1/a2a/tasks", {"from_agent": "op", "to_agent": "pollution", "skill": "air_status",
                                            "input": {"zone": "zone-3"}, "reason": "test"}, None)[0] == 401
        code, body = post(base, "/v1/a2a/tasks", {"from_agent": "op", "to_agent": "pollution", "skill": "air_status",
                                                  "input": {"zone": "zone-3"}, "reason": "how is the air?"}, tok)
        assert code == 202
        for _ in range(3):
            b.step()
        with urllib.request.urlopen(f"{base}/v1/a2a/tasks/{body['task_id']}") as r:
            t = json.loads(r.read())
        assert t["state"] == "completed" and t["result"]["zone"] == "zone-3" and t["result"]["aqi"] > 0
        with urllib.request.urlopen(f"{base}/v1/a2a/agents") as r:
            cards = {a["axis"]: [s["id"] for s in a["skills"]] for a in json.loads(r.read())["agents"]}
        assert "road_status" in cards["transportation"] and "dispatch_unit" in cards["emergency"]
    finally:
        srv.shutdown()


# ---------------------------------------------------------------- live source: Kafka readings in, MCP commands out
class FakeConsumer:
    def __init__(self):
        self.q = queue.Queue()

    def put(self, data):
        class M:
            def __init__(s, d):
                s.d = json.dumps(d).encode()

            def error(s):
                return None

            def value(s):
                return s.d

            def topic(s):
                return "twin.sensors"
        self.q.put(M(data))

    def poll(self, timeout):
        try:
            return self.q.get(timeout=min(timeout, 0.05))
        except queue.Empty:
            return None

    def close(self):
        pass


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def mcp_twin():
    """A real MCP server (official SDK, streamable HTTP) in front of the mock Twin, with bearer token checking."""
    pytest.importorskip("mcp")
    import uvicorn
    from mcp.server.mcpserver import MCPServer
    twin = MockTwin()
    srv = MCPServer("triplet-c-twin-test")
    calls = []

    def tool(name):
        def f(**kw):
            calls.append((name, kw))
            from citybrain.mcp_client import TwinError
            try:
                return twin.request(name, kw)
            except TwinError as e:
                return {"status": "error", "code": e.code, "message": e.message}
        return f

    @srv.tool()
    def list_devices(zone_id: str = "") -> list:
        return tool("list_devices")(zone_id=zone_id or None)

    @srv.tool()
    def get_city_state() -> dict:
        return tool("get_city_state")()

    @srv.tool()
    def set_valve(device_id: str, target_state: str, idempotency_key: str = "") -> dict:
        return tool("set_valve")(device_id=device_id, target_state=target_state, idempotency_key=idempotency_key)

    app = srv.streamable_http_app()

    async def auth(scope, receive, send):
        headers = dict(scope.get("headers") or [])
        if scope["type"] == "http" and headers.get(b"authorization") != b"Bearer tok-b":
            await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"unauthorized"})
            return
        await app(scope, receive, send)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(auth, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(50):
        if server.started:
            break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/mcp", twin, calls
    server.should_exit = True


def test_live_source_kafka_in_mcp_out(tmp_path, mcp_twin):
    url, twin, calls = mcp_twin
    from citybrain.mcp_client import McpTwinClient
    from citybrain.sources import LiveSource
    c = cfg(tmp_path, source="live", guardian={"mode": "off", "on_missing": "trust"}, kafka={"publish_decisions": False})
    consumer = FakeConsumer()
    src = LiveSource(c, client=McpTwinClient(url, "tok-b", 5), consumer=consumer)
    b = Brain(c, source=src)
    try:
        for i in range(1, 8):                       # both zone-2 sensors above 7 m and rising
            ts = T0 + timedelta(seconds=2 * i)
            consumer.put(reading("z2-wl1", 7.0 + 0.1 * i, i, ts=ts))
            consumer.put(reading("z2-wl2", 7.0 + 0.1 * i, i, ts=ts))
            time.sleep(0.15)
            b.step()
        sent = [kw for name, kw in calls if name == "set_valve"]
        assert {(k["device_id"], k["target_state"]) for k in sent} == {("z2-wl1", "open"), ("z2-wl2", "open")}
        assert all(k["idempotency_key"].startswith("act-") for k in sent)
        assert twin.devices["z2-wl1"].actuator["valve_position"] == "open"
        assert b.status()["twin"]["devices"] == 42
        out = [r["payload"] for r in records(b, "decision_out")]
        assert out and all(d["status"] == "sent" for d in out) and out[0]["evidence"][0].startswith("r-z2-wl")
    finally:
        b.stop()


def test_live_source_reports_a_refused_token(tmp_path, mcp_twin):
    url, _, _ = mcp_twin
    from citybrain.mcp_client import McpTwinClient
    from citybrain.sources import LiveSource
    c = cfg(tmp_path, source="live", guardian={"mode": "off"})
    src = LiveSource(c, client=McpTwinClient(url, "wrong", 3), consumer=FakeConsumer())
    try:
        src.refresh_registry(force=True)
        st = src.status()
        assert not st["connected"] and ("401" in st["last_error"] or "refused" in st["last_error"])
    finally:
        src.close()


# ---------------------------------------------------------------- axis engines as advisors
def test_energy_engine_forecast_is_used_and_readings_are_forwarded(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    got = []

    class Engine(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            zone = self.path.split("zone=")[-1]
            body = json.dumps({"zone": zone, "load_mw": 100, "horizon_s": 45, "recommend": "shed", "reason": "test",
                               "forecast_mw": 118.0 if zone == "zone-4" else 90.0, "p_overload": 0.9}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.endswith("/triplet-c/readings"):      # /triplet-c/grid-state also arrives here
                got.extend(body)
            self.send_response(204)
            self.end_headers()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Engine)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        b = Brain(cfg(tmp_path, engines={"energy_url": f"http://127.0.0.1:{srv.server_address[1]}"}))
        warm(b, 300)
        assert got and all(r["device_type"] == "power_load" for r in got)
        shed = [c for c in b.source.twin.commands() if c["tool"] == "switch_grid"]
        assert [c["device_id"] for c in shed][:1] == ["z4-pl1"]          # only the zone the engine flags
        assert any("energy engine: 118 MW" in r["summary"] for r in records(b, "decision"))
        assert b.status()["engines"]["energy"]["up"]
    finally:
        srv.shutdown()
