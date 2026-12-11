"""Contract tests for the actual Twin Kafka wire schema."""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from twin_adapter import normalize_twin_wire_reading, verify_twin_reading_signature
from twin_kafka import TwinKafkaConsumer


def signed_reading():
    private = Ed25519PrivateKey.generate()
    public = base64.b64encode(private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )).decode("ascii")
    reading = {
        "reading_id": "r-zone1-wl1-1", "device_id": "z1-wl1",
        "device_type": "water_level", "ts": "2026-10-17T16:11:56Z",
        "seq": 1, "value": 3.5, "unit": "meters", "location": "zone-1", "status": "ok",
    }
    canonical = json.dumps(reading, sort_keys=True, separators=(",", ":")).encode("utf-8")
    reading["sig"] = base64.b64encode(private.sign(canonical)).decode("ascii")
    device = {
        "device_id": "z1-wl1", "zone_id": "zone-1", "device_type": "water_level",
        "unit": "meters", "lat": 36.8, "lon": 10.18,
        "min_val": 0.0, "max_val": 12.0, "status": "ok",
    }
    return reading, device, public


def test_actual_twin_wire_envelope_verifies_and_normalizes_without_inventing_fields():
    item, device, public = signed_reading()
    assert verify_twin_reading_signature(item, public)
    result = normalize_twin_wire_reading(item, device=device, public_key_b64=public, run_id="guardian-stream-1")
    assert result["sensor_type"] == "water_level"
    assert result["unit"] == "meters"
    assert result["sequence_number"] == 1
    assert result["location"] == {"lat": 36.8, "lng": 10.18}
    assert result["signature_verified"] is True
    assert result["require_signature"] is False
    assert result["run_id"] == "guardian-stream-1"
    assert result["physical_min"] == 0.0 and result["physical_max"] == 12.0


def test_actual_twin_wire_signature_is_checked_before_normalization():
    item, device, public = signed_reading()
    item["value"] = 9.0
    result = normalize_twin_wire_reading(item, device=device, public_key_b64=public, run_id="guardian-stream-1")
    assert result["signature_verified"] is False
    assert result["signature_verification_failed"] is True
    assert result["require_signature"] is False


def test_twin_wire_inventory_mismatch_fails_closed():
    item, device, public = signed_reading()
    device["zone_id"] = "zone-2"
    with pytest.raises(ValueError, match="location does not match"):
        normalize_twin_wire_reading(item, device=device, public_key_b64=public, run_id="guardian-stream-1")


def test_twin_kafka_consumer_decodes_batches_and_commits_only_when_requested():
    class Message:
        def __init__(self, payload): self.payload = payload
        def error(self): return None
        def value(self): return self.payload

    class FakeConsumer:
        def __init__(self):
            self.committed = 0
            self.closed = False
        def consume(self, num_messages, timeout):
            assert num_messages == 100
            return [Message(b'{"reading_id":"r1"}')]
        def commit(self, asynchronous):
            assert asynchronous is False
            self.committed += 1
        def close(self): self.closed = True

    raw = FakeConsumer()
    consumer = TwinKafkaConsumer(raw)
    assert consumer.consume_batch() == [{"reading_id": "r1"}]
    assert raw.committed == 0
    consumer.commit()
    assert raw.committed == 1
    consumer.close()
    assert raw.closed


def test_actual_twin_reading_enters_guardian_api_only_after_ed25519_verification(monkeypatch):
    import unified_api
    from fastapi.testclient import TestClient
    from integration_service import service

    item, device, public = signed_reading()
    manifest = {"list_devices": [device], "device_keys": {device["device_id"]: public},
                "tool_names": ["list_devices", "get_device_key", "get_city_state"]}
    monkeypatch.setenv("TWIN_BASE_URL", "http://twin.invalid")
    monkeypatch.setenv("GUARDIAN_TWIN_BEARER_KEY", "test-twin-bearer")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setattr(unified_api, "_ensure_twin_discovery", lambda run_id: manifest)
    unified_api._latest_twin_run_id = None
    unified_api._latest_twin_sim_time = None
    unified_api._twin_delivery_cache.clear()
    unified_api._last_tick_by_run.clear()
    service.reset()
    try:
        client = TestClient(unified_api.app)
        response = client.post("/api/integrations/twin/event", json={
            "event": "readings", "data": {"run_id": "guardian-stream-test", "readings": [item]},
        })
        client.close()
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["processed"] == 1
        evaluation = body["results"][0]["evaluation"]
        assert evaluation["layer_a"]["signature"] == "verified"
        assert evaluation["layer_a"]["status"] == "passed"
        assert evaluation["original_reading"]["unit"] == "meters"
        assert evaluation["original_reading"]["require_signature"] is False
    finally:
        service.reset()
        unified_api._latest_twin_run_id = None
        unified_api._twin_delivery_cache.clear()
        unified_api._last_tick_by_run.clear()


