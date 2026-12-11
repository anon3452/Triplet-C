"""Kafka wiring (Triplet C shared broker): client settings, guardian.verdicts, brain.decisions.
Runs without a broker: the consumers and the producer are in-process fakes."""
import json
import os
import queue
import sys
import time
from datetime import datetime, timezone

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "src"), os.path.join(HERE, "..")]

from citybrain.config import load_config  # noqa: E402
from citybrain.contracts import Action, ActionTarget, Event  # noqa: E402
from citybrain.guardian import KafkaGuardianSource, verdict_from_wire  # noqa: E402
from citybrain.kafka_io import DecisionPublisher, KafkaSetupError, client_config, group_id  # noqa: E402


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
                return "guardian.verdicts"
        self.q.put(M(data))

    def poll(self, timeout):
        try:
            return self.q.get(timeout=min(timeout, 0.05))
        except queue.Empty:
            return None

    def close(self):
        pass


class FakeProducer:
    def __init__(self):
        self.sent = []

    def produce(self, topic, key, value, on_delivery=None):
        self.sent.append((topic, key.decode(), json.loads(value)))

    def poll(self, t):
        return 0

    def flush(self, t=None):
        return 0


def wire(dev, verdict, score, ts="2026-10-17T12:00:10Z"):
    return {"verdict_id": f"v-{dev}", "reading_id": f"r-{dev}-5", "device_id": dev, "verdict": verdict, "score": score,
            "reason": "neighbour disagrees", "ts": ts}


def test_verdict_from_wire():
    v = verdict_from_wire(wire("z2-wl1", "degraded", 0.4), 30)
    assert v.status == "suspect" and v.device_id == "z2-wl1" and v.event_id == "r-z2-wl1-5" and v.valid_for_s == 30
    with pytest.raises(ValueError):
        verdict_from_wire(wire("z2-wl1", "maybe", 0.4), 30)
    with pytest.raises(ValueError):
        verdict_from_wire(wire("rg-p1", "trusted", 1.0), 30)


def test_kafka_guardian_keys_verdicts_by_device_for_their_validity():
    cfg = load_config(None, {"source": "live"})
    c = FakeConsumer()
    g = KafkaGuardianSource(cfg, consumer=c)
    try:
        c.put(wire("z2-wl1", "untrusted", 0.1))
        end = time.monotonic() + 2
        while "z2-wl1" not in g.by_tc and time.monotonic() < end:
            time.sleep(0.01)
        ev = lambda s: Event(source="live", type="reading", ts=datetime(2026, 10, 17, 12, 0, s, tzinfo=timezone.utc),
                             origin={"layer": "twin", "device_id": "z2-wl1", "family": "water_level", "kind": "sensor"},
                             location={"zone": "zone-2"}, readings={"level": {"value": 9.5}})
        assert g.verdict(ev(20)).status == "untrusted"
        assert g.verdict(ev(59)) is None or g.verdict(ev(59)).status == "untrusted"
        q = Event(source="live", type="reading", twin_status="quarantined",
                  origin={"layer": "twin", "device_id": "z1-pl1", "family": "power_load", "kind": "sensor"},
                  readings={"load": {"value": 180}})
        assert g.verdict(q).status == "quarantined"             # the Twin's own status always wins
    finally:
        g.close()


def test_decision_publisher_writes_the_triplet_c_message():
    cfg = load_config(None, {"source": "live"})
    p = FakeProducer()
    pub = DecisionPublisher(cfg.kafka, cfg.project_root(), producer=p)
    a = Action(trace_id="tr-1", caused_by=["r-z3-pl1-77"], source="live", agent="energy", action_type="load_shed",
               target=ActionTarget(tool="switch_grid", device_id="z3-pl1", target_state="shed"), severity="alert",
               priority=0, reason="z3-pl1 above 108 MW", confidence=0.9, situation_id="energy:overload:zone-3")
    pub(a, "sent", a.reason)
    topic, key, msg = p.sent[0]
    assert topic == "brain.decisions" and key == "z3-pl1"
    assert msg["action"] == "switch_grid" and msg["params"] == {"target_state": "shed"} and msg["status"] == "sent"
    assert msg["incident"] == "grid_overload" and msg["zone_id"] == "zone-3" and msg["evidence"] == ["r-z3-pl1-77"]
    assert pub.status()["published"] == 1


def test_client_config_follows_the_broker_rules(tmp_path, monkeypatch):
    cfg = load_config(None, {"source": "live"})
    for v in ("KAFKA_BOOTSTRAP_SERVERS", "KAFKA_SECURITY_PROTOCOL", "KAFKA_USERNAME", "KAFKA_PASSWORD_FILE",
              "KAFKA_SSL_CA_LOCATION", "KAFKA_SASL_MECHANISM"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("KAFKA_PASSWORD_FILE", str(tmp_path / "missing.password"))
    with pytest.raises(KafkaSetupError, match="password file"):
        client_config(cfg.kafka, tmp_path)
    (tmp_path / "brain.password").write_text("﻿s3cret \n")
    monkeypatch.setenv("KAFKA_PASSWORD_FILE", str(tmp_path / "brain.password"))
    with pytest.raises(KafkaSetupError, match="CA certificate"):
        client_config(cfg.kafka, tmp_path)
    (tmp_path / "ca.crt").write_text("-----BEGIN CERTIFICATE-----\n")
    monkeypatch.setenv("KAFKA_SSL_CA_LOCATION", str(tmp_path / "ca.crt"))
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "10.0.0.5:9094")
    c = client_config(cfg.kafka, tmp_path)
    assert c == {"bootstrap.servers": "10.0.0.5:9094", "security.protocol": "SASL_SSL", "client.id": "city-brain",
                 "sasl.mechanism": "PLAIN", "sasl.username": "brain", "sasl.password": "s3cret",
                 "ssl.ca.location": str(tmp_path / "ca.crt")}
    assert group_id(cfg.kafka, "sensors") == "brain-citybrain-sensors"
    cfg.kafka.group_prefix = "planner"
    with pytest.raises(KafkaSetupError, match="must start with 'brain-'"):
        group_id(cfg.kafka, "sensors")
