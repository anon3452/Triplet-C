"""
Energy agent: the six substations (zN-pl1) on the Triplet C Twin.

detect
    overload    a substation above `shed_mw` for `shed_samples` readings, or one whose load trend reaches
                `forecast_mw` within `forecast_horizon_s` sim-seconds (early shedding, before the Twin's 60 s > 114 MW
                blackout). The trend is the energy engine's method: a least-squares line over the last
                `forecast_window_s` sim-seconds, with its regression prediction interval (its lower edge must reach
                forecast_mw), and only when the load really climbed `forecast_min_rise_mw` over the window (a load
                wandering around its level is not a trend). With engines.energy_url set, the energy engine's own 45 s forecast
                and overload probability are used instead, and the local trend stays as the fallback.
    recovered   a shed substation back below `restore_mw` for `shed_samples` readings
    blackout    a substation that collapses to under 15 MW without being shed -> emergency is asked to dispatch
                (A2A dispatch_unit, incident_type blackout)
decide
    overload    switch_grid shed. In a protected zone (policy.protected_zones, the hospital) or a zone with an active
                flood (its drainage pumps), never shed: switch_grid grid_b (load transfer) instead, and say why
    recovered   switch_grid grid_a
A reading the Guardian quarantined (a forged key, T9) never reaches the agent, so it never sheds on it.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

from citybrain.agents.base import Agent, CityView, Finding, Plan
from citybrain.contracts import Event, Location


def trend_forecast(points: List[Tuple[float, float]], horizon_s: float, k: float = 1.0) -> Optional[Tuple[float, float]]:
    """(forecast, upper band) at horizon_s after the last point, from a least-squares line with its prediction interval."""
    n = len(points)
    if n < 4:
        return None
    ts = [t for t, _ in points]
    ys = [y for _, y in points]
    tm, ym = sum(ts) / n, sum(ys) / n
    sxx = sum((t - tm) ** 2 for t in ts)
    if sxx <= 0:
        return None
    b = sum((t - tm) * (y - ym) for t, y in zip(ts, ys)) / sxx
    a = ym - b * tm
    resid = [y - (a + b * t) for t, y in zip(ts, ys)]
    s = math.sqrt(sum(r * r for r in resid) / max(1, n - 2))
    th = ts[-1] + horizon_s
    f = a + b * th
    band = k * s * math.sqrt(1 + 1 / n + (th - tm) ** 2 / sxx)
    return f, f - band                                  # the lower edge: shed only when even it gets there


class EnergyAgent(Agent):
    """Energy: substation overloads (shed or transfer), recovery, blackouts; protects the hospital zone."""
    axis = "energy"
    families = {"power_load"}
    skills = {"zone_load": "the load and grid state of a zone's substation (input: zone); answered at once"}

    def __init__(self, cfg):
        super().__init__(cfg)
        self.over: Dict[str, int] = {}
        self.under: Dict[str, int] = {}
        self.relieved: Dict[str, str] = {}          # device -> grid state we set (shed | grid_b)
        self.peak: Dict[str, float] = {}
        self.blackout: set = set()

    def _forecast(self, dev: str, zone: str, city: CityView) -> Optional[Tuple[float, str]]:
        horizon = self.num("forecast_horizon_s", 45)
        if self.advisor is not None:
            adv = self.advisor.energy(zone)
            if adv and adv.get("forecast_mw") is not None:
                return float(adv["forecast_mw"]), (f"energy engine: {adv['forecast_mw']:.0f} MW in {adv.get('horizon_s', 45)} s, "
                                                   f"P(overload) {float(adv.get('p_overload') or 0):.2f}")
        hist = list(city.history.get(dev, ()))
        if not hist:
            return None
        window = self.num("forecast_window_s", 60)
        h = [(t, v) for t, v in hist if (hist[-1][0] - t).total_seconds() <= window]
        if len(h) < 8 or (h[-1][0] - h[0][0]).total_seconds() < window * 0.6:
            return None
        t0 = h[0][0]
        pts = [((t - t0).total_seconds(), v) for t, v in h]
        fc = trend_forecast(pts, horizon)
        if fc is None:
            return None
        rise = pts[-1][1] - pts[0][1]
        if rise < self.num("forecast_min_rise_mw", 6.0):
            return None                    # no real climb over the window: the load only wanders around its level
        return fc[1], (f"load up {rise:.1f} MW in {pts[-1][0]:.0f} s, trend reaches {fc[0]:.0f} MW in {horizon:g} s "
                       f"(lower band {fc[1]:.0f} MW)")

    def detect(self, ev: Event, city: CityView) -> List[Finding]:
        dev, zone, mw = ev.origin.device_id, ev.zone, ev.value() or 0.0
        key = f"energy:overload:{zone}"
        shed, restore = self.num("shed_mw", 108), self.num("restore_mw", 90)
        need = int(self.num("shed_samples", 2))
        self.peak[dev] = max(self.peak.get(dev, 0.0) * 0.98, mw)
        out: List[Finding] = []
        if dev in self.relieved:
            self.under[dev] = self.under.get(dev, 0) + 1 if mw < restore else 0
            if self.under[dev] >= need:
                state = self.relieved.pop(dev)
                return [Finding(key, f"Substation overload in {zone}", "overload", "info", 0.9,
                                f"{dev} back to {mw:.0f} MW (below {restore:g} MW) on {state}", Location.of(zone),
                                {"device": dev, "readings": [ev.reading_id]}, resolved=True)]
            return []
        if mw < 15 and self.peak.get(dev, 0) > 90 and zone not in self.blackout:
            self.blackout.add(zone)
            self.ask("emergency", "dispatch_unit", {"zone": zone, "incident_type": "blackout", "readings": [ev.reading_id]},
                     f"{dev} collapsed to {mw:.0f} MW from {self.peak[dev]:.0f} MW without being shed: blackout in {zone}",
                     context=key)
        elif mw > 30:
            self.blackout.discard(zone)
        self.over[dev] = self.over.get(dev, 0) + 1 if mw > shed else 0
        why = None
        if self.over[dev] >= need:
            why = f"{dev} above {shed:g} MW for {self.over[dev]} readings ({mw:.1f} MW)"
        elif mw > restore:
            fc = self._forecast(dev, zone, city)
            if fc is not None and fc[0] >= self.num("forecast_mw", 114):
                why = f"{dev} at {mw:.1f} MW and rising: {fc[1]}, above {self.num('forecast_mw', 114):g} MW (blackout risk)"
        if why:
            out.append(Finding(key, f"Substation overload in {zone}", "overload", "critical" if mw > 114 else "alert", 0.9,
                               why, Location.of(zone), {"device": dev, "mw": mw, "readings": [ev.reading_id]}))
        return out

    def decide(self, f: Finding, city: CityView) -> List[Plan]:
        dev, zone = f.evidence["device"], f.location.zone
        if f.resolved:
            return [Plan("switch_grid", "restore_power", device_id=dev, target_state="grid_a",
                         reason=f"{f.reason}: {dev} back to grid_a")]
        if zone in self.cfg.policy.protected_zones:
            state, why = "grid_b", f"{zone} is protected (hospital): transfer the load to grid_b, never shed"
        elif any(s.kind == "flood" for s in city.active("emergency", zone)):
            state, why = "grid_b", f"active flood in {zone}: its drainage pumps keep power, transfer to grid_b instead of shedding"
        else:
            state, why = "shed", f"shed non-critical load at {dev}"
        self.relieved[dev] = state
        return [Plan("switch_grid", "load_shed" if state == "shed" else "load_transfer", device_id=dev, target_state=state,
                     priority=0, reason=f"{f.reason}: {why}")]

    def on_refused(self, action, why: str, city: CityView) -> None:
        if action.target.device_id in self.relieved and action.target.command in ("shed", "grid_b"):
            self.relieved.pop(action.target.device_id, None)

    def on_task(self, task, city: CityView) -> List[Tuple[Finding, List[Plan]]]:
        if task.skill != "zone_load":
            return super().on_task(task, city)
        zone = self.zone_arg(task)
        if zone is None:
            self.a2a.update(task, "rejected", "zone_load needs a zone (zone-1 .. zone-6)")
            return []
        dev = f"z{zone.split('-')[1]}-pl1"
        mw = city.value(dev) if city.usable(dev) else None
        state = city.actuator(dev, "grid_state", "grid_a")
        self.a2a.update(task, "completed", f"{dev}: {'no trusted reading' if mw is None else f'{mw:.0f} MW'} on {state}",
                        {"zone": zone, "device": dev, "load_mw": mw, "grid_state": state})
        return []
