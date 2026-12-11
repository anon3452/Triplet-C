"""brain/check_twin_link.py without a broker or a Twin: in-process fakes for the consumer, the producer and MCP."""
import json
import os
import queue
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "src"), os.path.join(HERE, "..")]

import check_twin_link as link  # noqa: E402
from citybrain.config import load_config  # noqa: E402
from citybrain.contracts import all_devices  # noqa: E402
from citybrain.mcp_client import TwinError  # noqa: E402

T0 = datetime(2026, 10, 17, 12, 0, 0, tzinfo=timezone.utc)
UNIT = {"tc": "veh/min", "wl": "meters", "pl": "MW", "aq": "AQI", "ec": "call/min"}
TYPE = {"tc": "traffic_camera", "wl": "water_level", "pl": "power_load", "aq": "air_quality", "ec": "emergency_call"}


class Msg:
    def __init__(self, topic, data, err=None):
        self.t, self.d, self.e = topic, (data if isinstance(data, bytes) else json.dumps(data).encode()), err

    def error(self):
        return self.e

    def value(self):
        return self.d

    def topic(self):
        return self.t


class Consumer:
    def __init__(self, msgs):
        self.q = queue.Queue()
        for m in msgs:
            self.q.put(m)
        self.closed = False

    def poll(self, timeout):
        try:
            return self.q.get_nowait()
        except queue.Empty:
            return None

    def close(self):
        self.closed = True


def reading(dev, seq, value=4.0):
    k = dev[3:5]
    return {"reading_id": f"r-{dev}-{seq}", "device_id": dev, "device_type": TYPE[k],
            "ts": (T0 + timedelta(seconds=seq)).strftime("%Y-%m-%dT%H:%M:%SZ"), "seq": seq, "value": value,
            "unit": UNIT[k], "location": f"zone-{dev[1]}", "status": "ok", "sig": "c2ln"}


def cfg(tmp_path):
    return load_config(None, {"source": "live", "guardian": {"mode": "kafka"}, "logs": {"dir": str(tmp_path)}})


def test_kafka_check_accepts_all_42_devices_and_the_verdicts(tmp_path):
    msgs = [Msg("twin.sensors", reading(d, i + 1)) for i, d in enumerate(all_devices())]
    msgs.append(Msg("guardian.verdicts", {"verdict_id": "v-1", "reading_id": "r-z2-wl1-9", "device_id": "z2-wl1",
                                          "verdict": "trusted", "score": 0.97, "ts": "2026-10-17T12:00:10Z"}))
    lines, c = [], Consumer(msgs)
    out = link.check_kafka(cfg(tmp_path), lines.append, seconds=2, consumer=c)
    assert out["ok"] and out["readings"] == 42 and len(out["devices"]) == 42 and out["verdicts"] == 1 and c.closed
    assert any("42 of 42 devices" in s for s in lines)


def test_kafka_check_reports_what_the_brain_would_refuse(tmp_path):
    rogue = reading("z1-tc1", 1)
    rogue["device_id"] = "FIRE-CAM-01"                   # a device the Twin does not have
    msgs = [Msg("twin.sensors", rogue), Msg("twin.sensors", b"{not json"), Msg("twin.sensors", reading("z1-tc2", 2)),
            Msg("guardian.verdicts", {"device_id": "z1-tc1", "verdict": "maybe"})]
    lines = []
    out = link.check_kafka(cfg(tmp_path), lines.append, seconds=1, consumer=Consumer(msgs))
    assert out["ok"] and out["readings"] == 1 and len(out["refused"]) == 2 and len(out["bad_verdicts"]) == 1
    assert any("would refuse" in s and "FIRE-CAM-01" in s for s in lines)


def test_kafka_check_fails_on_a_broker_error(tmp_path):
    lines = []
    out = link.check_kafka(cfg(tmp_path), lines.append, seconds=1,
                           consumer=Consumer([Msg("twin.sensors", {}, err="SASL authentication error")]))
    assert not out["ok"] and "SASL" in out["error"] and lines[-1].startswith("[FAIL]")


class FakeMcp:
    def __init__(self, fail=None):
        self.fail, self.calls = fail, []

    def call_tool(self, name, args):
        self.calls.append(name)
        if self.fail:
            raise self.fail
        if name == "list_devices":
            return [{"device_id": d, "zone_id": f"zone-{d[1]}"} for d in all_devices()]
        return {"sim_time": "2026-10-17T12:00:00Z"}


def test_mcp_check_is_read_only_and_counts_the_devices(tmp_path, monkeypatch):
    monkeypatch.setenv("TWIN_MCP_URL", "http://10.0.0.7:8000/mcp")
    lines, m = [], FakeMcp()
    assert link.check_mcp(cfg(tmp_path), lines.append, client=m)
    assert m.calls == ["list_devices", "get_city_state"] and "42 devices" in lines[0]


def test_mcp_check_reports_a_refused_token_and_a_placeholder_url(tmp_path, monkeypatch):
    monkeypatch.setenv("TWIN_MCP_URL", "http://10.0.0.7:8000/mcp")
    lines = []
    assert not link.check_mcp(cfg(tmp_path), lines.append, client=FakeMcp(TwinError("unauthorized", "401")))
    monkeypatch.setenv("TWIN_MCP_URL", "http://<IP>:8000/mcp")
    assert not link.check_mcp(cfg(tmp_path), lines.append, client=FakeMcp())
    assert "placeholder" in lines[-1]


def test_write_check_sends_one_message_to_brain_decisions(tmp_path):
    class P:
        sent = []

        def produce(self, topic, key, value, on_delivery=None):
            self.sent.append((topic, json.loads(value)))

        def flush(self, t):
            return 0
    p, lines = P(), []
    assert link.write_check(cfg(tmp_path), lines.append, producer=p)
    assert p.sent[0][0] == "brain.decisions" and p.sent[0][1]["type"] == "connection_check"


def test_main_fails_clearly_while_the_address_is_a_placeholder(monkeypatch):
    monkeypatch.setattr(link, "load_dotenv", lambda *a: {})      # keep this machine's .env out of the test
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "<IP>:9094")
    lines = []
    assert link.main(["--skip-mcp", "--seconds", "1"], say=lines.append) == 1
    assert "placeholder" in " ".join(lines) and lines[-1] == "LINK CHECK FAILED"
