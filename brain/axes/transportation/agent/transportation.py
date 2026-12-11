"""
Transportation agent: the traffic cameras and their signal plans on the Triplet C Twin.

detect
    jam         a camera above `jam_flow` veh/min for `jam_samples` readings in a row (a short peak is not a jam);
                over once it stays below `clear_flow` for `clear_samples` readings
decide
    jam         set_signal_plan green_wave on that camera (the Twin lets about 15 % more vehicles through);
                normal when it clears
A2A skills (answered by this agent, which owns the signals)
    road_status     the camera evidence of a zone: each trusted camera's flow against its own normal flow, and the
                    cameras whose flow collapsed (below `collapse_ratio` of normal). Answered at once. The emergency
                    agent uses it to confirm an accident before dispatching.
    green_wave      responders on their way to a zone: its trusted cameras on green_wave (cameras named in 'avoid',
                    e.g. the crash site, stay as they are)
    end_green_wave  back to normal, unless a jam of this agent still holds that camera
Reroute (option `reroute_on_crash`, off by default): a green_wave asked for responders with crashed cameras in
'avoid' also closes the approach to the blocked junction (red_restriction on those cameras) and opens a detour
(green_wave on the zone's other cameras and on the cameras of the nearest zone); end_green_wave undoes all of it.
Silent on a calm day (T1) and on contained or missing cameras (T10): only trusted, recent readings count.
"""
from __future__ import annotations

from typing import Dict, List, Tuple

from citybrain.agents.base import Agent, CityView, Finding, Plan
from citybrain.contracts import Event, Location, devices_in


