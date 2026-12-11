"""
Contract tests against the Triplet C Twin (github.com/anon3452/Triplet-C).

tests/fixtures/triplet_c_twin_contract.json is a copy of what the Twin team publishes: the MCP tool schemas and the
Kafka reading schema (twin/tests/contract_snapshot.json), the 42-device template and the values the Twin accepts
(twin/src/twin/simulation.py). If the Twin changes its contract, refresh the fixture and these tests say what broke.

Also covered: the Twin team's review notes (27-30 Nov) - readings arrive on Kafka twin.sensors (not REST), commands
are the four MCP tools, and the city has only traffic, water, power, air and emergency-call devices in 6 zones
(no fire cameras, parking barriers, bins, named switches or earthquakes) - and the secrets the broker host sent.
Run: python -m pytest brain/tests -q
"""
import json
import os
import queue
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "src"), os.path.join(HERE, "..")]

from citybrain.brain import Brain  # noqa: E402
from citybrain.config import load_config, load_dotenv  # noqa: E402
from citybrain.contracts import (DEVICE_SUFFIXES, FAMILIES, GRID_STATES, INCIDENT_TYPES, SIGNAL_PLANS,  # noqa: E402
                                 TWIN_STATUSES, UNITS, VALVE_STATES, ZONES, Action, ActionTarget,
                                 all_devices, family_of)
from citybrain.guardian import OffGuardianSource, verdict_from_wire  # noqa: E402
from citybrain.kafka_io import KafkaSetupError, client_config  # noqa: E402
from citybrain.sources import LiveSource, ReadingNormaliser  # noqa: E402
from mocks.twin_standin import MockTwin  # noqa: E402

FIX = os.path.join(HERE, "fixtures", "triplet_c_twin_contract.json")
with open(FIX, encoding="utf-8") as _f:
    TWIN = json.load(_f)
PROJECT = os.path.abspath(os.path.join(HERE, "..", ".."))
T0 = datetime(2026, 10, 17, 12, 0, 0, tzinfo=timezone.utc)
TEMPLATE = {t["suffix"]: t for t in TWIN["device_templates"]}


def cfg(tmp_path, **over):
    return load_config(None, {"source": "mock", "guardian": {"mode": "off", "on_missing": "trust"},
                              "logs": {"dir": str(tmp_path)}, **over})


def twin_reading(dev, value=None, seq=1, ts=T0, **kw):
    """A reading exactly as the Twin's kafka_streamer builds it (TwinSensorReading)."""
    t = TEMPLATE[dev.split("-")[1]]
    v = round((t["min"] + t["max"]) / 2 if value is None else value, 2)
    r = {"reading_id": f"r-{dev}-{seq}", "device_id": dev, "device_type": t["type"],
         "ts": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "seq": seq, "value": v, "unit": t["unit"],
         "location": f"zone-{dev[1]}", "status": "ok", "sig": TWIN["reading_example"]["sig"]}
    r.update(kw)
    return r


def schema_check(tool, args):
    """The MCP tool's JSON schema (required keys, no unknown key, string values) applied to our arguments."""
    s = TWIN["tools"][tool]
    missing = set(s.get("required", [])) - set(args)
    unknown = set(args) - set(s["properties"])
    assert not missing and not unknown, f"{tool}{args}: missing {missing}, unknown {unknown}"
    for k, v in args.items():
        p = s["properties"][k]
        types = {p["type"]} if "type" in p else {a["type"] for a in p.get("anyOf", [])}
        assert "string" in types and isinstance(v, str), f"{tool}.{k} must be a string, got {v!r}"


# ---------------------------------------------------------------- the city the Twin really has
def test_the_city_is_the_twins_42_devices_in_6_zones():
    assert list(ZONES) == TWIN["zones"]
    assert list(DEVICE_SUFFIXES) == [t["suffix"] for t in TWIN["device_templates"]]
    for t in TWIN["device_templates"]:
        assert FAMILIES[t["suffix"][:2]] == t["type"] and UNITS[t["type"]] == t["unit"]
    assert len(all_devices()) == 42
    schema = TWIN["kafka_reading_schema"]["properties"]
    assert sorted(set(FAMILIES.values())) == sorted(schema["device_type"]["enum"])
    assert list(TWIN_STATUSES) == schema["status"]["enum"]


def test_brain_actuation_values_are_exactly_what_the_twin_accepts():
    assert set(INCIDENT_TYPES) == set(TWIN["known_incidents"])
    assert list(SIGNAL_PLANS) == TWIN["allowed_signal_plans"]
    assert list(GRID_STATES) == TWIN["allowed_grid_states"]
    assert list(VALVE_STATES) == [s for s in TWIN["allowed_valve_states"] if "%" not in s]


