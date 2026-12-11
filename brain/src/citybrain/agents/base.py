"""
The pattern every agent follows: detect -> decide -> act -> explain.

    detect(event, city)   -> [Finding]     what is happening (or what stopped happening), with evidence
    decide(finding, city) -> [Plan]        which Twin tool to call, and why (an empty list is a decision too)
    act(...)              -> [Action]      validated Action messages on the event's trace
    explain               every Finding and Plan carries a plain-language reason; the orchestrator logs it

Agents only read the city through `CityView`: the latest trusted reading of each device, a short history per device,
the Twin's actuator states, the situations and the Guardian's quarantine list. They never talk to the Twin or to the
Guardian themselves: the orchestrator does (`city.query` gives them read-only Twin queries through it).

Two more entry points, both returning [(Finding, [Plan])] that go through the same orchestrator path:
    tick(city)            called on every Brain loop, for checks that run on time (a valve that should have worked)
    on_task(task, city)   an A2A task another agent sent to this one (see citybrain/a2a.py); the receiver moves the
                          task to working / completed / rejected / failed with a note
and one way out: self.ask(to, skill, input, reason) sends an A2A task to another axis. on_task_update tells the
sender when one of its tasks changed state.
"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from ..contracts import (Action, ActionTarget, Event, Location, SEVERITY_RANK, ZONES, devices_in, family_of, zone_of)


@dataclass
class Finding:
    key: str                      # situation id, e.g. "emergency:flood:zone-2"
    title: str                    # e.g. "Flood in zone-2"
    kind: str                     # flood, accident, fire, air, overload, jam, valve_fault ...
    severity: str                 # info | watch | alert | critical
    confidence: float
    reason: str                   # the explanation shown everywhere
    location: Optional[Location] = None
    evidence: Dict[str, Any] = field(default_factory=dict)
    resolved: bool = False


@dataclass
class Plan:
    """One Twin tool call: device tools take device_id + target_state, dispatch takes zone_id + incident_type."""
    tool: str
    action_type: str
    reason: str
    device_id: Optional[str] = None
    target_state: Optional[str] = None
    zone_id: Optional[str] = None
    incident_type: Optional[str] = None
    priority: int = 1
    reversible: bool = True
    parameters: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Situation:
    id: str
    axis: str
    title: str
    kind: str
    severity: str
    status: str                   # active | contained | blocked | resolved
    zone: Optional[str]
    location: Optional[dict]
    started: str
    updated: str
    trace_id: str
    reason: str
    source: str
    actions: int = 0
    scenario_id: Optional[str] = None

    def view(self) -> dict:
        return dict(self.__dict__)


class CityView:
    """What agents may read. Filled by the orchestrator with trusted data only."""

    HISTORY = 120

    def __init__(self, cfg):
        self.cfg = cfg
        self.latest: Dict[str, Event] = {}                    # device -> last trusted reading
        self.history: Dict[str, Deque[Tuple[datetime, float]]] = defaultdict(lambda: deque(maxlen=self.HISTORY))
        self.registry: Dict[str, dict] = {}                   # device -> {family, zone}
        self.actuators: Dict[str, dict] = {}                  # device -> the Twin's actuator_state
        self.status: Dict[str, str] = {}                      # device -> ok | isolated | quarantined (Twin)
        self.blocked: Dict[str, str] = {}                     # device -> why its last reading was not used
        self.situations: Dict[str, Situation] = {}
        self.quarantine: Dict[str, str] = {}                  # device -> reason (Guardian)
        self.owned: Dict[str, str] = {}                       # resource -> situation that commanded it
        self.now: Optional[datetime] = None                   # simulation time of the newest reading
        self.query: Callable[[str, dict], Any] = lambda tool, args: None   # read-only Twin query (set by the orchestrator)

    def remember(self, ev: Event) -> None:
        dev = ev.origin.device_id
        self.latest[dev] = ev
        self.blocked.pop(dev, None)
        self.status[dev] = ev.twin_status
        if ev.location is not None:
            self.registry[dev] = {"family": ev.origin.family, "kind": ev.origin.kind, "zone": ev.location.zone}
        v = ev.value()
        if v is not None:
            self.history[dev].append((ev.ts, v))
        if self.now is None or ev.ts > self.now:
            self.now = ev.ts

    def forget(self, device: str, why: str) -> None:
        """A device whose data stopped being trusted: its old readings must not be used either."""
        self.latest.pop(device, None)
        self.history.pop(device, None)
        self.blocked[device] = why

    def update_registry(self, devices: List[dict]) -> None:
        for d in devices or []:
            dev = d.get("id") or d.get("device_id")
            if not dev or not family_of(dev):
                continue
            self.registry.setdefault(dev, {"family": family_of(dev), "kind": "sensor", "zone": zone_of(dev)})
            if d.get("actuator_state"):
                self.actuators[dev] = dict(d["actuator_state"])
            if d.get("status"):
                self.status[dev] = d["status"]

    # ------------------------------------------------------------------ reading helpers
    def value(self, device: str, default: Optional[float] = None) -> Optional[float]:
        ev = self.latest.get(device)
        return ev.value(default=default) if ev else default

    def usable(self, device: str) -> bool:
        """Trusted, recent data from a device the Twin and the Guardian have not contained."""
        return (device in self.latest and self.status.get(device, "ok") == "ok" and device not in self.quarantine
                and device not in self.blocked)

    def family(self, family: str) -> List[str]:
        return sorted(d for d, r in self.registry.items() if r["family"] == family)

    def in_zone(self, family: str, zone: str) -> List[str]:
        return devices_in(zone, family)

    def series(self, device: str, last: Optional[int] = None) -> List[float]:
        vals = [v for _, v in self.history.get(device, ())]
        return vals[-last:] if last else vals

    def rising(self, device: str, over: int = 3) -> bool:
        s = self.series(device, over + 1)
        return len(s) > over and s[-1] > s[0]

    def mean(self, device: str, last: Optional[int] = None) -> Optional[float]:
        s = self.series(device, last)
        return sum(s) / len(s) if s else None

    def change_since(self, device: str, since: datetime) -> Optional[float]:
        """Value now minus the value at (or just after) a simulation time."""
        h = self.history.get(device)
        if not h:
            return None
        start = next((v for t, v in h if t >= since), None)
        return None if start is None else h[-1][1] - start

    def actuator(self, device: str, key: str, default: Any = None) -> Any:
        return (self.actuators.get(device) or {}).get(key, default)

    def active(self, axis: Optional[str] = None, zone: Optional[str] = None) -> List[Situation]:
        return [s for s in self.situations.values() if s.status != "resolved"
                and (axis is None or s.axis == axis) and (zone is None or s.zone == zone)]


class Agent:
    axis = "?"
    families: set = set()          # Twin device types this agent reads

    skills: Dict[str, str] = {}    # A2A skills other agents may ask for: id -> what it does

    def __init__(self, cfg):
        self.cfg = cfg
        self.p = cfg.agent(self.axis)
        self.a2a = None                # the orchestrator's A2ABus (set when registered)
        self.view: Optional["CityView"] = None   # the orchestrator's city view (set when registered)
        self.ctx: Dict[str, Any] = {}  # trace and scenario of the event being handled (set by the orchestrator)
        self.advisor = None            # optional axis engine (citybrain/engines.py), set by the orchestrator

    def wants(self, ev: Event) -> bool:
        return ev.type == "reading" and ev.origin.family in self.families

    # -- the four steps -------------------------------------------------------
    def detect(self, ev: Event, city: CityView) -> List[Finding]:
        raise NotImplementedError

    def decide(self, f: Finding, city: CityView) -> List[Plan]:
        raise NotImplementedError

    def act(self, ev: Event, f: Finding, plans: List[Plan]) -> List[Action]:
        out = []
        evidence = [e for e in ([ev.event_id] + list(f.evidence.get("readings") or [])) if e][:8]
        for p in plans:
            target = ActionTarget(tool=p.tool, device_id=p.device_id, target_state=p.target_state,
                                  zone_id=p.zone_id, incident_type=p.incident_type)
            zone = target.zone or (f.location.zone if f.location else None)
            out.append(Action(
                trace_id=ev.trace_id, caused_by=list(dict.fromkeys(evidence)), source=ev.source, agent=self.axis,
                sim_ts=ev.ts.strftime("%Y-%m-%dT%H:%M:%SZ") if ev.type == "reading" else None,
                action_type=p.action_type, target=target, location=Location.of(zone) if zone else None,
                severity=f.severity, priority=p.priority, parameters={**p.parameters, "situation": f.key},
                reason=p.reason, confidence=f.confidence, reversible=p.reversible, situation_id=f.key))
        return out

    def handle(self, ev: Event, city: CityView) -> List[tuple]:
        """Run the four steps on one event. Returns [(finding, plans, actions)]."""
        result = []
        for f in self.detect(ev, city):
            plans = self.decide(f, city)
            result.append((f, plans, self.act(ev, f, plans)))
        return result

    def on_refused(self, action: Action, why: str, city: "CityView") -> None:
        """Called by the orchestrator when one of this agent's actions is vetoed or refused."""

    def on_feedback(self, action: Action, ok: bool, answer: Any, city: "CityView") -> None:
        """Called by the orchestrator with the Twin's answer to one of this agent's actions."""

    # -- A2A ---------------------------------------------------------------------
    def ask(self, to: str, skill: str, input: Optional[dict], reason: str, context: Optional[str] = None):
        """Send an A2A task to another axis agent; its plans come back through the orchestrator."""
        return self.a2a.send(self.axis, to, skill, input, reason, trace_id=self.ctx.get("trace_id"),
                             context_id=context, scenario_id=self.ctx.get("scenario_id"))

    def on_task(self, task, city: "CityView") -> List[Tuple[Finding, List[Plan]]]:
        """An A2A task for this agent. Default: rejected (the agent has no skills)."""
        self.a2a.update(task, "rejected", f"{self.axis} does not handle '{task.skill}'")
        return []

    def on_task_update(self, task, old_state: str, city: "CityView") -> List[Tuple[Finding, List[Plan]]]:
        """One of this agent's tasks changed state (completed, rejected, failed ...). Default: nothing to do."""
        return []

    def tick(self, city: "CityView") -> List[Tuple[Finding, List[Plan]]]:
        """Called on every Brain loop, without an event. Default: nothing."""
        return []

    # -- helpers ----------------------------------------------------------------
    def num(self, key: str, default: float) -> float:
        try:
            return float(self.p.get(key, default))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def zone_arg(task) -> Optional[str]:
        z = str(task.input.get("zone") or task.input.get("zone_id") or "")
        return z if z in ZONES else None

    @staticmethod
    def worse(a: str, b: str) -> str:
        return a if SEVERITY_RANK[a] >= SEVERITY_RANK[b] else b

    @staticmethod
    def now() -> float:
        return time.monotonic()