@pytest.mark.parametrize(("raw", "reason"), [
    (b"not-json", "invalid_utf8_json"), (b"[]", "record_not_json_object"),
])
def test_kafka_consumer_marks_malformed_records_for_acknowledged_skip(raw, reason):
    class Message:
        def error(self): return None
        def value(self): return raw
    class FakeConsumer:
        def consume(self, num_messages, timeout): return [Message()]
        def commit(self, asynchronous): pass
        def close(self): pass
    assert TwinKafkaConsumer(FakeConsumer()).consume_batch() == [{"__guardian_parse_error": reason}]


def test_guardian_containment_routes_call_real_twin_tools_and_mirror_success(monkeypatch):
    import unified_api
    from fastapi.testclient import TestClient
    from integration_service import service

    calls = []
    def fake_call(name, arguments, **kwargs):
        calls.append((name, arguments))
        return {"status": "ok", "device_id": arguments.get("device_id"), "new_status": "quarantined"}
    monkeypatch.setattr(unified_api, "call_twin_tool_sync", fake_call)
    monkeypatch.setenv("TWIN_BASE_URL", "http://twin.invalid")
    monkeypatch.setenv("GUARDIAN_TWIN_BEARER_KEY", "test-twin-bearer")
    monkeypatch.setenv("DEMO_MODE", "true")
    service.reset()
    client = TestClient(unified_api.app)
    try:
        quarantined = client.post("/quarantine_device/z1-wl1")
        assert quarantined.status_code == 200, quarantined.text
        assert service.reputation.get("z1-wl1").quarantined is True
        reinstated = client.post("/reinstate_device/z1-wl1")
        assert reinstated.status_code == 200, reinstated.text
        assert service.reputation.get("z1-wl1").quarantined is False
        assert calls == [
            ("quarantine_device", {"device_id": "z1-wl1"}),
            ("reinstate_device", {"device_id": "z1-wl1"}),
        ]
    finally:
        client.close()
        service.reset()


def test_guardian_does_not_mirror_containment_when_twin_rejects(monkeypatch):
    import unified_api
    from fastapi.testclient import TestClient
    from integration_service import service

    monkeypatch.setattr(unified_api, "call_twin_tool_sync", lambda *a, **k: {
        "status": "error", "code": "DEVICE_NOT_FOUND",
    })
    monkeypatch.setenv("TWIN_BASE_URL", "http://twin.invalid")
    monkeypatch.setenv("GUARDIAN_TWIN_BEARER_KEY", "test-twin-bearer")
    monkeypatch.setenv("DEMO_MODE", "true")
    service.reset()
    client = TestClient(unified_api.app)
    try:
        response = client.post("/quarantine_device/missing-device")
        assert response.status_code == 409
        assert response.json()["detail"] == "DEVICE_NOT_FOUND"
        assert service.reputation.get("missing-device").quarantined is False
    finally:
        client.close()
        service.reset()


def test_bad_twin_signature_is_a_layer_a_security_rejection_not_a_silent_skip():
    from integration_service import GuardianIntegration

    item, device, public = signed_reading()
    item["value"] = 9.0
    payload = normalize_twin_wire_reading(item, device=device, public_key_b64=public, run_id="guardian-stream-1")
    result = GuardianIntegration().process_reading(payload)
    assert result["layer_a"]["status"] == "failed"
    assert result["layer_a"]["signature"] == "failed"
    assert result["rejection_reason"] == "invalid_signature"
    assert result["ml"]["status"] == "skipped_security_gate"
