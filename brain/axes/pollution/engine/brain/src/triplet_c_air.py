"""
Triplet-C air feed: Triplet-C AQI readings -> mock PM2.5 / O3 / NO2 -> the team's air risk score.

Triplet-C (the Twin) sends one number per zone sensor (zN-aq1): an AQI, 10..350. The air risk
score in src/air.py needs PM2.5 (ug/m3), O3 (ppb) and NO2 (ppb). This MOCK feeder recovers
plausible concentrations from the AQI.

Method (inverse US EPA AQI)
  The EPA AQI of a pollutant is a piecewise-linear function of its concentration:
      I = (I_hi - I_lo) / (C_hi - C_lo) * (C - C_lo) + I_lo
  inverted per segment:
      C = (I - I_lo) * (C_hi - C_lo) / (I_hi - I_lo) + C_lo
  Breakpoints (EPA, PM2.5 as revised in 2024; the 0.1 / 1-unit gaps between rows are closed so
  the inverse is continuous):
      AQI         PM2.5 24h ug/m3   O3 8h ppb       NO2 1h ppb
      0 - 50        0.0 -   9.0       0 -  54         0 -   53
      50 - 100      9.0 -  35.4      54 -  70        53 -  100
      100 - 150    35.4 -  55.4      70 -  85       100 -  360
      150 - 200    55.4 - 125.4      85 - 105       360 -  649
      200 - 300   125.4 - 225.4     105 - 200       649 - 1249
      300 - 500   225.4 - 325.4     405 - 604 (1h)  1249 - 2049
  (EPA has no 8-hour O3 above AQI 300; the 1-hour O3 row is used there.)

  The reported AQI is the MAX of the pollutants' sub-indices, so one AQI does not determine three
  concentrations. Mock assumption: PM2.5 is the dominant pollutant (its sub-index = the AQI, the
  usual case in a city), and O3 and NO2 sit at fixed shares of it (sub-index = share x AQI,
  0.3 each by default, `TripletCAirConfig`). Each sub-index is then inverted with the table above.

Then each reading goes through src/air.py unchanged: Ox, smoothing with the reading one lag
earlier (per device), season thresholds, Risk = max(R_pm, R_ox) + 0.10 x min(R_pm, R_ox), and the
level normal < 70 <= warning < 100 <= high <= 130 < critical. A zone's risk is the highest risk
among its fresh sensors (no hysteresis here: this is an advisory read-out for the City Brain).

Clock: Triplet-C `ts` is the Twin's simulation clock (RFC 3339, starts 2026-10-17), not wall time;
it also picks the season. A sensor is fresh when its last reading is at most `silence_s` older
than the latest Triplet-C timestamp seen. Readings whose status is not "ok" are skipped.

Advisory only: this module never calls the Twin.
"""
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .air import AirConfig, AirReading, SensorHistory, SensorRisk, compute, level_of

# (I_lo, I_hi, C_lo, C_hi)
PM25_BP: List[Tuple[float, float, float, float]] = [
    (0, 50, 0.0, 9.0), (50, 100, 9.0, 35.4), (100, 150, 35.4, 55.4),
    (150, 200, 55.4, 125.4), (200, 300, 125.4, 225.4), (300, 500, 225.4, 325.4)]
O3_BP = [  # ppb: 8-hour up to 300, 1-hour above
    (0, 50, 0, 54), (50, 100, 54, 70), (100, 150, 70, 85),
    (150, 200, 85, 105), (200, 300, 105, 200), (300, 500, 405, 604)]
NO2_BP = [  # ppb, 1-hour
    (0, 50, 0, 53), (50, 100, 53, 100), (100, 150, 100, 360),
    (150, 200, 360, 649), (200, 300, 649, 1249), (300, 500, 1249, 2049)]

ACCEPTED_STATUS = {"ok", "normal", ""}


def inverse_aqi(index: float, table: List[Tuple[float, float, float, float]]) -> float:
    """Concentration whose EPA sub-index is `index` (clamped to 0..500)."""
    i = min(max(float(index), 0.0), 500.0)
    for i_lo, i_hi, c_lo, c_hi in table:
        if i <= i_hi:
            return c_lo + (i - i_lo) * (c_hi - c_lo) / (i_hi - i_lo)
    return table[-1][3]