def every_brain_command():
    for dev in all_devices():
        fam = family_of(dev)
        tool, states = {"traffic_camera": ("set_signal_plan", SIGNAL_PLANS), "water_level": ("set_valve", VALVE_STATES + ("40%",)),
                        "power_load": ("switch_grid", GRID_STATES)}.get(fam, (None, ()))
        for s in states:
            yield ActionTarget(tool=tool, device_id=dev, target_state=s)
    for z in ZONES:
        for inc in INCIDENT_TYPES:
            yield ActionTarget(tool="dispatch", zone_id=z, incident_type=inc)


def test_every_command_the_brain_can_send_matches_the_twin_tool_schema():
    n = 0
    for t in every_brain_command():
        a = Action(trace_id="tr-x", source="live", agent="emergency", action_type="contract", target=t, severity="alert",
                   priority=1, reason="contract test", confidence=0.9)
        req = a.twin_request()
        assert req["tool"] in ("dispatch", "set_signal_plan", "set_valve", "switch_grid")
        schema_check(req["tool"], req["arguments"])
        assert len(req["arguments"]["idempotency_key"]) <= 64
        n += 1
    assert n == 6 * 2 * 5 + 6 * 2 * 4 + 6 * 5 + 6 * 7       # signals, valves (+ a ratio), grids, dispatches


@pytest.mark.parametrize("target", [
    dict(tool="dispatch", zone_id="zone-6", incident_type="earthquake"),           # no earthquakes in the Twin
    dict(tool="dispatch", zone_id="zone-3", incident_type="garbage_collection"),   # no bins (maybe later)
    dict(tool="dispatch", zone_id="zone-J", incident_type="flood"),                # the old Godot zones A..L
    dict(tool="set_signal_plan", device_id="z1-wl1", target_state="green_wave"),   # wrong device type
    dict(tool="set_valve", device_id="FLOOD-02", target_state="open"),             # old named devices
    dict(tool="switch_grid", device_id="z3-pl1", target_state="off"),              # old named switches
    dict(tool="set_signal_plan", device_id="z1-tc1", target_state="stop_traffic"),
    dict(tool="set_valve", device_id="z2-wl1", target_state="150%"),
])
def test_commands_for_devices_the_twin_does_not_have_are_refused(target):
    with pytest.raises(ValueError):
        ActionTarget(**target)


def test_brain_only_queries_tools_the_twin_offers():
    from citybrain.sources import TwinBackedSource
    assert TwinBackedSource.QUERIES <= set(TWIN["tools"])
    schema_check("list_devices", {})
    schema_check("get_city_state", {})
    schema_check("get_command_result", {"idempotency_key": "act-1"})


# ---------------------------------------------------------------- Kafka twin.sensors in
def test_the_twin_documented_reading_is_accepted_as_is():
    ev = ReadingNormaliser("live").event(TWIN["reading_example"], {})
    assert ev.origin.device_id == "z1-tc1" and ev.zone == "zone-1" and ev.value() == 87.54
    assert ev.reading_id == "r-z1-tc1-7559" and ev.seq == 7559 and ev.ts == datetime(2026, 10, 17, 16, 11, 56, tzinfo=timezone.utc)


def test_a_reading_from_each_of_the_42_devices_is_accepted():
    norm = ReadingNormaliser("live")
    for i, dev in enumerate(all_devices()):
        ev = norm.event(twin_reading(dev, seq=i + 1), {})
        assert ev.zone == f"zone-{dev[1]}" and ev.origin.family == family_of(dev)


@pytest.mark.parametrize("status", TWIN["kafka_reading_schema"]["properties"]["status"]["enum"])
def test_every_status_and_both_location_shapes_of_the_twin_schema_are_accepted(status):
    norm = ReadingNormaliser("live")
    ev = norm.event(twin_reading("z2-wl1", 4.0, seq=1, status=status), {})
    assert ev.twin_status == status
    obj = twin_reading("z2-wl2", 4.0, seq=1, location={"zone_id": "zone-2", "lat": 36.8185, "lon": 10.305})
    assert norm.event(obj, {}).zone == "zone-2"
    with pytest.raises(ValueError):                    # an object that names another zone is still refused
        norm.event(twin_reading("z3-wl1", 4.0, seq=1, location={"zone_id": "zone-1"}), {})


@pytest.mark.parametrize("status, mode", [("ok", "normal"), ("modelled", "degraded"), ("rolled_back", "blocked"),
                                          ("isolated", "blocked"), ("quarantined", "blocked")])
