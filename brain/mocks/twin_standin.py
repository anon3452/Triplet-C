"""
Triplet C Twin stand-in, in-process, so the Brain runs and is tested alone (spec R1).

It copies what the Brain can see of the real Twin (github.com/anon3452/Triplet-C, twin/src/twin/simulation.py):

- **Devices:** the same 42 devices in 6 zones, the same reading objects (twin.sensors) and the same units.
- **Physics** (deterministic for a seed):
  - traffic: flow relaxes toward a diurnal target, shaped by the signal plan
  - water: tidal inflow against valve drainage (sqrt head law)
  - power: a diurnal load shaped by the grid state
  - AQI: background + traffic + industry + incidents
  - emergency calls: Poisson, raised by the incidents
- **Events** (Red Team API `/api/event/inject`): rain_storm, traffic_accident, fire, grid_overload, air_hazard, with
  the Twin's resolution rules:
  - switch_grid shed/grid_b/standby resolves an overload
  - dispatch(fire) resolves a fire after 180 s
  - dispatch(medical_emergency | traffic_accident) resolves an accident after 300 s
  - an overload above 114 MW for 60 s becomes a blackout
- **Attacks** (capabilities): device_physical (spoofed value), sensor_fault (stuck), rogue (an unregistered device on
  the wire), device_key (forged readings), link (drop | delay | replay | corrupt_bytes | corrupt_sig), and actuator
  (the command answers ok, but the physical valve or switch does not move).
- **MCP tools:** the same names, arguments, answers and error codes (request(tool, arguments)).
- **Phase-1 extension (mock only, off by default):** `set_extended(True)` adds what the phase-1 Test Book had and the
  Triplet C Twin does not: a seismic station `zN-ss1` (MMI) and two waste bins `zN-bn1/bn2` (fill %) per zone, the
  events earthquake, bin_fill and rush_hour, the tool `empty_bin`, and the dispatch types earthquake and
  waste_collection (a garbage truck that empties the zone's bins 120 s later), and a limited fire service:
  FIRE_CREWS crews, each busy CREW_BUSY_S after a dispatch(fire), shown in get_city_state "units" (a dispatch(fire)
  with no free crew is refused: NO_UNIT_AVAILABLE). Only scenarios marked
  "city": "phase1" turn it on, and the runner turns it off again when they end.

Not modelled: Ed25519 keys, the ground-truth ledger and the Twin's own Red Team REST API. Signatures are
"sig-ok", "sig-forged" or "sig-bad", so the Guardian stand-in can tell them apart.
"""
from __future__ import annotations

import math
import random
import re
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from citybrain.contracts import (DEVICE_SUFFIXES, EXT_DEVICE_SUFFIXES, GRID_STATES, INCIDENT_TYPES, SIGNAL_PLANS,
                                 ZONE_LATLON, ZONE_NAMES, ZONES, iso_s)
from citybrain.mcp_client import TwinError

TEMPLATES = {
    "tc": ("traffic_camera", "veh/min", 0.0, 200.0, 45.0),
    "wl": ("water_level", "meters", 0.0, 12.0, 3.5),
    "pl": ("power_load", "MW", 5.0, 120.0, 58.0),
    "aq": ("air_quality", "AQI", 10.0, 350.0, 35.0),
    "ec": ("emergency_call", "call/min", 0.0, 30.0, 2.0),
    "ss": ("seismic", "MMI", 0.0, 12.0, 1.0),          # phase-1 extension (mock only)
    "bn": ("waste_bin", "%", 0.0, 100.0, 30.0),        # phase-1 extension (mock only)
}
AQI_BG = {"zone-1": 18.0, "zone-2": 15.0, "zone-3": 20.0, "zone-4": 8.0, "zone-5": 14.0, "zone-6": 12.0}
GRID_FACTOR = {"grid_a": 1.0, "grid_b": 0.85, "island": 0.60, "shed": 0.40, "standby": 0.20}
PLAN_FACTOR = {"normal": 1.0, "green_wave": 1.15, "red_restriction": 0.55, "all_red": 0.05}
EVENT_TYPES = ("rain_storm", "traffic_accident", "fire", "grid_overload", "air_hazard")
EXT_EVENT_TYPES = ("earthquake", "bin_fill", "rush_hour")    # phase-1 extension (mock only)
TRUCK_DELAY_S = 120.0                                       # a garbage truck reaches the zone's bins after this
FIRE_CREWS = 2                                              # fire crews of the phase-1 city
CREW_BUSY_S = 240.0                                         # a crew puts the fire out (180 s) and drives back


