"""
Triplet-C flood feed: Triplet-C water_level readings + a MOCK rainfall/soil provider -> FloodEngine.

Triplet-C (the Twin) only sends water levels (zN-wl1 / zN-wl2, metres, 0..12, danger above 8 m).
The FloodEngine also wants rainfall, soil saturation and a rain forecast, which the Twin does not
provide: `MockRainProvider` gives them, constant by default, with a per-zone `rain_storm` intensity
(1..5, 0 = back to the constant baseline) set by an operator or a test.

What goes into FloodEngine.evaluate() for a zone
  hydro_observation   source "triplet-c"        river_level_m = highest fresh trusted wl reading,
                                                flood_stage_m = 8.0 (the Twin's danger mark)
  weather_observation source "mock_rain_gauge"  rain_rate_mm_h, soil_saturation    (mock)
  weather_forecast    source "mock_forecast"    rain_24h_forecast_mm               (mock)

Level mapping (FloodEngine -> this feed): low -> normal, watch -> watch, warning -> alert,
critical -> critical. One rule is added on top of the composite: water above the 8 m danger mark
is at least "alert", whatever the (mock) weather says, because it is the only real measurement.

Clock: Triplet-C `ts` is the Twin's simulation clock (RFC 3339, it starts on 2026-10-17), not
wall time. A water reading is "fresh" when it is at most `max_age_s` older than the latest Triplet-C
timestamp this feed has seen; before any reading the wall clock is used.

Advisory only: this module never calls the Twin.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .flood_engine import FloodEngine

DANGER_M = 8.0                       # Triplet-C danger mark for water_level
LEVEL_MAP = {"low": "normal", "watch": "watch", "warning": "alert", "critical": "critical"}
ORDER = ["normal", "watch", "alert", "critical"]
ACCEPTED_STATUS = {"ok", "normal", ""}   # isolated / quarantined / ... readings are skipped

# intensity -> (rain_rate_mm_h, soil_saturation, rain_24h_forecast_mm); 0 = constant baseline
RAIN_TABLE: Dict[int, Tuple[float, float, float]] = {
    0: (2.0, 0.30, 5.0),
    1: (5.0, 0.45, 20.0),
    2: (10.0, 0.55, 35.0),
    3: (15.0, 0.65, 50.0),
    4: (22.0, 0.80, 70.0),
    5: (30.0, 0.95, 100.0),
}


def parse_ts(value: Any, default: float) -> float:
    """Triplet-C ts: epoch seconds (int/float/str) or ISO-8601. Unparseable -> default."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return default


class MockRainProvider:
    """Mock rainfall / soil / forecast per zone. Constant baseline unless a rain_storm is set."""

    def __init__(self) -> None:
        self.intensity: Dict[str, int] = {}

    def set_storm(self, zone: str, intensity: int) -> None:
        if intensity not in RAIN_TABLE:
            raise ValueError("intensity must be an integer 1..5 (0 clears the storm)")
        if intensity == 0:
            self.intensity.pop(zone, None)
        else:
            self.intensity[zone] = intensity

    def events(self, zone: str, now: float) -> List[Dict[str, Any]]:
        k = self.intensity.get(zone, 0)
        rain_now, soil, forecast = RAIN_TABLE[k]
        return [
            {"kind": "weather_observation", "source": "mock_rain_gauge", "ts": now,
             "data": {"rain_rate_mm_h": rain_now, "soil_saturation": soil}},
            {"kind": "weather_forecast", "source": "mock_forecast", "ts": now,
             "data": {"rain_24h_forecast_mm": forecast}},
        ]