def test_twin_status_decides_how_far_the_reading_is_trusted(tmp_path, status, mode):
    ev = ReadingNormaliser("live").event(twin_reading("z2-wl1", 8.0, status=status), {})
    v = OffGuardianSource().verdict(ev)
    b = Brain(cfg(tmp_path))
    try:
        assert b.orch._mode(v) == mode                 # the orchestrator's trust gate
    finally:
        b.stop()
    expected = {"normal": None, "degraded": "suspect", "blocked": ("untrusted", "quarantined")}[mode]
    if expected is None:
        assert v is None
    else:
        assert v.status in (expected if isinstance(expected, tuple) else (expected,)) and v.reason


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


def flood(b, consumer, status="ok", n=7):
    for i in range(1, n + 1):                           # both zone-2 sensors above 7 m and rising
        ts = T0 + timedelta(seconds=2 * i)
        consumer.put(twin_reading("z2-wl1", 7.0 + 0.1 * i, i, ts=ts, status=status))
        consumer.put(twin_reading("z2-wl2", 7.0 + 0.1 * i, i, ts=ts, status=status))
        time.sleep(0.12)
        b.step()


def valve_calls(twin):
    return [(d, s) for (tool, d, s) in getattr(twin, "_contract_calls", []) if tool == "set_valve"]


class RecordingTwin(MockTwin):
    """The Twin stand-in answering MCP tool calls, recording each one (as the Twin's command ledger would)."""

    def request(self, method, params, request_id=None):
        if method in ("set_valve", "set_signal_plan", "switch_grid", "dispatch"):
            schema_check(method, params)
            self.__dict__.setdefault("_contract_calls", []).append(
                (method, params.get("device_id") or params.get("zone_id"), params.get("target_state") or params.get("incident_type")))
        return super().request(method, params, request_id)


def test_live_pipeline_kafka_reading_to_mcp_valve_command(tmp_path):
    c = cfg(tmp_path, source="live", kafka={"publish_decisions": False})
    twin, consumer = RecordingTwin(), FakeConsumer()
    b = Brain(c, source=LiveSource(c, client=twin, consumer=consumer))
    try:
        flood(b, consumer)
        assert set(valve_calls(twin)) == {("z2-wl1", "open"), ("z2-wl2", "open")}
    finally:
        b.stop()


def test_live_pipeline_never_acts_on_rolled_back_readings(tmp_path):
    c = cfg(tmp_path, source="live", kafka={"publish_decisions": False})
    twin, consumer = RecordingTwin(), FakeConsumer()
    b = Brain(c, source=LiveSource(c, client=twin, consumer=consumer))
    try:
        flood(b, consumer, status="rolled_back")
        assert valve_calls(twin) == []
        ignored = [r for r in b.audit.since(0, 100000) if r["kind"] == "ignored"]
        assert ignored and any("rolled back" in r["summary"] for r in ignored)
    finally:
        b.stop()


def test_live_pipeline_traffic_jam_green_wave_then_normal(tmp_path):
    """Phase-1 TR01 (rush-hour jam) on the Twin's cameras: set_signal_plan green_wave on the jammed camera, normal after."""
    c = cfg(tmp_path, source="live", kafka={"publish_decisions": False})
    twin, consumer = RecordingTwin(), FakeConsumer()
    b = Brain(c, source=LiveSource(c, client=twin, consumer=consumer))
    try:
        for i, flow in enumerate([150, 155, 160, 158, 100, 95, 90, 92], start=1):
            ts = T0 + timedelta(seconds=2 * i)
            consumer.put(twin_reading("z1-tc1", flow, i, ts=ts))
            consumer.put(twin_reading("z1-tc2", 60, i, ts=ts))
            time.sleep(0.12)
            b.step()
        plans = [(d, st) for (tool, d, st) in twin._contract_calls if tool == "set_signal_plan"]
        assert plans == [("z1-tc1", "green_wave"), ("z1-tc1", "normal")]
    finally:
        b.stop()


# ---------------------------------------------------------------- guardian.verdicts in, brain.decisions out
def test_guardian_verdict_example_and_brain_decision_follow_integration_md():
    v = verdict_from_wire(TWIN["verdict_example"], 30)
    assert v.device_id == "z2-wl1" and v.status == "untrusted" and v.event_id == "r-z2-wl1-10813"
    a = Action(trace_id="tr-x", source="live", agent="emergency", action_type="open_valves", severity="alert",
               priority=1, reason="flood", confidence=0.9, caused_by=["r-z2-wl1-10813"], situation_id="emergency:flood:zone-2",
               target=ActionTarget(tool="set_valve", device_id="z2-wl1", target_state="open"), sim_ts="2026-10-17T18:00:25Z")
    d = a.decision("held", "evidence untrusted by the Guardian")
    ex = TWIN["decision_example"]
    assert set(ex) <= set(d)
    assert {k: d[k] for k in ("incident", "zone_id", "action", "target", "params", "evidence", "status", "ts")} == \
           {k: ex[k] for k in ("incident", "zone_id", "action", "target", "params", "evidence", "status", "ts")}
    assert len(json.dumps(d).encode()) < 1024


