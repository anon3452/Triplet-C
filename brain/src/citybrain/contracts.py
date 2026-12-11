"""
Message contracts of the City Brain (v2, Triplet C).

The city is the Triplet C Twin: 6 zones (zone-1 .. zone-6) and 42 devices, 7 per zone:

    zN-tc1, zN-tc2   traffic_camera   veh/min    actuated with set_signal_plan
    zN-wl1, zN-wl2   water_level      metres     actuated with set_valve
    zN-pl1           power_load       MW         actuated with switch_grid
    zN-aq1           air_quality      AQI        (no actuator)
    zN-ec1           emergency_call   call/min   answered with dispatch(incident_type, zone_id)

Every message that enters or leaves the Brain is one of these pydantic models:

    Event    Twin -> Brain      one reading (from twin.sensors), an actuator answer, or a Brain heartbeat
    Verdict  Guardian -> Brain  how far the Brain can trust a device's data
    Action   Brain -> Twin      one MCP tool call, with the agent, the reason and the evidence
    decision Brain -> partners  Action.decision(): one brain.decisions message (sent | held | refused)

The live source (Kafka + MCP) and the mock source build the same models, so the orchestrator and the agents never
know which one is active. Unknown fields are refused (extra="forbid"): a partner that sends something unexpected gets
a clear error instead of a silent guess.
"""
from __future__ import annotations

import re
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

SCHEMA_EVENT = "citybrain.event/2"
SCHEMA_VERDICT = "citybrain.verdict/2"
SCHEMA_ACTION = "citybrain.action/2"

Source = Literal["live", "mock"]
Axis = Literal["emergency", "transportation", "pollution", "energy"]
AXES: tuple = ("emergency", "transportation", "pollution", "energy")
Severity = Literal["info", "watch", "alert", "critical"]
SEVERITY_RANK = {"info": 0, "watch": 1, "alert": 2, "critical": 3}

# ------------------------------------------------------------------ the city
ZONES: tuple = ("zone-1", "zone-2", "zone-3", "zone-4", "zone-5", "zone-6")
ZONE_NAMES = {"zone-1": "Downtown Financial", "zone-2": "Port & Coastal Harbor", "zone-3": "North Industrial Park",
              "zone-4": "West Residential Hills", "zone-5": "Central University & Med", "zone-6": "South Logistics Hub"}
ZONE_LATLON = {"zone-1": (36.8000, 10.1800), "zone-2": (36.8185, 10.3050), "zone-3": (36.8480, 10.2050),
               "zone-4": (36.8150, 10.1300), "zone-5": (36.8320, 10.1550), "zone-6": (36.7550, 10.2200)}

DEVICE_ID_RE = re.compile(r"^z([1-6])-(tc|wl|pl|aq|ec)([0-9]{1,2})$")
SYSTEM_ID_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,23}$")          # the Brain's own origins: AGENTS, FLEET, BRAIN ...
FAMILIES = {"tc": "traffic_camera", "wl": "water_level", "pl": "power_load", "aq": "air_quality", "ec": "emergency_call"}
METRIC = {"traffic_camera": "flow", "water_level": "level", "power_load": "load", "air_quality": "aqi",
          "emergency_call": "calls"}
UNITS = {"traffic_camera": "veh/min", "water_level": "meters", "power_load": "MW", "air_quality": "AQI",
         "emergency_call": "call/min"}
DEVICE_SUFFIXES = ("tc1", "tc2", "wl1", "wl2", "pl1", "aq1", "ec1")