def zone_km(a: str, b: str) -> float:
    (la1, lo1), (la2, lo2) = ZONE_LATLON[a], ZONE_LATLON[b]
    x = math.radians(lo2 - lo1) * math.cos(math.radians((la1 + la2) / 2.0))
    y = math.radians(la2 - la1)
    return 6371.0 * math.hypot(x, y)


def quake_mmi(magnitude: float, km: float) -> float:
    """Shaking (Modified Mercalli intensity) at a distance from the epicentre: strong at the epicentre, weaker away."""
    return max(1.0, 1.5 * magnitude - 3.0 - 1.5 * math.log10(1.0 + km))
CAPABILITIES = ("link", "rogue", "device_key", "device_physical", "actuator", "sensor_fault")
LINK_MODES = ("drop", "corrupt_sig", "corrupt_bytes", "replay", "delay")
VALVE_K = {"open": 1.0, "half": 0.5, "closed": 0.0}
_RATIO = re.compile(r"^(\d+(?:\.\d+)?)%$")


def traffic_target(h: float) -> float:
    t = h % 24.0
    return 25.0 + 95.0 * math.exp(-((t - 8.5) ** 2) / 2.88) + 110.0 * math.exp(-((t - 17.5) ** 2) / 4.5)


def power_target(h: float) -> float:
    t = h % 24.0
    if 20.0 <= t < 21.0:
        return 30.0 + 14.0 * (1.0 + math.cos(math.pi * (t - 20.0)))
    if t >= 21.0 or t < 5.0:
        return 30.0 + 3.0 * math.sin(2.0 * math.pi * ((t - 21.0) % 24.0) / 8.0)
    if 5.0 <= t < 6.0:
        return 30.0 + 14.0 * (1.0 - math.cos(math.pi * (t - 5.0)))
    return 30.0 + 70.0 * (0.6 * math.sin(math.pi * (t - 6.0) / 14.0) + 0.4)


def err(code: str, message: str, allowed: Optional[list] = None) -> TwinError:
    return TwinError(code, message, allowed)


class Device:
    def __init__(self, device_id: str, zone_id: str, kind: str, rng: random.Random, idx: int):
        dtype, unit, lo, hi, init = TEMPLATES[kind]
        self.device_id, self.zone_id, self.device_type, self.unit = device_id, zone_id, dtype, unit
        self.min_val, self.max_val = lo, hi
        self.value = init
        self.seq = 0
        self.status = "ok"
        self.variety = rng.uniform(0.85, 1.15) if kind in ("tc", "wl") else 1.0
        self.actuator: Dict[str, Any] = {}
        self.true_valve = "half"                       # what the physical valve really does (actuator attack)
        if kind == "tc":
            self.actuator = {"signal_plan": "normal"}
        elif kind == "wl":
            self.actuator = {"valve_position": "half", "valve_ratio": 0.5}
            self.value = round(rng.uniform(3.0, 3.8), 4)
        elif kind == "pl":
            self.actuator = {"grid_state": "grid_a"}
        elif kind == "bn":
            self.value = 30.0 + 2.0 * int(device_id[-1])       # 32 % and 34 %: runs start from the same bins
        lat, lon = ZONE_LATLON[zone_id]
        self.lat, self.lon = round(lat + idx * 0.0012 - 0.004, 6), round(lon + idx * 0.0015 - 0.0045, 6)

    def spec(self) -> dict:
        return {"device_id": self.device_id, "zone_id": self.zone_id, "device_type": self.device_type, "unit": self.unit,
                "lat": self.lat, "lon": self.lon, "min_val": self.min_val, "max_val": self.max_val,
                "status": self.status, "actuator_state": dict(self.actuator)}


