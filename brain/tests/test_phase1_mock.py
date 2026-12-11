"""
Phase-1 mock extension (seismic stations, waste bins, garbage truck, rush hour): mock only, off by default, and
never visible to the live path or the Triplet C contract.
Run: python -m pytest brain/tests -q
"""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "src"), os.path.join(HERE, "..")]

from citybrain.brain import Brain  # noqa: E402
from citybrain.config import load_config  # noqa: E402
from citybrain.contracts import (ActionTarget, family_of, mock_extensions, set_mock_extensions,  # noqa: E402
                                 tools)
from citybrain.scenario import ScenarioRunner, load_scenarios  # noqa: E402
from citybrain.sources import ReadingNormaliser  # noqa: E402
from mocks.twin_standin import MockTwin  # noqa: E402
from citybrain.mcp_client import TwinError  # noqa: E402


@pytest.fixture(autouse=True)
def extension_off():
    set_mock_extensions(False)
    yield
    set_mock_extensions(False)


def test_extension_is_off_by_default_and_the_live_contract_is_unchanged():
    assert mock_extensions() is False
    assert family_of("z3-ss1") is None and family_of("z3-bn1") is None
    assert tools() == ("dispatch", "set_signal_plan", "set_valve", "switch_grid")
    with pytest.raises(ValueError):
        ActionTarget(tool="dispatch", zone_id="zone-3", incident_type="earthquake")
    with pytest.raises(ValueError):
        ActionTarget(tool="empty_bin", device_id="z3-bn1", target_state="empty")
    r = {"reading_id": "r-z3-ss1-1", "device_id": "z3-ss1", "device_type": "seismic", "ts": "2026-10-17T12:00:00Z",
         "seq": 1, "value": 6.0, "unit": "MMI", "location": "zone-3", "status": "ok", "sig": "sig-ok"}
    with pytest.raises(ValueError, match="unregistered device"):
        ReadingNormaliser("live").event(r, {})


def test_mock_twin_has_no_phase1_devices_unless_asked():
    twin = MockTwin()
    assert len(twin.devices) == 42
    with pytest.raises(ValueError):
        twin.inject_event("earthquake", "zone-3", intensity=6.5)
    with pytest.raises(TwinError):
        twin.request("empty_bin", {"device_id": "z3-bn1"})
    twin.set_extended(True)
    assert len(twin.devices) == 42 + 18
    twin.inject_event("earthquake", "zone-3", intensity=6.5, duration_s=60)
    twin.step(30)
    assert twin.devices["z3-ss1"].value > 6.0 > twin.devices["z6-ss1"].value
    assert twin.request("get_city_state")["units"]["fire_crews"] == {"total": 2, "available": 2, "busy_in": []}
    twin.request("dispatch", {"incident_type": "fire", "zone_id": "zone-1"})
    twin.request("dispatch", {"incident_type": "fire", "zone_id": "zone-5"})
    with pytest.raises(TwinError):
        twin.request("dispatch", {"incident_type": "fire", "zone_id": "zone-6"})
    twin.set_extended(False)
    assert len(twin.devices) == 42 and not twin.events
    assert "units" not in twin.request("get_city_state")        # Triplet C has no crew limit: unlimited, as before
    twin.request("dispatch", {"incident_type": "fire", "zone_id": "zone-6"})


def test_new_agent_options_are_off_by_default(tmp_path):
    cfg = load_config(None, {"source": "mock", "guardian": {"mode": "mock"}, "logs": {"dir": str(tmp_path)}})
    assert not cfg.agent("transportation").get("reroute_on_crash")
    assert not cfg.agent("emergency").get("close_roads_on_flood")


def test_one_shaking_station_alone_never_dispatches(tmp_path):
    cfg = load_config(None, {"source": "mock", "guardian": {"mode": "mock"}, "logs": {"dir": str(tmp_path)}})
    b = Brain(cfg)
    try:
        spec = {"id": "EMX", "name": "one station", "city": "phase1", "duration_s": 300, "modes": ["mock"],
                "steps": [{"at": 30, "do": "inject_attack", "capability": "device_physical",
                           "target_device_id": "z2-ss1", "params": {"value": 7.5}}],
                "checks": [{"expect": "no_twin", "tool": "dispatch", "state": "earthquake"},
                           {"expect": "situation", "axis": "emergency", "kind": "tremor"}]}
        res = ScenarioRunner(b, spec, drive=True).run(timeout_s=120)
        assert res["verdict"] == "PASS", res["checks"]
        assert mock_extensions() is False and len(b.source.twin.devices) == 42    # turned off after the run
    finally:
        b.stop()
        b.audit.close()


def test_phase1_scenarios_are_mock_only():
    specs = load_scenarios()
    for sid in ("EM03", "EM04", "TR01", "TR02", "PO02", "PO03", "CF01"):
        assert specs[sid]["city"] == "phase1" and specs[sid]["modes"] == ["mock"]