# ------------------------------------------------------------------ the Twin's MCP actuation tools
TOOLS = ("dispatch", "set_signal_plan", "set_valve", "switch_grid")
SIGNAL_PLANS = ("normal", "green_wave", "red_restriction", "all_red", "adaptive")
VALVE_STATES = ("open", "half", "closed")
GRID_STATES = ("grid_a", "grid_b", "island", "shed", "standby")
INCIDENT_TYPES = ("medical_surge", "medical_emergency", "flood", "traffic_accident", "fire", "blackout", "air_hazard")
TWIN_STATUSES = ("ok", "isolated", "quarantined", "rolled_back", "modelled")   # the Twin's DeviceStatusEnum
TOOL_FAMILY = {"set_signal_plan": "traffic_camera", "set_valve": "water_level", "switch_grid": "power_load"}
_VALVE_RATIO = re.compile(r"^(100|[0-9]{1,2})(\.[0-9]+)?%$")
_EXAMPLE = {"traffic_camera": "z1-tc1", "water_level": "z1-wl1", "power_load": "z1-pl1", "waste_bin": "z1-bn1"}

# ------------------------------------------------------------------ mock-only extension (phase-1 devices)
# The phase-1 Test Book had seismic stations, waste bins and a garbage truck. The Triplet C Twin has none, so these
# exist ONLY on the mock Twin and ONLY while a scenario that asks for them ("city": "phase1") is running. Off by
# default: the live source, the Kafka/MCP path and the contract with the Triplet C Twin never see them.
EXT_DEVICE_ID_RE = re.compile(r"^z([1-6])-(ss|bn)([0-9]{1,2})$")
EXT_FAMILIES = {"ss": "seismic", "bn": "waste_bin"}
EXT_METRIC = {"seismic": "mmi", "waste_bin": "fill"}
EXT_UNITS = {"seismic": "MMI", "waste_bin": "%"}
EXT_DEVICE_SUFFIXES = ("ss1", "bn1", "bn2")
EXT_TOOLS = ("empty_bin",)
EXT_TOOL_FAMILY = {"empty_bin": "waste_bin"}
EXT_TOOL_STATES = {"empty_bin": ("empty",)}
EXT_INCIDENT_TYPES = ("earthquake", "waste_collection")
_EXT = {"on": False}


def set_mock_extensions(on: bool) -> None:
    """Turn the phase-1 mock devices on or off (the scenario runner does it, on the mock source only)."""
    _EXT["on"] = bool(on)


def mock_extensions() -> bool:
    return _EXT["on"]


def _match(device_id: str):
    m = DEVICE_ID_RE.match(device_id or "")
    if m is None and _EXT["on"]:
        m = EXT_DEVICE_ID_RE.match(device_id or "")
    return m


def is_device_id(device_id: str) -> bool:
    return _match(device_id) is not None


def metric_of(family: str) -> str:
    return METRIC.get(family) or (EXT_METRIC.get(family, "") if _EXT["on"] else "")


def tools() -> tuple:
    return TOOLS + EXT_TOOLS if _EXT["on"] else TOOLS


def incident_types() -> tuple:
    return INCIDENT_TYPES + EXT_INCIDENT_TYPES if _EXT["on"] else INCIDENT_TYPES


def all_devices() -> List[str]:
    return [f"z{z}-{s}" for z in range(1, 7) for s in DEVICE_SUFFIXES]


def family_of(device_id: str) -> Optional[str]:
    m = _match(device_id)
    return {**FAMILIES, **EXT_FAMILIES}[m.group(2)] if m else None


def zone_of(device_id: str) -> Optional[str]:
    m = _match(device_id)
    return f"zone-{m.group(1)}" if m else None