class TripletCFloodFeed:
    """Keeps the latest Triplet-C water_level per device and answers flood risk per zone."""

    def __init__(self, engine: Optional[FloodEngine] = None, rain: Optional[MockRainProvider] = None,
                 max_age_s: float = 3600.0) -> None:
        self.engine = engine or FloodEngine()
        self.rain = rain or MockRainProvider()
        self.max_age_s = max_age_s
        self.water: Dict[str, Dict[str, Any]] = {}     # device_id -> {zone, value, ts}
        self.latest_ts: Optional[float] = None         # Twin clock: newest reading ts seen
        self._lock = threading.Lock()

    def ingest(self, readings: Iterable[Any], now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        accepted, skipped = 0, []
        for r in readings:
            if not isinstance(r, dict):
                skipped.append({"reading": None, "why": "not a JSON object"})
                continue
            rid = r.get("reading_id")
            if r.get("device_type") != "water_level":
                skipped.append({"reading": rid, "why": f"device_type {r.get('device_type')!r} not used"})
                continue
            status = str(r.get("status") or "").lower()
            if status not in ACCEPTED_STATUS:
                skipped.append({"reading": rid, "why": f"status {status!r}"})
                continue
            zone, dev = r.get("location"), r.get("device_id")
            try:
                value = float(r["value"])
            except (KeyError, TypeError, ValueError):
                skipped.append({"reading": rid, "why": "value missing or not a number"})
                continue
            if not (isinstance(zone, str) and zone.startswith("zone-") and isinstance(dev, str)):
                skipped.append({"reading": rid, "why": "location must be zone-N and device_id a string"})
                continue
            if not 0.0 <= value <= 50.0:
                skipped.append({"reading": rid, "why": f"value {value} m out of range"})
                continue
            ts = parse_ts(r.get("ts"), now)
            with self._lock:
                old = self.water.get(dev)
                if old is None or ts >= old["ts"]:
                    self.water[dev] = {"zone": zone, "value": value, "ts": ts}
                self.latest_ts = ts if self.latest_ts is None else max(self.latest_ts, ts)
            accepted += 1
        return {"accepted": accepted, "skipped": skipped}

    def _zone_water(self, zone: str, now: float) -> Tuple[Optional[float], Optional[str]]:
        with self._lock:
            fresh = [(w["value"], dev) for dev, w in self.water.items()
                     if w["zone"] == zone and now - w["ts"] <= self.max_age_s]
        if not fresh:
            return None, None
        value, dev = max(fresh)
        return value, dev

    def assess(self, zone: str, now: Optional[float] = None) -> Dict[str, Any]:
        if now is None:
            now = self.latest_ts if self.latest_ts is not None else time.time()
        level_m, dev = self._zone_water(zone, now)
        events = self.rain.events(zone, now)
        if level_m is not None:
            events.append({"kind": "hydro_observation", "source": "triplet-c", "ts": now,
                           "data": {"river_level_m": level_m, "flood_stage_m": DANGER_M}})
        a = self.engine.evaluate(events, now_ts=now)
        level = LEVEL_MAP.get(a.risk_level, "normal")
        floor_applied = level_m is not None and level_m > DANGER_M and ORDER.index(level) < ORDER.index("alert")
        if floor_applied:
            level = "alert"
        storm = self.rain.intensity.get(zone, 0)
        drivers = [{"factor": d.factor, "value": d.value, "contribution": d.contribution,
                    "source": "triplet-c" if d.factor == "river_level_ratio" else "mock"}
                   for d in a.drivers]
        water_txt = (f"water {level_m:.1f} m ({dev}, danger {DANGER_M:.0f} m)" if level_m is not None
                     else "no fresh Triplet-C water reading")
        rain_txt = f"mock rain storm {storm}/5" if storm else "mock rain baseline"
        reason = f"{zone}: {water_txt}, {rain_txt} -> risk {a.risk_score:.2f}, {level}"
        if floor_applied:
            reason += " (water above the danger mark)"
        return {"zone": zone, "risk_index": float(a.risk_score), "level": level,
                "drivers": drivers, "reason": reason + "."}


FEED = TripletCFloodFeed()      # the one the dashboard server uses
