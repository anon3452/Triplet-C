"""Triplet-C Twin adapter (read-only, advisory).

Triplet-C (github.com/anon3452/Triplet-C) has six zones, ``zone-1`` .. ``zone-6``, each fed by one power_load
substation ``zN-pl1`` (MW, operating range 5..120). A zone blacks out if its load stays above 114 MW for 60
simulation seconds. Readings arrive on Kafka ``twin.sensors`` as::

    {"reading_id", "device_id", "device_type", "ts", "seq", "value", "unit", "location": "zone-N", "status", "sig"}

and the grid is actuated through the MCP tool ``switch_grid(device_id, target_state)``. Each target state scales
the zone's demand target (Twin physics spec, first-order response with tau = 120 s):

    grid_a 1.00 (normal) · grid_b 0.85 (transfer) · island 0.60 · shed 0.40 · standby 0.20

This adapter only *reads*. The City Brain orchestrator is the only component that commands the Twin, so
``send_command`` always refuses. Readings are pushed in (HTTP or a mock feed) and translated to the engine's
canonical ``PowerReading``; the grid states are exposed as ``GridOption`` objects the advisor ranks.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..schemas import (CityDescriptor, CommandAck, PowerReading, Switch, SwitchCommand, SwitchKind, SwitchState,
                       SwitchStatus, Zone, ZoneTag, to_kw)
from .base import PartnerError, ReadingsBatch

CITY_ID = "triplet-c"
ZONES = [f"zone-{i}" for i in range(1, 7)]
ZONE_NAMES = {
    "zone-1": "zone 1", "zone-2": "zone 2", "zone-3": "zone 3", "zone-4": "zone 4",
    "zone-5": "University & Hospital", "zone-6": "zone 6",
}
PRIORITY_ZONES = frozenset({"zone-5"})       # University & Hospital: never shed
CAPACITY_MW = 120.0                           # substation rating (sensor range 5..120 MW)
BLACKOUT_MW = 114.0                           # > 114 MW for 60 sim-seconds -> blackout
BLACKOUT_HOLD_S = 60.0
TAU_S = 120.0                                 # Twin power-load time constant


def substation_of(zone_id: str) -> str:
    return f"z{zone_id.split('-')[1]}-pl1"


SUBSTATIONS = {substation_of(z): z for z in ZONES}   # device_id -> zone_id


class GridState(str, Enum):
    grid_a = "grid_a"      # normal feed
    grid_b = "grid_b"      # transfer to the alternate feed
    island = "island"
    shed = "shed"          # load shedding
    standby = "standby"


GRID_FACTOR = {GridState.grid_a: 1.00, GridState.grid_b: 0.85, GridState.island: 0.60,
               GridState.shed: 0.40, GridState.standby: 0.20}


@dataclass(frozen=True)
class GridOption:
    """One ``switch_grid`` target state, as the advisor sees it."""
    state: GridState
    factor: float
    cost: float                 # service cost added to the risk score (unitless, like decision.py's switching cost)
    recommendable: bool         # may appear in an advice's ``recommend`` field
    de_energizes: bool          # cuts served load (forbidden in a priority zone)
    meaning: str


GRID_OPTIONS: dict[GridState, GridOption] = {
    GridState.grid_a: GridOption(GridState.grid_a, 1.00, 0.0, True, False, "normal feed"),
    GridState.grid_b: GridOption(GridState.grid_b, 0.85, 0.002, True, False, "transfer 15% of demand to feed B"),
    GridState.island: GridOption(GridState.island, 0.60, 0.05, False, True, "island the zone on local supply"),
    GridState.shed: GridOption(GridState.shed, 0.40, 0.02, True, True, "shed 60% of demand"),
    GridState.standby: GridOption(GridState.standby, 0.20, 0.08, False, True, "standby, 20% of demand served"),
}


def allowed_options(zone_id: str) -> list[GridOption]:
    """Options the decision may rank for a zone. A priority zone never gets a de-energizing option."""
    return [o for o in GRID_OPTIONS.values() if not (zone_id in PRIORITY_ZONES and o.de_energizes)]


def city_descriptor() -> CityDescriptor:
    zones = [Zone(zone_id=z, capacity_kw=CAPACITY_MW * 1000.0,
                  tags=[ZoneTag.hospital] if z in PRIORITY_ZONES else [])
             for z in ZONES]
    # Each substation is the zone's feeder: shedding it is the only de-energizing effect the engine's
    # canonical switch model can express. The richer grid states live in GRID_OPTIONS.
    switches = [Switch(switch_id=substation_of(z), kind=SwitchKind.feeder, from_zone=z) for z in ZONES]
    return CityDescriptor(city_id=CITY_ID, zones=zones, switches=switches)


# --------------------------------------------------------------------------- readings

class TripletCReading(BaseModel):
    """A ``twin.sensors`` reading. Extra keys (debug markers) are ignored; ``sig`` is checked by the Guardian."""
    model_config = ConfigDict(extra="ignore")
    reading_id: Optional[str] = None
    device_id: str = Field(min_length=1)
    device_type: str
    ts: Union[datetime, float]
    seq: Optional[int] = Field(default=None, ge=0)
    value: float
    unit: str = "MW"
    location: str
    status: str = "ok"
    sig: Optional[str] = None


def _ts(v: Union[datetime, float]) -> datetime:
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(float(v), tz=timezone.utc)
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def translate(raw: Any) -> tuple[Optional[PowerReading], Optional[str]]:
    """Triplet-C reading -> canonical PowerReading (kW). Returns (reading, None) or (None, reason).
    Non power-load devices give (None, "ignored: ...")."""
    try:
        r = TripletCReading.model_validate(raw)
    except ValidationError as exc:
        return None, f"invalid reading: {exc.errors()[0].get('msg', 'schema error')}"
    if r.device_type != "power_load":
        return None, f"ignored: device_type {r.device_type}"
    zone = SUBSTATIONS.get(r.device_id)
    if zone is None:
        return None, f"unknown power_load device {r.device_id}"
    if r.location != zone:
        return None, f"location {r.location} does not match {r.device_id} ({zone})"
    if r.status != "ok":
        return None, f"sensor status {r.status}"
    if r.value < 0:
        return None, "negative load"
    try:
        kw = to_kw(r.value, r.unit)
    except ValueError as exc:
        return None, str(exc)
    return PowerReading(sensor_id=r.device_id, zone_id=zone, ts=_ts(r.ts), value=kw, unit="kW", seq=r.seq), None


class TripletCFeed:
    """TwinPort for Triplet-C, fed by pushes. Never commands the Twin."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buf = ReadingsBatch()
        self._grid: dict[str, tuple[GridState, datetime]] = {}

    # -- inbound
    def push(self, items: list[Any]) -> ReadingsBatch:
        out = ReadingsBatch()
        for raw in items:
            rd, why = translate(raw)
            if rd is not None:
                out.valid.append(rd)
            elif not (why or "").startswith("ignored"):
                out.rejected.append((raw, why))
        with self._lock:
            self._buf.valid.extend(out.valid)
            self._buf.rejected.extend(out.rejected)
        return out

    def set_grid_state(self, device_id: str, state: GridState, ts: Optional[datetime] = None) -> None:
        if device_id not in SUBSTATIONS:
            raise KeyError(device_id)
        with self._lock:
            self._grid[device_id] = (state, ts or datetime.now(timezone.utc))

    def grid_state(self, device_id: str) -> GridState:
        with self._lock:
            return self._grid.get(device_id, (GridState.grid_a, None))[0]

    # -- TwinPort
    def get_city(self) -> CityDescriptor:
        return city_descriptor()

    def get_readings(self) -> ReadingsBatch:
        with self._lock:
            batch, self._buf = self._buf, ReadingsBatch()
        return batch

    def get_switches(self) -> list[SwitchStatus]:
        now = datetime.now(timezone.utc)
        out = []
        with self._lock:
            for d in SUBSTATIONS:
                state, ts = self._grid.get(d, (GridState.grid_a, now))
                fed = state in (GridState.grid_a, GridState.grid_b)
                out.append(SwitchStatus(switch_id=d, ts=ts, state=SwitchState.closed if fed else SwitchState.open))
        return out

    def send_command(self, cmd: SwitchCommand) -> CommandAck:
        raise PartnerError("triplet-c", "send_command",
                           "advisory only: the City Brain orchestrator is the only component that commands the Twin",
                           retryable=False)