@dataclass(frozen=True)
class TripletCAirConfig:
    o3_share: float = 0.3      # O3 sub-index = o3_share x AQI
    no2_share: float = 0.3     # NO2 sub-index = no2_share x AQI
    silence_s: float = 900.0   # same as AirConfig.silence_s


def aqi_to_pollutants(aqi: float, cfg: TripletCAirConfig = TripletCAirConfig()) -> Dict[str, float]:
    return {"pm25": round(inverse_aqi(aqi, PM25_BP), 2),
            "o3": round(inverse_aqi(cfg.o3_share * aqi, O3_BP), 2),
            "no2": round(inverse_aqi(cfg.no2_share * aqi, NO2_BP), 2)}


def parse_ts(value: Any, default: datetime) -> datetime:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), timezone.utc)
    if isinstance(value, str):
        try:
            return datetime.fromtimestamp(float(value), timezone.utc)
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return default


class TripletCAirFeed:
    def __init__(self, config: TripletCAirConfig = TripletCAirConfig(),
                 air_config: AirConfig = AirConfig()) -> None:
        self.cfg = config
        self.air_cfg = air_config
        self.history: Dict[str, SensorHistory] = {}
        self.sensors: Dict[str, Tuple[SensorRisk, float]] = {}   # device -> (risk, aqi)
        self.latest: Optional[datetime] = None
        self._lock = threading.Lock()

    def ingest(self, readings: Iterable[Any], now: Optional[datetime] = None) -> Dict[str, Any]:
        default = now or datetime.now(timezone.utc)
        accepted, skipped = 0, []
        for r in readings:
            if not isinstance(r, dict):
                skipped.append({"reading": None, "why": "not a JSON object"})
                continue
            rid = r.get("reading_id")
            if r.get("device_type") != "air_quality":
                skipped.append({"reading": rid, "why": f"device_type {r.get('device_type')!r} not used"})
                continue
            status = str(r.get("status") or "").lower()
            if status not in ACCEPTED_STATUS:
                skipped.append({"reading": rid, "why": f"status {status!r}"})
                continue
            zone, dev = r.get("location"), r.get("device_id")
            if not (isinstance(zone, str) and zone.startswith("zone-") and isinstance(dev, str)):
                skipped.append({"reading": rid, "why": "location must be zone-N and device_id a string"})
                continue
            try:
                aqi = float(r["value"])
            except (KeyError, TypeError, ValueError):
                skipped.append({"reading": rid, "why": "value missing or not a number"})
                continue
            if not 0.0 <= aqi <= 500.0:
                skipped.append({"reading": rid, "why": f"AQI {aqi} out of range 0..500"})
                continue
            ts = parse_ts(r.get("ts"), default)
            with self._lock:
                prev = self.sensors.get(dev)
                if prev is not None and ts < prev[0].timestamp:
                    skipped.append({"reading": rid, "why": "older than the last reading of this device"})
                    continue
                reading = AirReading(sensor_id=dev, zone=zone, timestamp=ts, **aqi_to_pollutants(aqi, self.cfg))
                sr = compute(reading, self.history.setdefault(dev, SensorHistory()), self.air_cfg)
                self.sensors[dev] = (sr, aqi)
                self.latest = ts if self.latest is None else max(self.latest, ts)
            accepted += 1
        return {"accepted": accepted, "skipped": skipped}

    def assess(self, zone: str) -> Dict[str, Any]:
        with self._lock:
            now = self.latest
            fresh = [(sr, aqi) for sr, aqi in self.sensors.values()
                     if sr.zone == zone and now is not None
                     and (now - sr.timestamp).total_seconds() <= self.cfg.silence_s]
        if not fresh:
            return {"zone": zone, "aqi": None, "risk": None, "level": "unknown",
                    "reason": f"{zone}: no fresh Triplet-C air reading."}
        sr, aqi = max(fresh, key=lambda x: x[0].risk)
        level = level_of(sr.risk, self.air_cfg)
        return {"zone": zone, "aqi": float(aqi), "risk": round(sr.risk, 1), "level": level,
                "reason": (f"{zone}: AQI {aqi:.0f} ({sr.sensor_id}) -> mock PM2.5 {sr.pm25:.1f} ug/m3, "
                           f"Ox {sr.ox:.1f} ppb; risk {sr.risk:.0f}, {sr.driver} driven, "
                           f"{sr.season} season -> {level}.")}
