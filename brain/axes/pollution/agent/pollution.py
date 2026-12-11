"""
Pollution agent: air quality (AQI) per zone on the Triplet C Twin (zN-aq1).

detect
    air level   a zone's AQI from its trusted sensor: info < `aqi_watch` <= watch < `aqi_alert` <= alert <
                `aqi_critical` <= critical. A level goes up once it holds `persist_samples` readings, and down once it
                stays lower for `clear_samples` readings (hysteresis: one noisy reading changes nothing).
                An isolated or untrusted sensor (stuck, T7) never reaches the agent: its zone has no air level.
    smoke       AQI above `aqi_alert`, still rising, for `persist_samples` readings: smoke from a fire (T4)
decide
    smoke       the Twin has no air actuator: the agent asks emergency to dispatch fire crews (A2A dispatch_unit,
                incident_type fire), once per episode
    bins        (phase-1 extension, mock only) waste bins zN-bn1/bn2: `bin_round_count` bins of a zone at
                `bin_round_pct` % or more -> dispatch(waste_collection, zone), one garbage-truck round for the zone;
                otherwise one bin at `bin_full_pct` % or more -> empty_bin on that bin only (no truck for one bin)
A2A skill
    air_status  the AQI and level of a zone, answered at once
Second opinion (optional): with engines.pollution_url set, the reason also gives the pollution engine's risk level.
"""
from __future__ import annotations

from typing import Dict, List, Tuple

from citybrain.agents.base import Agent, CityView, Finding, Plan
from citybrain.contracts import Event, Location, devices_in

LEVELS = ("info", "watch", "alert", "critical")