def devices_in(zone: str, family: Optional[str] = None) -> List[str]:
    n = zone.split("-")[1]
    sufs = DEVICE_SUFFIXES + EXT_DEVICE_SUFFIXES if _EXT["on"] else DEVICE_SUFFIXES
    return [d for d in (f"z{n}-{s}" for s in sufs) if family is None or family_of(d) == family]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def iso_s(dt: datetime) -> str:
    """The Twin's own time format (seconds, Z): '2026-10-17T16:11:56Z'."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(text: Any) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def new_id(prefix: str) -> str:
    """Short, sortable, unique id: prefix-<ms since epoch base36>-<random>."""
    ms = int(time.time() * 1000)
    digits, n = "", ms
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    while n:
        n, r = divmod(n, 36)
        digits = alphabet[r] + digits
    return f"{prefix}-{digits}{secrets.token_hex(2)}"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Location(Strict):
    zone: str = Field(description="Twin zone zone-1 .. zone-6")
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lon: Optional[float] = Field(default=None, ge=-180, le=180)

    @field_validator("zone")
    @classmethod
    def known_zone(cls, v: str) -> str:
        if v not in ZONES:
            raise ValueError(f"zone '{v}' is not a Twin zone (zone-1 .. zone-6)")
        return v

    @classmethod
    def of(cls, zone: str) -> "Location":
        lat, lon = ZONE_LATLON.get(zone, (None, None))
        return cls(zone=zone, lat=lat, lon=lon)


class Reading(Strict):
    value: float
    unit: str = Field(default="", max_length=16)

    @field_validator("value")
    @classmethod
    def finite(cls, v: float) -> float:
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError("value must be a finite number")
        return v


class Origin(Strict):
    layer: Literal["twin", "guardian", "brain", "operator"]
    device_id: str = Field(min_length=2, max_length=48)
    family: str = Field(min_length=2, max_length=24)
    kind: Literal["sensor", "actuator", "system"]

    @model_validator(mode="after")
    def twin_style_id(self) -> "Origin":
        ok = SYSTEM_ID_RE.match(self.device_id) if self.kind == "system" else _match(self.device_id)
        if not ok:
            raise ValueError(f"device_id '{self.device_id}' is not a Twin device id (expected e.g. z2-wl1, z1-tc1)")
        return self


class Event(Strict):
    schema_: Literal["citybrain.event/2"] = Field(default=SCHEMA_EVENT, alias="schema")
    event_id: str = Field(default_factory=lambda: new_id("ev"), max_length=64)
    trace_id: str = Field(default_factory=lambda: new_id("tr"), max_length=48)
    ts: datetime = Field(default_factory=utc_now, description="simulation time of the reading")
    source: Source
    scenario_id: Optional[str] = Field(default=None, max_length=16)
    type: Literal["reading", "actuator_feedback", "heartbeat"]
    origin: Origin
    location: Optional[Location] = None
    readings: Dict[str, Reading] = Field(default_factory=dict)
    state: Dict[str, Any] = Field(default_factory=dict)
    reading_id: Optional[str] = Field(default=None, max_length=64, description="the Twin's reading id: the evidence id")
    seq: Optional[int] = Field(default=None, ge=0)
    twin_status: Literal["ok", "isolated", "quarantined", "rolled_back", "modelled"] = "ok"

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @model_validator(mode="after")
    def coherent(self) -> "Event":
        if self.type == "reading" and not self.readings:
            raise ValueError("a 'reading' event needs at least one entry in 'readings'")
        if len(self.readings) > 32:
            raise ValueError("at most 32 metrics per event")
        return self

    @property
    def zone(self) -> Optional[str]:
        return self.location.zone if self.location else None

    def value(self, metric: Optional[str] = None, default: Optional[float] = None) -> Optional[float]:
        """The reading's value (its family's metric unless another one is named)."""
        r = self.readings.get(metric or metric_of(self.origin.family))
        return r.value if r is not None else default

    def dump(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)


VerdictStatus = Literal["trusted", "suspect", "untrusted", "quarantined", "released"]


class Verdict(Strict):
    schema_: Literal["citybrain.verdict/2"] = Field(default=SCHEMA_VERDICT, alias="schema")
    verdict_id: str = Field(default_factory=lambda: new_id("vd"), max_length=64)
    trace_id: Optional[str] = Field(default=None, max_length=48)
    ts: datetime = Field(default_factory=utc_now)
    source: Source
    device_id: str = Field(min_length=2, max_length=48)
    event_id: Optional[str] = Field(default=None, max_length=64)
    status: VerdictStatus
    confidence: float = Field(ge=0.0, le=1.0)
    reason: Optional[str] = Field(default=None, max_length=400)
    valid_for_s: float = Field(default=30.0, gt=0, le=86400)
    containment: Optional[Literal["none", "isolate", "quarantine", "rollback"]] = None

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @model_validator(mode="after")
    def reason_when_not_trusted(self) -> "Verdict":
        if self.status in ("suspect", "untrusted", "quarantined") and not self.reason:
            raise ValueError(f"a '{self.status}' verdict must give a reason")
        return self

    def dump(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)


class ActionTarget(Strict):
    """One Twin MCP actuation call. device tools take device_id + target_state; dispatch takes zone_id + incident_type."""
    tool: str = Field(json_schema_extra={"enum": list(TOOLS)})
    device_id: Optional[str] = None
    target_state: Optional[str] = Field(default=None, max_length=32)
    zone_id: Optional[str] = None
    incident_type: Optional[str] = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def valid_call(self) -> "ActionTarget":
        if self.tool not in tools():
            raise ValueError(f"tool '{self.tool}' is not one of {list(tools())}")
        if self.tool == "dispatch":
            if self.zone_id not in ZONES:
                raise ValueError(f"dispatch needs zone_id zone-1 .. zone-6, not '{self.zone_id}'")
            if self.incident_type not in incident_types():
                raise ValueError(f"dispatch incident_type '{self.incident_type}' is not one of {list(incident_types())}")
            return self
        fam = {**TOOL_FAMILY, **EXT_TOOL_FAMILY}[self.tool]
        if family_of(self.device_id or "") != fam:
            raise ValueError(f"{self.tool} acts on a {fam} device (e.g. {_EXAMPLE[fam]}), not '{self.device_id}'")
        allowed = {"set_signal_plan": SIGNAL_PLANS, "set_valve": VALVE_STATES, "switch_grid": GRID_STATES,
                   **EXT_TOOL_STATES}[self.tool]
        if self.target_state not in allowed and not (self.tool == "set_valve" and _VALVE_RATIO.match(self.target_state or "")):
            raise ValueError(f"{self.tool} target_state '{self.target_state}' is not one of {list(allowed)}")
        return self

    @property
    def actuator_id(self) -> str:
        return self.device_id or self.zone_id or "?"

    @property
    def command(self) -> str:
        return self.target_state or self.incident_type or "?"

    @property
    def zone(self) -> Optional[str]:
        return self.zone_id or zone_of(self.device_id or "")

    def arguments(self, idempotency_key: Optional[str] = None) -> dict:
        args = ({"incident_type": self.incident_type, "zone_id": self.zone_id} if self.tool == "dispatch"
                else {"device_id": self.device_id, "target_state": self.target_state})
        if idempotency_key:
            args["idempotency_key"] = idempotency_key[:64]
        return args


DECISION_INCIDENTS = {"flood": "flood", "accident": "medical_emergency", "fire": "fire", "air": "air_hazard",
                      "overload": "grid_overload", "jam": "traffic_jam", "valve_fault": "flood",
                      "earthquake": "earthquake", "bins": "waste_collection", "bin_full": "waste_bin_full"}


class Action(Strict):
    schema_: Literal["citybrain.action/2"] = Field(default=SCHEMA_ACTION, alias="schema")
    action_id: str = Field(default_factory=lambda: new_id("act"), max_length=48)
    trace_id: str = Field(max_length=48)
    caused_by: List[str] = Field(default_factory=list, max_length=32, description="event ids (reading ids) used")
    ts: datetime = Field(default_factory=utc_now)
    sim_ts: Optional[str] = Field(default=None, max_length=32, description="simulation time of the evidence")
    source: Source
    agent: Axis
    action_type: str = Field(min_length=2, max_length=40)
    target: ActionTarget
    location: Optional[Location] = None
    severity: Severity
    priority: int = Field(ge=0, le=3, description="0 immediate .. 3 low")
    parameters: Dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(min_length=3, max_length=600)
    confidence: float = Field(ge=0.0, le=1.0)
    reversible: bool = True
    situation_id: Optional[str] = Field(default=None, max_length=64)

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    def key(self) -> tuple:
        """What the action does to the city: used for de-duplication and cooldowns."""
        return (self.target.tool, self.target.actuator_id, self.target.command)

    def resource(self) -> str:
        """What the action claims: two actions on the same resource conflict."""
        t = self.target
        return f"dispatch:{t.zone_id}:{t.incident_type}" if t.tool == "dispatch" else t.device_id

    def twin_request(self) -> dict:
        """The MCP tools/call the Twin expects."""
        return {"tool": self.target.tool, "arguments": self.target.arguments(self.action_id)}

    def decision(self, status: str, reason: str) -> dict:
        """One brain.decisions message (Triplet C INTEGRATION.md section 2)."""
        kind = (self.situation_id or "").split(":")
        incident = DECISION_INCIDENTS.get(kind[1] if len(kind) > 1 else "", kind[1] if len(kind) > 1 else self.action_type)
        t = self.target
        params = ({"incident_type": t.incident_type} if t.tool == "dispatch" else {"target_state": t.target_state})
        return {"decision_id": f"d-{self.action_id}"[:48], "incident": incident,
                "zone_id": t.zone or (self.location.zone if self.location else ""), "action": t.tool,
                "target": t.actuator_id, "params": params,
                "evidence": [e for e in self.caused_by if e.startswith("r-")][:8], "status": status,
                "reason": reason[:300], "ts": self.sim_ts or iso_s(self.ts), "agent": self.agent}

    def dump(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)


SCHEMA_A2A = "citybrain.a2a/1"
TaskState = Literal["submitted", "working", "completed", "rejected", "failed", "canceled"]
OPEN_STATES = ("submitted", "working")
AGENT_NAME_RE = r"^[a-z][a-z0-9_-]{1,31}$"


class A2ATask(Strict):
    """One agent asking another to do something (A2A task model: a task with a skill, an input, a state that moves
    submitted -> working -> completed | rejected | failed | canceled, a result, and the history of its states).
    The four axis agents use it inside the Brain; partners (an axis engine, an operator tool) use it over HTTP."""
    schema_: Literal["citybrain.a2a/1"] = Field(default=SCHEMA_A2A, alias="schema")
    task_id: str = Field(default_factory=lambda: new_id("a2a"), max_length=48)
    trace_id: str = Field(default_factory=lambda: new_id("tr"), max_length=48)
    context_id: Optional[str] = Field(default=None, max_length=64, description="situation of the sender, if any")
    scenario_id: Optional[str] = Field(default=None, max_length=16)
    created: datetime = Field(default_factory=utc_now)
    updated: datetime = Field(default_factory=utc_now)
    from_agent: str = Field(pattern=AGENT_NAME_RE)
    to_agent: Axis
    skill: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    input: Dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(min_length=3, max_length=600, description="why the sender asks, in plain words")
    state: TaskState = "submitted"
    note: Optional[str] = Field(default=None, max_length=600, description="what the receiver said at the last state change")
    result: Dict[str, Any] = Field(default_factory=dict)
    history: List[Dict[str, Any]] = Field(default_factory=list, max_length=40)

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("input")
    @classmethod
    def small_input(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        if len(v) > 24 or len(repr(v)) > 4000:
            raise ValueError("input must stay small (at most 24 keys, 4000 characters)")
        return v

    @property
    def open(self) -> bool:
        return self.state in OPEN_STATES

    def dump(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)


def explain_validation(err: ValidationError, what: str) -> str:
    """One readable sentence per problem: 'event.origin: device_id 'x' is not a Twin device id'."""
    parts = []
    for e in err.errors()[:8]:
        loc = ".".join(str(p) for p in e.get("loc", ())) or "(root)"
        msg = e.get("msg", "invalid").replace("Value error, ", "")
        parts.append(f"{what}.{loc}: {msg}")
    more = len(err.errors()) - 8
    if more > 0:
        parts.append(f"... and {more} more")
    return "; ".join(parts)


def json_schemas() -> dict:
    """JSON Schema of the messages, served at /v1/schemas for partners."""
    return {
        "event": Event.model_json_schema(by_alias=True),
        "verdict": Verdict.model_json_schema(by_alias=True),
        "action": Action.model_json_schema(by_alias=True),
        "a2a_task": A2ATask.model_json_schema(by_alias=True),
    }