class TransportationAgent(Agent):
    """Transportation: traffic cameras and signal plans; answers road_status and green_wave for the other axes."""
    axis = "transportation"
    families = {"traffic_camera"}
    skills = {
        "road_status": "the camera evidence of a zone (input: zone): flow vs normal flow, and the cameras whose flow "
                       "collapsed; answered at once",
        "green_wave": "keep a zone's roads flowing for responders (input: zone, avoid: [camera ids])",
        "end_green_wave": "signals of a zone back to normal (input: zone)",
    }

    def __init__(self, cfg):
        super().__init__(cfg)
        self.high: Dict[str, int] = {}
        self.low: Dict[str, int] = {}
        self.jammed: set = set()
        self.waved: Dict[str, List[str]] = {}       # zone -> cameras on green_wave for responders
        self.closed: Dict[str, List[str]] = {}      # zone -> crashed cameras held on red_restriction (reroute)

    # ------------------------------------------------------------------ helpers
    def normal_flow(self, dev: str, city: CityView) -> float:
        """What the camera should see: the higher of its own median flow over its history and the flow of the zone's
        other trusted camera (same road network, same time of day). A collapse that already lasts a while still
        shows against the other camera."""
        s = sorted(city.series(dev))
        own = s[len(s) // 2] if s else 0.0
        others = [city.value(d) or 0.0 for d in devices_in(city.registry.get(dev, {}).get("zone") or f"zone-{dev[1]}",
                                                           "traffic_camera") if d != dev and city.usable(d)]
        return max([own] + others)

    @staticmethod
    def _nearest_zone(zone: str) -> str:
        from citybrain.contracts import ZONE_LATLON, ZONES
        la, lo = ZONE_LATLON[zone]
        return min((z for z in ZONES if z != zone),
                   key=lambda z: (ZONE_LATLON[z][0] - la) ** 2 + ((ZONE_LATLON[z][1] - lo) * 0.8) ** 2)

    # ------------------------------------------------------------------ detect
    def detect(self, ev: Event, city: CityView) -> List[Finding]:
        dev, flow = ev.origin.device_id, ev.value() or 0.0
        jam, clear = self.num("jam_flow", 140), self.num("clear_flow", 110)
        key = f"transportation:jam:{dev}"
        if flow > jam:
            self.high[dev], self.low[dev] = self.high.get(dev, 0) + 1, 0
        elif flow < clear:
            self.low[dev], self.high[dev] = self.low.get(dev, 0) + 1, 0
        if dev not in self.jammed and self.high.get(dev, 0) >= int(self.num("jam_samples", 3)):
            self.jammed.add(dev)
            return [Finding(key, f"Traffic jam at {dev}", "jam", "watch", 0.8,
                            f"{dev} above {jam:g} veh/min for {self.high[dev]} readings ({flow:.0f} veh/min)",
                            Location.of(ev.zone), {"device": dev, "readings": [ev.reading_id]})]
        if dev in self.jammed and self.low.get(dev, 0) >= int(self.num("clear_samples", 3)):
            self.jammed.discard(dev)
            return [Finding(key, f"Traffic jam at {dev}", "jam", "info", 0.9,
                            f"{dev} back below {clear:g} veh/min ({flow:.0f} veh/min)", Location.of(ev.zone),
                            {"device": dev, "readings": [ev.reading_id]}, resolved=True)]
        return []

    # ------------------------------------------------------------------ decide
    def decide(self, f: Finding, city: CityView) -> List[Plan]:
        if f.kind != "jam":
            return []
        dev = f.evidence["device"]
        if f.resolved:
            if any(dev in cams for cams in self.waved.values()):
                return []                                # responders still need it
            return [Plan("set_signal_plan", "signal_plan", device_id=dev, target_state="normal",
                         reason=f"{f.reason}: {dev} back to its normal plan")]
        return [Plan("set_signal_plan", "signal_plan", device_id=dev, target_state="green_wave", priority=2,
                     reason=f"{f.reason}: green wave at {dev} to drain the queue")]

    # ------------------------------------------------------------------ A2A
    def on_task(self, task, city: CityView) -> List[Tuple[Finding, List[Plan]]]:
        zone = self.zone_arg(task)
        if zone is None:
            self.a2a.update(task, "rejected", f"{task.skill} needs a zone (zone-1 .. zone-6)")
            return []
        cams = devices_in(zone, "traffic_camera")
        if task.skill == "road_status":
            ratio = self.num("collapse_ratio", 0.5)
            rows, collapsed = [], []
            for d in cams:
                if not city.usable(d):
                    rows.append({"device_id": d, "usable": False, "why": city.blocked.get(d) or city.status.get(d, "no data")})
                    continue
                plan = city.actuator(d, "signal_plan", "normal")
                if plan in ("all_red", "red_restriction"):
                    # the Brain itself closed this road: its low flow is expected, it is not evidence of a crash
                    rows.append({"device_id": d, "usable": False, "why": f"signal plan {plan}: low flow is expected"})
                    continue
                flow, normal = city.value(d) or 0.0, self.normal_flow(d, city)
                row = {"device_id": d, "usable": True, "flow": round(flow, 1), "normal": round(normal, 1),
                       "reading_id": city.latest[d].reading_id}
                rows.append(row)
                if normal > 5 and flow < ratio * normal:
                    collapsed.append(row)
            note = (f"{', '.join(c['device_id'] for c in collapsed)} below {ratio:.0%} of normal flow" if collapsed else
                    "no trusted camera of " + zone + " below " + f"{ratio:.0%}" + " of its normal flow")
            self.a2a.update(task, "completed", note, {"zone": zone, "cameras": rows, "collapsed": collapsed})
            return []
        if task.skill == "green_wave":
            avoid = set(task.input.get("avoid") or [])
            use = [d for d in cams if d not in avoid and city.usable(d)]
            if not use:
                self.a2a.update(task, "failed", f"no trusted camera of {zone} to put on green wave")
                return []
            plans: List[Plan] = []
            if self.p.get("reroute_on_crash") and avoid:
                crashed = [d for d in cams if d in avoid]
                detour_zone = self._nearest_zone(zone)
                detour = [d for d in devices_in(detour_zone, "traffic_camera") if city.usable(d)]
                self.closed[zone] = crashed
                plans += [Plan("set_signal_plan", "reroute_close", device_id=d, target_state="red_restriction", priority=1,
                               reason=f"{task.reason}: the junction at {d} is blocked by the crash: hold traffic back from it "
                                      f"(red restriction) and send it round by {', '.join(use)} and {detour_zone}")
                          for d in crashed]
                plans += [Plan("set_signal_plan", "reroute_detour", device_id=d, target_state="green_wave", priority=1,
                               reason=f"{task.reason}: detour around the blocked junction in {zone}: green wave at {d} "
                                      f"(nearest zone {detour_zone})") for d in detour]
                use = use + detour
            self.waved[zone] = use
            f = Finding(f"transportation:wave:{zone}", f"Green wave in {zone}", "wave", "info", 0.9,
                        f"{task.from_agent} asks (A2A): {task.reason}", Location.of(zone), {})
            return [(f, plans + [Plan("set_signal_plan", "green_wave", device_id=d, target_state="green_wave", priority=1,
                                      reason=f"{task.reason}: green wave at {d}", parameters={"a2a_task": task.task_id})
                                 for d in use if d.startswith(f"z{zone[-1]}-")])]
        if task.skill == "end_green_wave":
            use = [d for d in self.waved.pop(zone, []) + self.closed.pop(zone, []) if d not in self.jammed]
            self.a2a.update(task, "completed", f"{zone} signals back to normal" if use else f"nothing to undo in {zone}")
            if not use:
                return []
            f = Finding(f"transportation:wave:{zone}", f"Green wave in {zone}", "wave", "info", 0.9,
                        f"{task.from_agent}: {task.reason}", Location.of(zone), {}, resolved=True)
            return [(f, [Plan("set_signal_plan", "green_wave", device_id=d, target_state="normal",
                              reason=f"{task.reason}: {d} back to its normal plan") for d in use])]
        return super().on_task(task, city)