class PollutionAgent(Agent):
    """Pollution: AQI levels per zone; asks emergency for fire crews when smoke builds up."""
    axis = "pollution"
    families = {"air_quality", "waste_bin"}                  # waste_bin: phase-1 extension (mock only)
    skills = {"air_status": "the AQI and level of a zone (input: zone); answered at once"}

    def __init__(self, cfg):
        super().__init__(cfg)
        self.level: Dict[str, str] = {}
        self.pending: Dict[str, Tuple[str, int]] = {}      # zone -> (candidate level, readings held)
        self.smoke: Dict[str, int] = {}
        self.asked: Dict[str, str] = {}                     # zone -> dispatch_unit task id
        self.round: set = set()                             # zones with a garbage truck on its way (phase-1 extension)
        self.emptying: set = set()                          # bins ordered emptied one by one

    def level_of(self, aqi: float) -> str:
        if aqi >= self.num("aqi_critical", 200):
            return "critical"
        if aqi >= self.num("aqi_alert", 150):
            return "alert"
        if aqi >= self.num("aqi_watch", 100):
            return "watch"
        return "info"

    def _bins(self, ev: Event, city: CityView) -> List[Finding]:
        """Phase-1 extension (mock only): waste bins. Several full bins in a zone -> one truck round; one -> empty it."""
        zone, dev, fill = ev.zone, ev.origin.device_id, ev.value() or 0.0
        full, high = self.num("bin_full_pct", 90), self.num("bin_round_pct", 75)
        bins = [d for d in devices_in(zone, "waste_bin") if city.usable(d)]
        levels = {d: city.value(d) or 0.0 for d in bins}
        if zone in self.round:
            if all(v < 50 for v in levels.values()):
                self.round.discard(zone)
                return [Finding(f"pollution:bins:{zone}", f"Bins of {zone}", "bins", "info", 0.9,
                                f"bins of {zone} emptied ({', '.join(f'{d} {v:.0f} %' for d, v in levels.items())})",
                                Location.of(zone), {"readings": [ev.reading_id]}, resolved=True)]
            return []
        over = [d for d, v in levels.items() if v >= high]
        if len(over) >= int(self.num("bin_round_count", 2)):
            self.round.add(zone)
            return [Finding(f"pollution:bins:{zone}", f"Bins of {zone}", "bins", "watch", 0.85,
                            f"{len(over)} bins of {zone} at {high:g} % or more "
                            f"({', '.join(f'{d} {levels[d]:.0f} %' for d in over)}): one garbage-truck round for the zone",
                            Location.of(zone), {"devices": over,
                                                "readings": [city.latest[d].reading_id for d in over if d in city.latest]})]
        if fill < 50:
            self.emptying.discard(dev)
        if fill >= full and dev not in self.emptying:
            self.emptying.add(dev)
            others = ", ".join(f"{d} {v:.0f} %" for d, v in levels.items() if d != dev) or "none"
            return [Finding(f"pollution:bin_full:{dev}", f"Bin {dev} full", "bin_full", "alert", 0.9,
                            f"{dev} at {fill:.0f} % (limit {full:g} %); the other bins of {zone} are fine ({others}): "
                            "empty this bin, no truck round", Location.of(zone), {"device": dev, "readings": [ev.reading_id]})]
        return []

    def detect(self, ev: Event, city: CityView) -> List[Finding]:
        if ev.origin.family == "waste_bin":
            return self._bins(ev, city)
        zone, aqi, dev = ev.zone, ev.value() or 0.0, ev.origin.device_id
        out: List[Finding] = []
        key = f"pollution:air:{zone}"
        cur, new = self.level.get(zone, "info"), self.level_of(aqi)
        cand, n = self.pending.get(zone, (new, 0))
        n = n + 1 if cand == new else 1
        self.pending[zone] = (new, n)
        need = int(self.num("persist_samples", 3) if LEVELS.index(new) > LEVELS.index(cur) else self.num("clear_samples", 3))
        if new != cur and n >= need:
            self.level[zone] = new
            second = self._engine(zone)
            what = f"{dev} AQI {aqi:.0f} ({cur} -> {new}; levels {self.num('aqi_watch', 100):g}/{self.num('aqi_alert', 150):g}/" \
                   f"{self.num('aqi_critical', 200):g}){second}"
            out.append(Finding(key, f"Air quality in {zone}", "air", new if new != "info" else "info", 0.85, what,
                               Location.of(zone), {"aqi": aqi, "device": dev, "readings": [ev.reading_id]},
                               resolved=(new == "info")))
        # smoke: hazardous and still rising
        alert = self.num("aqi_alert", 150)
        if aqi > alert and city.rising(dev, 2):
            self.smoke[zone] = self.smoke.get(zone, 0) + 1
        elif aqi <= alert:
            self.smoke[zone] = 0
            if aqi < self.num("aqi_watch", 100):
                self.asked.pop(zone, None)
        if self.smoke.get(zone, 0) >= int(self.num("persist_samples", 3)) and zone not in self.asked:
            recent = [city.latest[dev].reading_id] if dev in city.latest else [ev.reading_id]
            t = self.ask("emergency", "dispatch_unit",
                         {"zone": zone, "incident_type": "fire", "readings": recent},
                         f"{dev} AQI {aqi:.0f} above {alert:g} and still rising for {self.smoke[zone]} readings: "
                         f"smoke from a fire in {zone}", context=key)
            self.asked[zone] = t.task_id
        return out

    def _engine(self, zone: str) -> str:
        if self.advisor is None:
            return ""
        a = self.advisor.air(zone)
        return f"; pollution engine: {a.get('level')} (risk {a.get('risk')})" if a else ""

    def decide(self, f: Finding, city: CityView) -> List[Plan]:
        if f.resolved:
            return []
        if f.kind == "bins":
            zone = f.location.zone
            return [Plan("dispatch", "garbage_round", zone_id=zone, incident_type="waste_collection", priority=2,
                         reversible=False, reason=f"{f.reason}: send a garbage truck to {zone}")]
        if f.kind == "bin_full":
            dev = f.evidence["device"]
            return [Plan("empty_bin", "empty_bin", device_id=dev, target_state="empty", priority=2,
                         reason=f"{f.reason}: empty {dev}")]
        return []                                          # no air actuator on the Twin: smoke goes to emergency (A2A)

    def on_task(self, task, city: CityView) -> List[Tuple[Finding, List[Plan]]]:
        if task.skill != "air_status":
            return super().on_task(task, city)
        zone = self.zone_arg(task)
        if zone is None:
            self.a2a.update(task, "rejected", "air_status needs a zone (zone-1 .. zone-6)")
            return []
        dev = devices_in(zone, "air_quality")[0]
        if not city.usable(dev):
            self.a2a.update(task, "completed", f"no trusted air sensor reading in {zone} ({city.blocked.get(dev) or 'no data'})",
                            {"zone": zone, "aqi": None, "level": None})
            return []
        aqi = city.value(dev)
        self.a2a.update(task, "completed", f"{zone}: AQI {aqi:.0f} ({self.level.get(zone, 'info')})",
                        {"zone": zone, "aqi": aqi, "level": self.level.get(zone, "info")})
        return []