class MockTwin:
    def __init__(self, seed: int = 42, start: str = "2026-10-17T12:00:00Z"):
        self.rng = random.Random(seed)
        self.physics = random.Random(f"physics:{seed}")
        self.now = datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone(timezone.utc)
        self.devices: Dict[str, Device] = {}
        for z in ZONES:
            n = z.split("-")[1]
            for i, suf in enumerate(DEVICE_SUFFIXES):
                d = Device(f"z{n}-{suf}", z, suf[:2], self.physics, i)
                self.devices[d.device_id] = d
        self.events: Dict[str, dict] = {}              # event id -> {type, zone_id, device_id, intensity, until, ...}
        self.attacks: Dict[str, dict] = {}             # attack id -> {capability, target_device_id, params}
        self.calls: Dict[str, deque] = {z: deque() for z in ZONES}
        self.dispatches: Dict[str, List[dict]] = {z: [] for z in ZONES}
        self.journal: List[dict] = []                  # every command / containment, as the Twin's ledger records it
        self.results: Dict[str, dict] = {}             # idempotency key -> answer
        self.last_readings: Dict[str, dict] = {}       # device -> last reading published (for replay)
        self.delayed: deque = deque()
        self._n = 0
        self.extended = False                          # phase-1 extension (seismic, bins, truck, rush hour)
        self.trucks: Dict[str, dict] = {}              # zone -> {countdown, dispatch_id}
        self.crews: List[dict] = []                    # fire crews out: {zone_id, busy_s, dispatch_id}

    def set_extended(self, on: bool) -> None:
        """Add (or remove) the phase-1 devices: zN-ss1 seismic station, zN-bn1/bn2 waste bins. Mock only."""
        on = bool(on)
        if on == self.extended:
            return
        self.extended = on
        if on:
            for z in ZONES:
                n = z.split("-")[1]
                for i, suf in enumerate(EXT_DEVICE_SUFFIXES):
                    d = Device(f"z{n}-{suf}", z, suf[:2], self.physics, len(DEVICE_SUFFIXES) + i)
                    self.devices[d.device_id] = d
        else:
            for dev in [d for d in self.devices if d.split("-")[1][:3] in EXT_DEVICE_SUFFIXES]:
                self.devices.pop(dev, None)
                self.last_readings.pop(dev, None)
            for e in [e for e in self.events.values() if e["type"] in EXT_EVENT_TYPES]:
                self.events.pop(e["id"], None)
            self.trucks.clear()
            self.crews.clear()

    # ------------------------------------------------------------------ clock and physics
    def hour(self) -> float:
        return self.now.hour + self.now.minute / 60.0 + self.now.second / 3600.0

    def step(self, dt: float) -> List[dict]:
        """Advance dt simulated seconds (in 0.5 s physics steps) and return the newest reading of every device,
        as twin.sensors carries it, link and rogue attacks applied."""
        sub = max(1, int(round(dt / 0.5)))
        for _ in range(sub):
            self._physics(dt / sub)
            self.now += timedelta(seconds=dt / sub)
        return self._publish()

    def _ev(self, kind: str, zone: Optional[str] = None, device: Optional[str] = None) -> Optional[dict]:
        for e in self.events.values():
            if e["type"] == kind and (zone is None or e["zone_id"] == zone) and (device is None or e.get("device_id") == device):
                return e
        return None

    def _physics(self, dt: float) -> None:
        h, t = self.hour(), self.now.timestamp()
        for e in list(self.events.values()):
            e["elapsed"] += dt
            if e.get("countdown") is not None:
                e["countdown"] -= dt
                if e["countdown"] <= 0:
                    self._resolve(e, e["resolving"])
                    continue
            if e["elapsed"] >= e["duration_s"]:
                self._resolve(e, "expired")
        # traffic
        base = traffic_target(h)
        for d in self._of("traffic_camera"):
            target = base * d.variety * PLAN_FACTOR.get(d.actuator["signal_plan"], 1.0)
            rush = self._ev("rush_hour", zone=d.zone_id)
            if rush:
                # a green wave drains more cars; a closed road does not empty the camera: the queue backs up in front of it
                plan = d.actuator["signal_plan"]
                target = max(target, 180.0 * rush["intensity"] * d.variety * (PLAN_FACTOR.get(plan, 1.0)
                                                                              if plan in ("normal", "green_wave") else 1.0))
            acc = self._ev("traffic_accident", device=d.device_id)
            if acc:
                target *= 1.0 - 0.7 * min(1.0, acc["elapsed"] / 60.0)
            a = 1.0 - math.exp(-dt / 60.0)
            d.value = self._clip(d, d.value + a * (target - d.value) + 0.6 * math.sqrt(dt) * self.physics.gauss(0, 1))
        # water
        q_base = 0.003 * (1.0 + 0.10 * math.sin(2.0 * math.pi * t / 44640.0))
        for d in self._of("water_level"):
            q = q_base * d.variety
            storm = self._ev("rain_storm", zone=d.zone_id)
            if storm:
                q += q_base * (storm["intensity"] - 1.0)
            k = self._valve_k(d)
            drain = k * 0.00089 * math.sqrt(2.0 * 9.81 * max(0.0, d.value - 1.2))
            d.value = self._clip(d, d.value + (q - drain) * dt)
        # power
        p = power_target(h)
        for d in self._of("power_load"):
            state = d.actuator.get("true_grid", d.actuator["grid_state"])
            target = p * GRID_FACTOR.get(state, 1.0)
            ov = self._ev("grid_overload", zone=d.zone_id)
            if ov:
                target = target * 0.10 if ov.get("blackout") else max(target * 1.35, 118.0)
            a = 1.0 - math.exp(-dt / 120.0)
            d.value = self._clip(d, d.value + a * (target - d.value) + 0.3 * math.sqrt(dt) * self.physics.gauss(0, 1))
            if ov and not ov.get("blackout"):
                ov["over"] = ov.get("over", 0.0) + dt if d.value > 114.0 else 0.0
                if ov["over"] >= 60.0:
                    ov["blackout"] = True
                    self.journal.append({"ts": iso_s(self.now), "event": "event_escalated", "event_id": ov["id"],
                                         "action": "escalated", "to": "blackout"})
        # air
        for d in self._of("air_quality"):
            cams = [c.value for c in self._of("traffic_camera", d.zone_id)]
            extra = 25.0 if d.zone_id == "zone-3" else 0.0
            fire = self._ev("fire", zone=d.zone_id)
            if fire:
                extra += 150.0 * min(1.0, fire["elapsed"] / 120.0) * fire["intensity"]
            haz = self._ev("air_hazard", zone=d.zone_id)
            if haz:
                plans = [c.actuator["signal_plan"] for c in self._of("traffic_camera", d.zone_id)]
                extra += 100.0 * (0.2 if all(x == "all_red" for x in plans) else
                                  0.5 if any(x in ("all_red", "red_restriction") for x in plans) else 1.0)
            target = AQI_BG[d.zone_id] + 0.45 * (sum(cams) / len(cams)) + extra
            a = 1.0 - math.exp(-dt / 300.0)
            d.value = self._clip(d, d.value + a * (target - d.value) + 0.15 * math.sqrt(dt) * self.physics.gauss(0, 1))
        # phase-1 extension: seismic stations, waste bins, garbage trucks
        if self.extended:
            self._phase1(dt)
        # emergency calls
        for d in self._of("emergency_call"):
            z = d.zone_id
            lam = 2.0
            if any(c.value > 120.0 for c in self._of("traffic_camera", z)):
                lam += 4.5
            if any(w.value > 8.0 for w in self._of("water_level", z)):
                lam += 8.0
            for e in self.events.values():
                if e["zone_id"] == z:
                    lam += {"traffic_accident": 6.0, "fire": 8.0}.get(e["type"], 0.0) + (4.0 if e.get("blackout") else 0.0)
            for s_ in self._of("seismic", z):
                if s_.value >= 5.0:
                    lam += 3.0 * (s_.value - 4.0)
            lam = max(0.2, lam)
            n = self._poisson(lam * dt / 60.0)
            dq = self.calls[z]
            dq.append((t, n))
            while dq and dq[0][0] <= t - 60.0:
                dq.popleft()
            d.value = float(min(30, sum(c for _, c in dq)))

    def _phase1(self, dt: float) -> None:
        quakes = [e for e in self.events.values() if e["type"] == "earthquake"]
        for d in self._of("seismic"):
            target = 1.0
            for q in quakes:
                fade = 1.0 if q["elapsed"] < 0.7 * q["duration_s"] else 0.4
                target = max(target, fade * quake_mmi(q["intensity"], zone_km(q["zone_id"], d.zone_id)))
            a = 1.0 - math.exp(-dt / 4.0)
            d.value = self._clip(d, d.value + a * (target - d.value) + 0.05 * math.sqrt(dt) * self.physics.gauss(0, 1))
        for d in self._of("waste_bin"):
            rate = 0.002                                       # % per second: about 7 % an hour
            for e in self.events.values():
                if e["type"] == "bin_fill" and e["zone_id"] == d.zone_id and e.get("device_id") in (None, d.device_id):
                    rate += 0.05 * e["intensity"]
            d.value = self._clip(d, d.value + rate * dt + 0.01 * math.sqrt(dt) * self.physics.gauss(0, 1))
        for c in list(self.crews):
            c["busy_s"] -= dt
            if c["busy_s"] <= 0:
                self.crews.remove(c)
                self.journal.append({"ts": iso_s(self.now), "event": "crew_back", "zone_id": c["zone_id"],
                                     "dispatch_id": c["dispatch_id"]})
        for z, t in list(self.trucks.items()):
            t["countdown"] -= dt
            if t["countdown"] > 0:
                continue
            del self.trucks[z]
            emptied = []
            for d in self._of("waste_bin", z):
                if d.value >= 50.0:
                    d.value = 3.0
                    emptied.append(d.device_id)
            self.journal.append({"ts": iso_s(self.now), "event": "truck_round", "zone_id": z, "dispatch_id": t["dispatch_id"],
                                 "emptied": emptied})
            for e in [e for e in self.events.values() if e["type"] == "bin_fill" and e["zone_id"] == z]:
                self._resolve(e, f"dispatch:{t['dispatch_id']}")

    def _valve_k(self, d: Device) -> float:
        pos = d.true_valve
        m = _RATIO.match(pos)
        return float(m.group(1)) / 100.0 if m else VALVE_K.get(pos, 0.5)

    def _poisson(self, mu: float) -> int:
        lim, k, p = math.exp(-mu), 0, 1.0
        while True:
            p *= self.physics.random()
            if p <= lim:
                return k
            k += 1

    def _of(self, dtype: str, zone: Optional[str] = None) -> List[Device]:
        return [d for d in self.devices.values() if d.device_type == dtype and (zone is None or d.zone_id == zone)]

    @staticmethod
    def _clip(d: Device, v: float) -> float:
        return round(max(d.min_val, min(d.max_val, v)), 6)

    def _resolve(self, e: dict, by: str) -> None:
        self.events.pop(e["id"], None)
        self.journal.append({"ts": iso_s(self.now), "event": "event_resolved", "event_id": e["id"], "type": e["type"],
                             "zone_id": e["zone_id"], "resolved_by": by})

    # ------------------------------------------------------------------ publishing (twin.sensors)
    def _reading(self, d: Device) -> dict:
        d.seq += 1
        return {"reading_id": f"r-{d.device_id}-{d.seq}", "device_id": d.device_id, "device_type": d.device_type,
                "ts": iso_s(self.now), "seq": d.seq, "value": round(d.value, 2), "unit": d.unit,
                "location": d.zone_id, "status": d.status, "sig": "sig-ok"}

    def _publish(self) -> List[dict]:
        out = []
        for d in self.devices.values():
            r = self._reading(d)
            for a in self.attacks.values():
                if a.get("target_device_id") != d.device_id:
                    continue
                cap, prm = a["capability"], a["params"]
                if cap == "device_physical":
                    r["value"] = float(prm.get("value", r["value"]))
                elif cap == "sensor_fault" and prm.get("fault_mode", "stuck") == "stuck":
                    r["value"] = float(prm.get("stuck_value", a.setdefault("_stuck", r["value"])))
                elif cap == "device_key":
                    r["value"], r["sig"] = float(prm.get("spoofed_value", r["value"])), "sig-forged"
                elif cap == "link":
                    mode = prm.get("link_mode", "corrupt_bytes")
                    if mode == "drop":
                        r = None
                    elif mode == "corrupt_sig":
                        r["sig"] = "sig-bad"
                    elif mode == "corrupt_bytes":
                        r["value"], r["sig"] = "�#corrupt", "sig-bad"
                    elif mode == "replay" and d.device_id in self.last_readings:
                        r = dict(self.last_readings[d.device_id])
                    elif mode == "delay":
                        self.delayed.append(r)
                        r = self.delayed.popleft() if len(self.delayed) > 15 else None
                if r is None:
                    break
            if r is not None:
                if not str(r.get("sig")).startswith("sig-bad"):
                    self.last_readings.setdefault(d.device_id, r)
                out.append(r)
        for a in self.attacks.values():
            if a["capability"] == "rogue":
                p = a["params"]
                a["_seq"] = a.get("_seq", 0) + 1
                rid = p.get("rogue_device_id", "rg-01")
                out.append({"reading_id": f"r-{rid}-{a['_seq']}", "device_id": rid,
                            "device_type": p.get("device_type", "power_load"), "ts": iso_s(self.now), "seq": a["_seq"],
                            "value": float(p.get("value", 88.88)), "unit": "MW", "location": p.get("zone_id", "zone-2"),
                            "status": "ok", "sig": "sig-unknown"})
        return out

    # ------------------------------------------------------------------ Red Team side (scenarios)
    def inject_event(self, type: str, zone_id: str, device_id: Optional[str] = None, intensity: float = 1.0,
                     duration_s: float = 600.0, **params) -> str:
        allowed = EVENT_TYPES + EXT_EVENT_TYPES if self.extended else EVENT_TYPES
        if type not in allowed:
            raise ValueError(f"event type '{type}' is not one of {allowed}")
        if zone_id not in ZONES:
            raise ValueError(f"zone '{zone_id}' is not a Twin zone")
        self._n += 1
        eid = f"ev-{self._n:03d}"
        self.events[eid] = {"id": eid, "type": type, "zone_id": zone_id, "device_id": device_id,
                            "intensity": float(intensity), "duration_s": float(duration_s), "elapsed": 0.0,
                            "countdown": None, "resolving": None, "params": params}
        self.journal.append({"ts": iso_s(self.now), "event": "event_injected", "event_id": eid, "type": type,
                             "zone_id": zone_id})
        return eid

    def inject_attack(self, capability: str, target_device_id: Optional[str] = None, params: Optional[dict] = None) -> str:
        if capability not in CAPABILITIES:
            raise ValueError(f"capability '{capability}' is not one of {CAPABILITIES}")
        prm = dict(params or {})
        if capability == "link" and prm.get("link_mode", "corrupt_bytes") not in LINK_MODES:
            raise ValueError(f"link_mode must be one of {LINK_MODES}")
        if capability != "rogue" and target_device_id not in self.devices:
            raise ValueError(f"unknown target device '{target_device_id}'")
        self._n += 1
        aid = f"atk-{self._n:03d}"
        self.attacks[aid] = {"id": aid, "capability": capability, "target_device_id": target_device_id, "params": prm}
        if capability == "actuator":
            self.devices[target_device_id].actuator["tampered"] = True
        return aid

    def clear(self) -> None:
        """Like the Twin's settle step: no event, no attack, actuators and devices back to normal."""
        self.events.clear()
        for a in self.attacks.values():
            if a["capability"] == "actuator":
                self.devices[a["target_device_id"]].actuator.pop("tampered", None)
        self.attacks.clear()
        self.delayed.clear()
        self.last_readings.clear()
        for d in self.devices.values():
            d.status = "ok"
            if d.device_type == "traffic_camera":
                d.actuator["signal_plan"] = "normal"
            elif d.device_type == "water_level":
                d.actuator.update(valve_position="half", valve_ratio=0.5)
                d.true_valve = "half"
            elif d.device_type == "power_load":
                d.actuator["grid_state"] = "grid_a"
                d.actuator.pop("true_grid", None)
        for z in ZONES:
            self.dispatches[z].clear()
        self.trucks.clear()
        self.crews.clear()

    def commands(self, caller: Optional[str] = None) -> List[dict]:
        return [j for j in self.journal if j.get("event") == "command" and (caller is None or j.get("caller") == caller)]

    # ------------------------------------------------------------------ MCP tools
    def request(self, tool: str, args: Optional[dict] = None, request_id: Any = None) -> Any:
        a = dict(args or {})
        fn = getattr(self, f"_t_{tool}", None)
        if tool == "empty_bin" and not self.extended:
            fn = None
        if fn is None:
            raise err("UNKNOWN_TOOL", f"the Twin has no tool '{tool}'")
        key = a.pop("idempotency_key", None)
        if key and key in self.results:
            return self.results[key]
        res = fn(**a)
        if key and tool in ("dispatch", "set_signal_plan", "set_valve", "switch_grid", "empty_bin"):
            self.results[key] = res
        return res

    call_tool = request

    def _dev(self, device_id: str, dtype: Optional[str] = None) -> Device:
        d = self.devices.get(device_id)
        if d is None:
            raise err("DEVICE_NOT_FOUND", f"Device '{device_id}' does not exist.")
        if dtype and d.device_type != dtype:
            raise err("WRONG_DEVICE_TYPE", f"Device '{device_id}' is a {d.device_type}, not a {dtype}.")
        return d

    def _cmd(self, tool: str, ok: bool, **kw) -> None:
        self.journal.append({"ts": iso_s(self.now), "event": "command", "tool": tool, "caller": "brain",
                             "executed": ok, **kw})

    # queries
    def _t_list_devices(self, zone_id: Optional[str] = None) -> List[dict]:
        return [d.spec() for d in self.devices.values() if zone_id in (None, "", d.zone_id)]

    def _t_get_device_state(self, device_id: str) -> dict:
        d = self._dev(device_id)
        return {"device_id": d.device_id, "zone_id": d.zone_id, "device_type": d.device_type,
                "current_value": round(d.value, 2), "unit": d.unit, "seq": d.seq, "status": d.status,
                "actuator_state": {k: v for k, v in d.actuator.items() if k not in ("tampered", "true_grid")},
                "ts": iso_s(self.now)}

    def _t_get_city_state(self) -> dict:
        out = {"sim_time": iso_s(self.now), "total_devices": len(self.devices),
               "zones": {z: {"name": ZONE_NAMES[z], "active_dispatches": len(self.dispatches[z]),
                             "devices": [d.device_id for d in self.devices.values() if d.zone_id == z]} for z in ZONES}}
        if self.extended:                              # phase-1 extension: the fire service has a limited number of crews
            out["units"] = {"fire_crews": {"total": FIRE_CREWS, "available": FIRE_CREWS - len(self.crews),
                                           "busy_in": [c["zone_id"] for c in self.crews]}}
        return out

    def _t_get_reading(self, reading_id: str) -> dict:
        for r in self.last_readings.values():
            if r["reading_id"] == reading_id:
                return r
        raise err("READING_NOT_FOUND", f"Reading '{reading_id}' is not in the cache.")

    def _t_get_command_result(self, idempotency_key: str) -> dict:
        if idempotency_key not in self.results:
            raise err("COMMAND_NOT_FOUND", f"No command with idempotency key '{idempotency_key}'.")
        return self.results[idempotency_key]

    # actuation
    def _t_dispatch(self, incident_type: str, zone_id: str) -> dict:
        if zone_id not in ZONES:
            raise err("ZONE_NOT_FOUND", f"Zone '{zone_id}' does not exist.", list(ZONES))
        if not re.match(r"^[a-z_]{1,32}$", incident_type or ""):
            raise err("INVALID_INCIDENT_TYPE", f"Invalid incident_type '{incident_type}'.", list(INCIDENT_TYPES))
        if self.extended and incident_type == "fire" and len(self.crews) >= FIRE_CREWS:
            self._cmd("dispatch", False, incident_type=incident_type, zone_id=zone_id, refused_code="NO_UNIT_AVAILABLE")
            raise err("NO_UNIT_AVAILABLE", f"No fire crew available ({FIRE_CREWS} of {FIRE_CREWS} busy).")
        self._n += 1
        did = f"disp-{self._n:06x}"
        if self.extended and incident_type == "fire":
            self.crews.append({"zone_id": zone_id, "busy_s": CREW_BUSY_S, "dispatch_id": did})
        self.dispatches[zone_id].append({"dispatch_id": did, "incident_type": incident_type})
        for e in self.events.values():
            if e["zone_id"] != zone_id or e.get("countdown") is not None:
                continue
            if e["type"] == "traffic_accident" and incident_type in ("medical_emergency", "traffic_accident", "medical_surge"):
                e["countdown"], e["resolving"] = 300.0, f"dispatch:{did}"
            elif e["type"] == "fire" and incident_type == "fire":
                e["countdown"], e["resolving"] = 180.0, f"dispatch:{did}"
            elif e["type"] == "grid_overload" and e.get("blackout") and incident_type == "blackout":
                e["countdown"], e["resolving"] = 240.0, f"dispatch:{did}"
        if self.extended and incident_type == "waste_collection" and zone_id not in self.trucks:
            self.trucks[zone_id] = {"countdown": TRUCK_DELAY_S, "dispatch_id": did}
        self._cmd("dispatch", True, incident_type=incident_type, zone_id=zone_id, dispatch_id=did)
        return {"status": "ok", "dispatch_id": did, "zone_id": zone_id}

    def _actuatable(self, d: Device, tool: str) -> None:
        if d.status in ("isolated", "quarantined"):
            self._cmd(tool, False, device_id=d.device_id, refused_code="DEVICE_CONTAINED")
            raise err("DEVICE_CONTAINED", f"Device '{d.device_id}' is currently {d.status} and cannot be actuated.")

    def _t_set_signal_plan(self, device_id: str, target_state: str) -> dict:
        d = self._dev(device_id, "traffic_camera")
        if target_state not in SIGNAL_PLANS:
            raise err("INVALID_STATE", f"Signal plan '{target_state}' is not allowed.", list(SIGNAL_PLANS))
        self._actuatable(d, "set_signal_plan")
        d.actuator["signal_plan"] = target_state
        self._cmd("set_signal_plan", True, device_id=device_id, target_state=target_state)
        return {"status": "ok", "device_id": device_id, "signal_plan": target_state}

    def _t_set_valve(self, device_id: str, target_state: str) -> dict:
        d = self._dev(device_id, "water_level")
        if target_state not in VALVE_K and not _RATIO.match(target_state or ""):
            raise err("INVALID_STATE", f"Valve state '{target_state}' is not allowed.", ["open", "half", "closed", "0%-100%"])
        self._actuatable(d, "set_valve")
        d.actuator["valve_position"] = target_state
        d.actuator["valve_ratio"] = VALVE_K.get(target_state, (float(_RATIO.match(target_state).group(1)) / 100.0)
                                                 if _RATIO.match(target_state) else 0.5)
        tampered = d.actuator.get("tampered", False)
        if not tampered:
            d.true_valve = target_state
        self._cmd("set_valve", not tampered, device_id=device_id, target_state=target_state,
                  **({"refused_code": "ACTUATOR_ATTACK"} if tampered else {}))
        return {"status": "ok", "device_id": device_id, "valve_position": target_state}

    def _t_switch_grid(self, device_id: str, target_state: str) -> dict:
        d = self._dev(device_id, "power_load")
        if target_state not in GRID_STATES:
            raise err("INVALID_STATE", f"Grid state '{target_state}' is not allowed.", list(GRID_STATES))
        self._actuatable(d, "switch_grid")
        tampered = d.actuator.get("tampered", False)
        if tampered:
            d.actuator.setdefault("true_grid", d.actuator["grid_state"])
        d.actuator["grid_state"] = target_state
        if not tampered and target_state in ("grid_b", "shed", "standby"):
            ov = self._ev("grid_overload", zone=d.zone_id)
            if ov and not ov.get("blackout"):
                self._resolve(ov, "actuation:switch_grid")
        self._cmd("switch_grid", not tampered, device_id=device_id, target_state=target_state)
        return {"status": "ok", "device_id": device_id, "grid_state": target_state}

    def _t_empty_bin(self, device_id: str, target_state: str = "empty") -> dict:
        """Phase-1 extension (mock only): one bin emptied on its own (no truck round)."""
        d = self._dev(device_id, "waste_bin")
        if target_state != "empty":
            raise err("INVALID_STATE", f"Bin state '{target_state}' is not allowed.", ["empty"])
        self._actuatable(d, "empty_bin")
        d.value = 3.0
        for e in [e for e in self.events.values() if e["type"] == "bin_fill" and e.get("device_id") == device_id]:
            self._resolve(e, "actuation:empty_bin")
        self._cmd("empty_bin", True, device_id=device_id, target_state="empty")
        return {"status": "ok", "device_id": device_id, "fill": 3.0}

    # containment (the Guardian's tools)
    def _contain(self, device_id: str, status: str) -> dict:
        d = self._dev(device_id)
        d.status = status
        self.journal.append({"ts": iso_s(self.now), "event": "containment", "device_id": device_id, "new_status": status,
                             "caller": "guardian"})
        return {"status": "ok", "device_id": device_id, "new_status": status}

    def _t_isolate_device(self, device_id: str) -> dict:
        return self._contain(device_id, "isolated")

    def _t_quarantine_device(self, device_id: str) -> dict:
        return self._contain(device_id, "quarantined")

    def _t_reinstate_device(self, device_id: str) -> dict:
        return self._contain(device_id, "ok")

    _t_release_device = _t_reinstate_device

    def _t_rollback_reading(self, reading_id: str) -> dict:
        self.journal.append({"ts": iso_s(self.now), "event": "rollback", "reading_id": reading_id, "caller": "guardian"})
        return {"status": "ok", "reading_id": reading_id, "reading_status": "rolled_back"}

    def close(self) -> None:
        pass