# ---------------------------------------------------------------- connection settings and the secrets
def test_dotenv_fills_missing_settings_and_the_shell_wins(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# c\nKAFKA_BOOTSTRAP_SERVERS=10.0.0.7:9094\nexport TWIN_MCP_URL="http://10.0.0.7:8000/mcp"\n'
                   "MCP_BRAIN_TOKEN=abc # comment\nKAFKA_USERNAME=brain\n", encoding="utf-8")
    for k in ("KAFKA_BOOTSTRAP_SERVERS", "TWIN_MCP_URL", "MCP_BRAIN_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("KAFKA_USERNAME", "from-shell")
    done = load_dotenv(env)
    assert os.environ["KAFKA_BOOTSTRAP_SERVERS"] == "10.0.0.7:9094"
    assert os.environ["TWIN_MCP_URL"] == "http://10.0.0.7:8000/mcp" and os.environ["MCP_BRAIN_TOKEN"] == "abc"
    assert os.environ["KAFKA_USERNAME"] == "from-shell" and "KAFKA_USERNAME" not in done
    assert load_dotenv(tmp_path / "missing.env") == {}


def test_placeholder_broker_address_is_refused_with_a_clear_message(tmp_path, monkeypatch):
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "<IP>:9094")
    with pytest.raises(KafkaSetupError, match="placeholder"):
        client_config(cfg(tmp_path).kafka, tmp_path)


SECRETS = os.path.join(PROJECT, "secrets")
have_secrets = os.path.isfile(os.path.join(SECRETS, "ca.crt")) and os.path.isfile(os.path.join(SECRETS, "brain.password"))


@pytest.mark.skipif(not have_secrets, reason="secrets/ca.crt and secrets/brain.password not on this machine")
def test_the_broker_secrets_are_in_place_and_well_formed(tmp_path, monkeypatch):
    for k in ("KAFKA_PASSWORD_FILE", "KAFKA_SSL_CA_LOCATION", "KAFKA_USERNAME", "KAFKA_SECURITY_PROTOCOL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "192.0.2.1:9094")      # documentation address: never dialled here
    conf = client_config(cfg(tmp_path).kafka, __import__("pathlib").Path(PROJECT))
    assert conf["security.protocol"] == "SASL_SSL" and conf["sasl.username"] == "brain"
    assert len(conf["sasl.password"]) >= 16 and "\n" not in conf["sasl.password"]
    ctx = ssl.create_default_context(cafile=conf["ssl.ca.location"])          # a real PEM CA certificate
    certs = ctx.get_ca_certs()
    assert any(dict(x[0] for x in c["subject"]).get("commonName") == "Triplet C Kafka CA" for c in certs)
    ck = pytest.importorskip("confluent_kafka")
    ck.Producer(dict(conf, **{"socket.connection.setup.timeout.ms": 1000})).flush(0)   # librdkafka loads the CA


def test_secrets_never_reach_git():
    with open(os.path.join(PROJECT, ".gitignore"), encoding="utf-8") as f:
        ignored = {line.strip() for line in f}
    assert {"secrets/", ".env", "*.password", "*.crt"} <= ignored


def test_testbook_matches_the_scenario_files():
    sys.path.insert(0, os.path.join(PROJECT, "scenarios"))
    import make_testbook
    with open(os.path.join(PROJECT, "TESTBOOK.md"), encoding="utf-8") as f:
        assert f.read() == make_testbook.render(), "run python scenarios/make_testbook.py"


def test_mcp_unreachable_is_held_and_a_twin_error_is_refused(tmp_path):
    from citybrain.mcp_client import TwinError

    class Twin(RecordingTwin):
        answer = None

        def request(self, method, params, request_id=None):
            if method == "set_valve" and self.answer:
                raise self.answer
            return super().request(method, params, request_id)
    for err, status in ((TwinError("city_unreachable", "cannot reach the Twin MCP server"), "held"),
                        (TwinError("DEVICE_CONTAINED", "z2-wl1 is isolated"), "refused")):
        c = cfg(tmp_path, source="live", kafka={"publish_decisions": False})
        twin, consumer = Twin(), FakeConsumer()
        twin.answer = err
        b = Brain(c, source=LiveSource(c, client=twin, consumer=consumer))
        try:
            flood(b, consumer)
            out = [r["payload"] for r in b.audit.since(0, 100000) if r["kind"] == "decision_out"
                   and r["payload"]["action"] == "set_valve"]
            assert out and {d["status"] for d in out} == {status}, (status, out)
        finally:
            b.stop()
