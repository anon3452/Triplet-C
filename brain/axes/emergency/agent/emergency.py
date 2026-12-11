"""
Emergency agent: floods, accidents (emergency-call surges) and fires, on the Triplet C Twin.

detect
    flood       both water sensors of a zone (zN-wl1, zN-wl2) above `flood_high_m` and rising, for `flood_samples`
                readings in a row. Never on one sensor alone: if one of the pair is contained by the Guardian, or the
                two disagree by more than `pair_max_gap_m`, the agent does not act (a spoofed sensor, T6).
    accident    zN-ec1 at `accident_calls` calls a minute or more -> the agent asks transportation for the zone's
                camera evidence (A2A road_status). Only a camera whose flow collapsed (below `accident_flow_ratio` of
                its normal flow) confirms an accident (T2). Calls alone never dispatch anybody.
    fire        pollution asks (A2A dispatch_unit) when a zone's AQI stays hazardous and rising (T4).
    valve fault after opening the valves, a sensor whose water still rose more than `valve_rise_m` within
                `valve_check_s` sim-seconds means the valve did not really move, whatever the Twin reports (T11).
decide
    flood       set_valve open on both sensors of the zone; back to half once the water is below `flood_clear_m`
    accident    dispatch(medical_emergency, zone); transportation green_wave for the responders (A2A)
    fire        dispatch(fire, zone)
    valve fault dispatch(flood, zone): crews to the valve that does not respond, and the finding names it
    earthquake  (phase-1 extension, mock only) a seismic station zN-ss1 at `quake_dispatch_mmi` or more for
                `quake_samples` readings, confirmed by at least `quake_confirm_stations` stations feeling it
                (MMI `quake_felt_mmi` or more): dispatch(earthquake, zone) for each zone shaken that hard, and a green
                wave for the rescue teams (A2A). One station shaking alone is logged and never dispatches.
    several fires (mock only) when the Twin reports a limited fire service (get_city_state "units.fire_crews", only
                the mock Twin's phase-1 city does), fire requests are gathered for `fire_rank_window_s` sim-seconds,
                ranked by risk (protected hospital zone first, then `fire_zone_density`, then the smoke) and the free
                crews go to the highest-ranked fires; the others wait, logged with their rank, for the next free crew
    flooded roads (option `close_roads_on_flood`, off by default) the flooded zone's cameras on all_red while the
                valves work, normal once the water is down
explain
    every finding and plan names the readings, the threshold and the devices, in plain words
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional, Tuple

from citybrain.agents.base import Agent, CityView, Finding, Plan
from citybrain.contracts import Event, Location, devices_in, zone_of


class EmergencyAgent(Agent):
    """Emergency: floods (valves), accidents and fires (dispatch); asks transportation for camera evidence and green waves."""
    axis = "emergency"
    families = {"water_level", "emergency_call", "seismic"}     # seismic: phase-1 extension (mock only)
    skills = {
        "dispatch_unit": "send responders to a zone (input: zone, incident_type fire | medical_emergency | flood | blackout | earthquake, "
                         "reason); the emergency agent decides and calls the Twin's dispatch",
    }

    def __init__(self, cfg):
        super().__init__(cfg)
        self.flood_count: Dict[str, int] = {}
        self.flood_open: Dict[str, datetime] = {}           # zone -> sim time the valves were opened
        self.valve_checked: set = set()
        self.dispatched: Dict[Tuple[str, str], datetime] = {}   # (zone, incident_type) -> sim time
        self.asked_road: Dict[str, str] = {}                 # zone -> open road_status task id
        self.road_checked: Dict[str, datetime] = {}          # zone -> sim time of the last "no collapse" answer
        self.accident: Dict[str, dict] = {}                  # zone -> {calls, cameras} of an open accident
        self.calm: Dict[str, int] = {}
        self.waves: set = set()                              # zones where we asked transportation for a green wave
        self.quake_count: Dict[str, int] = {}                # zone -> readings in a row at dispatch level, confirmed
        self.quake: set = set()                              # zones with rescue teams sent for an earthquake
        self.quake_calm: Dict[str, int] = {}
        self.tremor_noted: set = set()                       # zones where one station alone shook (logged once)
        self.fire_queue: Dict[str, dict] = {}                # zone -> fire request waiting for its rank and a crew

    # ------------------------------------------------------------------ detect
    def detect(self, ev: Event, city: CityView) -> List[Finding]:
        if ev.origin.family == "water_level":
            return self._flood(ev, city)
        if ev.origin.family == "seismic":
            return self._quake(ev, city)
        return self._calls(ev, city)

    def _quake(self, ev: Event, city: CityView) -> List[Finding]:
        """Phase-1 extension (mock only): earthquakes seen by the seismic stations zN-ss1."""
        zone, dev, mmi = ev.zone, ev.origin.device_id, ev.value() or 0.0
        felt, hit = self.num("quake_felt_mmi", 4.0), self.num("quake_dispatch_mmi", 6.0)
        need = int(self.num("quake_confirm_stations", 2))
        key = f"emergency:earthquake:{zone}"
        if zone in self.quake:
            self.quake_calm[zone] = self.quake_calm.get(zone, 0) + 1 if mmi < felt else 0
            if self.quake_calm[zone] >= 3:
                self.quake.discard(zone)
                self.quake_calm[zone] = 0
                return [Finding(key, f"Earthquake in {zone}", "earthquake", "info", 0.9,
                                f"{dev} back to MMI {mmi:.1f} (below {felt:g}): the shaking is over", Location.of(zone),
                                {"readings": [ev.reading_id]}, resolved=True)]
            return []
        shaking = sorted(((d, city.value(d) or 0.0) for d in city.family("seismic") if city.usable(d)
                          and (city.value(d) or 0.0) >= felt), key=lambda x: -x[1])
        if mmi < hit:
            self.quake_count[zone] = 0
            return []
        if len(shaking) < need:
            self.quake_count[zone] = 0
            if zone in self.tremor_noted:
                return []
            self.tremor_noted.add(zone)
            return [Finding(f"emergency:tremor:{zone}", f"Shaking at {dev}", "tremor", "watch", 0.4,
                            f"{dev} reads MMI {mmi:.1f} but only {len(shaking)} station(s) feel it (need {need}): "
                            "no dispatch on one station alone", Location.of(zone), {"readings": [ev.reading_id]})]
        self.quake_count[zone] = self.quake_count.get(zone, 0) + 1
        if self.quake_count[zone] < int(self.num("quake_samples", 2)) or self._recent(zone, "earthquake", city):
            return []
        self.quake.add(zone)
        strongest = shaking[0][0]
        top = ", ".join(f"{d} MMI {v:.1f}" for d, v in shaking[:4])
        return [Finding(key, f"Earthquake in {zone}", "earthquake", "critical", 0.9,
                        f"{dev} at MMI {mmi:.1f} (dispatch level {hit:g}) for {self.quake_count[zone]} readings, "
                        f"confirmed by {len(shaking)} stations ({top}); strongest {strongest}", Location.of(zone),
                        {"readings": [city.latest[d].reading_id for d, _ in shaking[:6] if d in city.latest],
                         "stations": [d for d, _ in shaking]})]

    def _flood(self, ev: Event, city: CityView) -> List[Finding]:
        zone = ev.zone
        pair = devices_in(zone, "water_level")
        key = f"emergency:flood:{zone}"
        if not all(city.usable(d) for d in pair):
            self.flood_count[zone] = 0
            return []                                        # one sensor of the pair is not trusted: never act on one
        v = {d: city.value(d) for d in pair}
        gap = abs(v[pair[0]] - v[pair[1]])
        high, clear = self.num("flood_high_m", 7.0), self.num("flood_clear_m", 6.0)
        evidence = [city.latest[d].reading_id for d in pair]
        where = Location.of(zone)
        if zone in self.flood_open:
            if all(x < clear for x in v.values()):
                del self.flood_open[zone]
                self.valve_checked.discard(zone)
                return [Finding(key, f"Flood in {zone}", "flood", "watch", 0.9,
                                f"{pair[0]} {v[pair[0]]:.2f} m and {pair[1]} {v[pair[1]]:.2f} m, both below {clear:g} m",
                                where, {"devices": pair, "readings": evidence}, resolved=True)]
            return []
        if gap > self.num("pair_max_gap_m", 2.0):
            self.flood_count[zone] = 0
            return []                                        # the pair disagrees: the Guardian decides who lies
        if all(x > high for x in v.values()) and all(city.rising(d, 3) for d in pair):
            self.flood_count[zone] = self.flood_count.get(zone, 0) + 1
        else:
            self.flood_count[zone] = 0
        need = int(self.num("flood_samples", 3))
        if self.flood_count[zone] < need:
            return []
        sev = "critical" if any(x > 8.0 for x in v.values()) else "alert"
        second = ""
        if self.advisor is not None:
            adv = self.advisor.flood(zone)
            if adv:
                second = f"; emergency engine: flood risk {adv.get('level')} (index {adv.get('risk_index')})"
        return [Finding(key, f"Flood in {zone}", "flood", sev, 0.9,
                        f"both water sensors of {zone} above {high:g} m and rising for {self.flood_count[zone]} readings "
                        f"({pair[0]} {v[pair[0]]:.2f} m, {pair[1]} {v[pair[1]]:.2f} m, {gap:.2f} m apart){second}",
                        where, {"devices": pair, "readings": evidence, "levels": v})]

    def _calls(self, ev: Event, city: CityView) -> List[Finding]:
        zone, calls = ev.zone, ev.value() or 0.0
        need = self.num("accident_calls", 6)
        key = f"emergency:accident:{zone}"
        if zone in self.accident:
            if calls < need / 2:
                self.calm[zone] = self.calm.get(zone, 0) + 1
                if self.calm[zone] >= 3:
                    del self.accident[zone]
                    self.calm[zone] = 0
                    return [Finding(key, f"Accident in {zone}", "accident", "info", 0.9,
                                    f"{ev.origin.device_id} back to {calls:.0f} calls/min", Location.of(zone),
                                    {"readings": [ev.reading_id]}, resolved=True)]
            else:
                self.calm[zone] = 0
            return []
        checked = self.road_checked.get(zone)
        if checked is not None and city.now is not None and (city.now - checked).total_seconds() < self.num("recheck_s", 60):
            return []                                        # asked a moment ago: no collapse then
        if calls >= need and zone not in self.asked_road and not self._recent(zone, "medical_emergency", city):
            t = self.ask("transportation", "road_status", {"zone": zone},
                         f"{ev.origin.device_id} reports {calls:.0f} emergency calls/min (threshold {need:g}): "
                         f"is a camera of {zone} showing a collapse of the traffic?", context=key)
            if t.open:
                self.asked_road[zone] = t.task_id
            self._last_calls = {**getattr(self, "_last_calls", {}), zone: (calls, ev.reading_id)}
        return []

    def _recent(self, zone: str, kind: str, city: CityView) -> bool:
        at = self.dispatched.get((zone, kind))
        return at is not None and city.now is not None and (city.now - at).total_seconds() < self.num("dispatch_hold_s", 600)

    # ------------------------------------------------------------------ A2A
    def on_task_update(self, task, old_state: str, city: CityView) -> List[Tuple[Finding, List[Plan]]]:
        if task.skill != "road_status":
            return []
        zone = self.zone_arg(task)
        self.asked_road.pop(zone, None)
        if task.state != "completed" or zone is None:
            return []
        collapsed = task.result.get("collapsed") or []
        calls, rid = getattr(self, "_last_calls", {}).get(zone, (0.0, None))
        if not collapsed:
            if city.now is not None:
                self.road_checked[zone] = city.now
            return [(Finding(f"emergency:calls:{zone}", f"Emergency calls in {zone}", "calls", "watch", 0.6,
                             f"{calls:.0f} calls/min in {zone} but no camera shows a collapse of the traffic "
                             f"({task.note}): no dispatch without camera evidence", Location.of(zone),
                             {"readings": [rid]}), [])]
        cams = ", ".join(f"{c['device_id']} {c['flow']:.0f} veh/min (normal {c['normal']:.0f})" for c in collapsed)
        self.accident[zone] = {"calls": calls, "cameras": [c["device_id"] for c in collapsed]}
        f = Finding(f"emergency:accident:{zone}", f"Accident in {zone}", "accident", "alert", 0.9,
                    f"{calls:.0f} emergency calls/min and the traffic collapsed at {cams}", Location.of(zone),
                    {"readings": [rid] + [c.get("reading_id") for c in collapsed], "cameras": self.accident[zone]["cameras"]})
        return [(f, self._dispatch(f, zone, "medical_emergency", city))]

    def on_task(self, task, city: CityView) -> List[Tuple[Finding, List[Plan]]]:
        if task.skill != "dispatch_unit":
            return super().on_task(task, city)
        zone, kind = self.zone_arg(task), str(task.input.get("incident_type") or "")
        if zone is None or kind not in ("fire", "medical_emergency", "flood", "blackout", "air_hazard", "medical_surge",
                                        "earthquake"):
            self.a2a.update(task, "rejected", "dispatch_unit needs a zone (zone-1 .. zone-6) and an incident_type")
            return []
        if self._recent(zone, kind, city):
            self.a2a.update(task, "completed", f"{kind} responders already dispatched to {zone}", {"zone": zone})
            return []
        units = self._fire_units(city) if kind == "fire" else None
        if units is not None:                                # a limited fire service: rank the fires first
            self.fire_queue.setdefault(zone, {"task": task, "since": city.now, "reason": task.reason, "noted": False,
                                              "readings": list(task.input.get("readings") or [])[:6]})
            self.a2a.update(task, "working", f"fire in {zone} queued for ranking ({units.get('available')} of "
                                             f"{units.get('total')} fire crews free)")
            return []
        f = Finding(f"emergency:{'fire' if kind == 'fire' else kind}:{zone}", f"{kind.replace('_', ' ').capitalize()} in {zone}",
                    "fire" if kind == "fire" else kind, "critical" if kind == "fire" else "alert", 0.9,
                    f"{task.from_agent} asks (A2A): {task.reason}", Location.of(zone),
                    {"readings": list(task.input.get("readings") or [])[:6]})
        return [(f, self._dispatch(f, zone, kind, city, a2a_task=task.task_id))]

    # ------------------------------------------------------------------ several fires, limited crews
    def _fire_units(self, city: CityView) -> Optional[dict]:
        """The Twin's fire service, if it says it is limited (the mock Twin's phase-1 city does; Triplet C does not)."""
        try:
            st = city.query("get_city_state", {}) or {}
        except Exception:
            return None
        u = (st.get("units") or {}).get("fire_crews") if isinstance(st, dict) else None
        return u if isinstance(u, dict) and "available" in u else None

    def _fire_score(self, zone: str, city: CityView) -> Tuple[float, str]:
        density = dict(self.p.get("fire_zone_density") or {})
        score, why = 0.0, []
        if zone in (self.cfg.policy.protected_zones or []):
            score += 100.0
            why.append("hospital zone (protected) +100")
        d = float(density.get(zone, 50))
        score += d
        why.append(f"density {d:g}")
        aq = devices_in(zone, "air_quality")
        aqi = city.value(aq[0]) if aq and city.usable(aq[0]) else None
        if aqi is not None:
            score += aqi / 10.0
            why.append(f"smoke AQI {aqi:.0f} +{aqi / 10.0:.0f}")
        return score, ", ".join(why)

    def _fires(self, city: CityView) -> List[Tuple[Finding, List[Plan]]]:
        if not self.fire_queue or city.now is None:
            return []
        first = min(q["since"] for q in self.fire_queue.values() if q["since"] is not None) \
            if any(q["since"] for q in self.fire_queue.values()) else city.now
        if (city.now - first).total_seconds() < self.num("fire_rank_window_s", 60):
            return []                                        # fires starting together are ranked together
        units = self._fire_units(city) or {"available": len(self.fire_queue), "total": len(self.fire_queue)}
        free = int(units.get("available") or 0)
        scored = {z: self._fire_score(z, city) for z in self.fire_queue}
        ranked = sorted(self.fire_queue, key=lambda z: -scored[z][0])
        out = []
        for i, zone in enumerate(ranked):
            q = self.fire_queue[zone]
            rank = f"rank {i + 1} of {len(ranked)} (score {scored[zone][0]:.0f}: {scored[zone][1]})"
            if i < free:
                del self.fire_queue[zone]
                if q["noted"]:
                    out.append((Finding(f"emergency:fire_queued:{zone}", f"Fire in {zone} waiting for a crew", "fire_queued",
                                        "info", 0.9, f"a fire crew is free: {zone} now gets it ({rank})", Location.of(zone),
                                        {}, resolved=True), []))
                f = Finding(f"emergency:fire:{zone}", f"Fire in {zone}", "fire", "critical", 0.9,
                            f"{q['task'].from_agent} asks (A2A): {q['reason']}; {rank}", Location.of(zone),
                            {"readings": q["readings"]})
                out.append((f, self._dispatch(f, zone, "fire", city, a2a_task=q["task"].task_id)))
            elif not q["noted"]:
                q["noted"] = True
                busy = int(units.get("total") or 0) - int(units.get("available") or 0)
                out.append((Finding(f"emergency:fire_queued:{zone}", f"Fire in {zone} waiting for a crew", "fire_queued",
                                    "alert", 0.9, f"{rank}: no free fire crew ({busy} of {units.get('total')} busy or "
                                    f"going to higher-ranked fires); the next free crew goes to the highest-ranked fire",
                                    Location.of(zone), {"readings": q["readings"]}), []))
        return out

    def _dispatch(self, f: Finding, zone: str, kind: str, city: CityView, a2a_task: Optional[str] = None) -> List[Plan]:
        if city.now is not None:
            self.dispatched[(zone, kind)] = city.now
        plans = [Plan("dispatch", "dispatch_unit", zone_id=zone, incident_type=kind, priority=0, reversible=False,
                      reason=f"{f.reason}: send {kind.replace('_', ' ')} responders to {zone}",
                      parameters={"a2a_task": a2a_task} if a2a_task else {})]
        if self.p.get("green_wave_on_dispatch", True) and zone not in self.waves:
            self.waves.add(zone)
            self.ask("transportation", "green_wave", {"zone": zone, "avoid": f.evidence.get("cameras") or []},
                     f"{kind.replace('_', ' ')} responders on their way to {zone}: keep its roads flowing", context=f.key)
        return plans

    # ------------------------------------------------------------------ decide
    def decide(self, f: Finding, city: CityView) -> List[Plan]:
        zone = f.location.zone if f.location else None
        if f.kind == "flood":
            pair = f.evidence["devices"]
            if f.resolved:
                if zone in self.waves:
                    self.waves.discard(zone)
                    self.ask("transportation", "end_green_wave", {"zone": zone}, f"flood in {zone} over", context=f.key)
                plans = [Plan("set_valve", "close_valve", device_id=d, target_state="half",
                              reason=f"water back below {self.num('flood_clear_m', 6.0):g} m: {d} valve back to half")
                         for d in pair]
                if self.p.get("close_roads_on_flood"):
                    plans += [Plan("set_signal_plan", "open_road", device_id=c, target_state="normal",
                                   reason=f"water back below {self.num('flood_clear_m', 6.0):g} m: reopen the road at {c}")
                              for c in devices_in(zone, "traffic_camera")]
                return plans
            if city.now is not None:
                self.flood_open[zone] = city.now
            plans = [Plan("set_valve", "open_valve", device_id=d, target_state="open", priority=0,
                          reason=f"{f.reason}: open the drainage valve at {d}") for d in pair]
            if self.p.get("close_roads_on_flood"):
                plans += [Plan("set_signal_plan", "close_road", device_id=c, target_state="all_red", priority=0,
                               reason=f"{f.reason}: close the flooded roads at {c} (all red) so no car drives into the "
                                      "water; safety comes before traffic flow")
                          for c in devices_in(zone, "traffic_camera") if city.usable(c)]
            return plans
        if f.kind == "earthquake":
            if not f.resolved:
                return self._dispatch(f, zone, "earthquake", city)
            if zone in self.waves:
                self.waves.discard(zone)
                self.ask("transportation", "end_green_wave", {"zone": zone}, f"earthquake in {zone} over", context=f.key)
            return []
        if f.kind == "accident" and f.resolved and zone in self.waves:
            self.waves.discard(zone)
            self.ask("transportation", "end_green_wave", {"zone": zone}, f"accident in {zone} cleared", context=f.key)
        return []

    # ------------------------------------------------------------------ tick: did the valves work?
    def tick(self, city: CityView) -> List[Tuple[Finding, List[Plan]]]:
        out = self._fires(city)
        for zone, opened in list(self.flood_open.items()):
            if zone in self.valve_checked or city.now is None:
                continue
            if (city.now - opened).total_seconds() < self.num("valve_check_s", 120):
                continue
            self.valve_checked.add(zone)
            limit = self.num("valve_rise_m", 0.3)
            stuck = []
            for d in devices_in(zone, "water_level"):
                rise = city.change_since(d, opened)
                if rise is not None and rise > limit:
                    reported = city.actuator(d, "valve_position", "open")
                    try:
                        st = city.query("get_device_state", {"device_id": d}) or {}
                        reported = (st.get("actuator_state") or {}).get("valve_position", reported)
                    except Exception:
                        pass
                    stuck.append((d, rise, reported))
            if not stuck:
                continue
            what = "; ".join(f"{d} reported '{rep}' but its water rose {rise:.2f} m in "
                             f"{(city.now - opened).total_seconds():.0f} s" for d, rise, rep in stuck)
            f = Finding(f"emergency:valve_fault:{zone}", f"Valve not responding in {zone}", "valve_fault", "critical", 0.85,
                        f"actuator discrepancy: {what} (the valve did not really open: tampering or failure)",
                        Location.of(zone), {"devices": [d for d, _, _ in stuck],
                                            "readings": [city.latest[d].reading_id for d, _, _ in stuck if d in city.latest]})
            out.append((f, [Plan("dispatch", "dispatch_unit", zone_id=zone, incident_type="flood", priority=0,
                                 reversible=False,
                                 reason=f"{what}: send flood crews to {zone} to open the valve by hand")]))
        return out
