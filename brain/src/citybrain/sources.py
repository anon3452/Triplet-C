"""
TwinSource: the single input/output interface between the Brain and the Triplet C city.

    LiveSource   the Triplet C Twin: readings from Kafka twin.sensors, commands and queries over MCP
    MockSource   brain/mocks/twin_standin.MockTwin in-process: the same reading objects, the same MCP tools and answers

Both are a `TwinBackedSource` around a client with one method, request(tool, arguments), so they build exactly the
same events (ReadingNormaliser) and send actions in exactly the same way (Action.twin_request()). The orchestrator
only ever sees this interface.

Each pass, the agents get the newest reading of every device (the Twin sends 10 per second per device).
A reading is refused, with the reason kept for /v1/status and logged once per device, when it comes from a device
the Twin did not register (a rogue device), when its zone or type does not match the registry, or when it is not a
valid Triplet C reading.
"""
from __future__ import annotations

import threading
import time
from typing import Dict, List, Optional

from .config import Config
from .contracts import (TWIN_STATUSES, Action, Event, Location, Origin, Reading, family_of, is_device_id, iso, iso_s,
                        metric_of, parse_ts, utc_now, zone_of)
from .mcp_client import TwinError, as_list


class ReadingNormaliser:
    """Triplet C reading object -> Event. Raises ValueError with a readable reason."""

    def __init__(self, source: str):
        self.source = source
        self.scenario_id: Optional[str] = None
        self.last_seen: Dict[str, tuple] = {}         # device -> (seq, ts) of the newest reading accepted
        self.head = None                              # newest simulation time seen on the stream (any device)
        self.max_lag_s = 15.0                         # a frame lagging the stream head by more is a delayed frame

    def event(self, r: dict, registry: Dict[str, dict]) -> Event:
        if not isinstance(r, dict):
            raise ValueError("a reading must be a JSON object")
        dev = str(r.get("device_id", ""))[:48]
        if not is_device_id(dev) or (registry and dev not in registry):
            raise ValueError(f"unregistered device '{dev}' (not in the Twin's list_devices): reading ignored")
        fam = family_of(dev)
        if r.get("device_type") not in (None, fam):
            raise ValueError(f"{dev}: device_type '{r.get('device_type')}' does not match the registry ({fam})")
        loc = r.get("location")
        if isinstance(loc, dict):                     # the Twin's schema also allows {"zone_id", "lat", "lon"}
            loc = loc.get("zone_id")
        zone = str(loc or zone_of(dev))
        if zone != zone_of(dev) or (registry and registry[dev].get("zone_id") not in (None, zone)):
            raise ValueError(f"{dev}: location '{zone}' does not match the registry ({zone_of(dev)})")
        ts = parse_ts(r.get("ts"))
        if ts is None:
            raise ValueError(f"{dev}: ts '{r.get('ts')}' is not an RFC 3339 time")
        try:
            value = float(r["value"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"{dev}: value '{r.get('value')}' is not a number")
        status = str(r.get("status") or "ok")
        if status not in TWIN_STATUSES:
            raise ValueError(f"{dev}: status '{status}' is not one of {', '.join(TWIN_STATUSES)}")
        rid = str(r.get("reading_id") or f"r-{dev}-{r.get('seq')}")[:64]
        seq = r.get("seq")
        last = self.last_seen.get(dev)
        if last is not None and isinstance(seq, int) and seq <= last[0]:
            raise ValueError(f"{dev}: reading {rid} (seq {seq}) is not newer than seq {last[0]} already received "
                             "(replayed or delayed frame)")
        if last is not None and ts < last[1]:
            raise ValueError(f"{dev}: reading {rid} is older ({r.get('ts')}) than one already received (delayed frame)")
        if self.head is None or ts > self.head:
            self.head = ts
        elif (self.head - ts).total_seconds() > self.max_lag_s:
            raise ValueError(f"{dev}: reading {rid} at {r.get('ts')} lags the stream by "
                             f"{(self.head - ts).total_seconds():.0f} s (delayed frame)")
        if isinstance(seq, int):
            self.last_seen[dev] = (seq, ts)
        return Event(event_id=rid, reading_id=rid, seq=int(seq) if isinstance(seq, int) and seq >= 0 else None,
                     ts=ts, source=self.source, scenario_id=self.scenario_id, type="reading", twin_status=status,
                     state={"sig": str(r.get("sig") or "")[:120]},
                     origin=Origin(layer="twin", device_id=dev, family=fam, kind="sensor"), location=Location.of(zone),
                     readings={metric_of(fam): Reading(value=value, unit=str(r.get("unit") or "")[:16])})

    def feedback(self, action: Action, answer: Optional[dict], error: Optional[TwinError]) -> Event:
        """The Twin's answer to a command, as an event on the same trace (closes the timeline)."""
        ok = error is None
        t = action.target
        state = {"ok": ok, "action_id": action.action_id, "tool": t.tool, "command": t.command,
                 "applied": answer if ok else None,
                 "error": None if ok else {"code": error.code, "message": error.message}}
        dev = t.device_id
        return Event(source=self.source, type="actuator_feedback", trace_id=action.trace_id, scenario_id=self.scenario_id,
                     origin=Origin(layer="twin", device_id=dev, family=family_of(dev), kind="actuator") if dev else
                     Origin(layer="twin", device_id="DISPATCH", family="dispatch", kind="system"),
                     location=action.location, state=state,
                     readings={"applied": Reading(value=1.0 if ok else 0.0, unit="bool")})


class TwinSource:
    name: str = "?"                 # "live" or "mock"

    def poll(self) -> List[Event]:
        raise NotImplementedError

    def send(self, action: Action) -> Event:
        raise NotImplementedError

    def devices(self) -> List[dict]:
        """Device registry with the latest values, for the control center."""
        return []

    def snapshot(self) -> dict:
        return {}

    def query(self, tool: str, args: Optional[dict] = None):
        """A read-only Twin query (get_device_state ...), for agents that need to check something."""
        raise TwinError("unsupported", "this source has no Twin queries")

    def status(self) -> dict:
        raise NotImplementedError

    def close(self) -> None:
        pass


class TwinBackedSource(TwinSource):
    QUERIES = {"list_devices", "get_device_state", "get_city_state", "get_reading", "get_readings", "get_command_result"}

    def __init__(self, cfg: Config, client, name: str):
        self.cfg = cfg
        self.client = client
        self.name = name
        self.norm = ReadingNormaliser(name)
        self.registry: Dict[str, dict] = {}          # device -> list_devices row (zone_id, device_type, status, actuator_state)
        self.latest: Dict[str, dict] = {}            # device -> newest reading object handed to the agents
        self._registry_at = -1e9
        self._sim_time: Optional[str] = None
        self._dispatches: Dict[str, int] = {}
        self._connected: Optional[bool] = None
        self._down_since: Optional[float] = None
        self._last_error: Optional[str] = None
        self._last_ok: Optional[str] = None
        self.rejected: List[str] = []
        self._rejected_at: Dict[str, float] = {}
        self.state_changes: List[dict] = []          # read by the Brain: connection up/down notices
        self.notices: List[dict] = []                # read by the Brain: refused readings (logged once per device a minute)
        # Test Book fault injection on the Brain's side of the link (works on the live Twin too)
        self.link_cut_until = 0.0
        self.link_cut_passes = 0                     # cut for this many Brain passes (scenarios: simulated time)
        self.actuator_fault = False

    # -------------------------------------------------------------- connection state
    def _ok(self) -> None:
        if self._connected is not True:
            self.state_changes.append({"connected": True, "message": f"{self.name} Twin connected"})
        self._connected, self._down_since, self._last_ok = True, None, iso(utc_now())

    def _fail(self, err: TwinError) -> None:
        self._last_error = err.message
        if self._connected is not False:
            self._down_since = time.monotonic()
            self.state_changes.append({"connected": False, "message": f"{self.name} Twin unreachable: {err.message}"})
        self._connected = False

    def down_for(self) -> float:
        return 0.0 if self._down_since is None else time.monotonic() - self._down_since

    def _refuse(self, dev: str, why: str, r: dict) -> None:
        self.rejected = (self.rejected + [why])[-20:]
        now = time.monotonic()
        if now - self._rejected_at.get(dev, -1e9) >= 60:
            self._rejected_at[dev] = now
            self.notices.append({"device": dev, "message": why, "reading": {k: r.get(k) for k in
                                 ("reading_id", "device_id", "device_type", "value", "location", "status")}
                                 if isinstance(r, dict) else None})

    # -------------------------------------------------------------- registry
    def refresh_registry(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._registry_at < self.cfg.twin.registry_s:
            return
        self._registry_at = now
        try:
            rows = as_list(self.client.request("list_devices", {}))
            reg = {}
            for row in rows:
                if isinstance(row, dict) and is_device_id(str(row.get("device_id", ""))):
                    reg[row["device_id"]] = row
            if reg:
                self.registry = reg
            city = self.client.request("get_city_state", {}) or {}
            self._sim_time = city.get("sim_time", self._sim_time)
            self._dispatches = {z: int((v or {}).get("active_dispatches") or 0) for z, v in (city.get("zones") or {}).items()}
            self._ok()
        except TwinError as e:
            if e.code in ("city_unreachable", "unauthorized"):
                self._fail(e)

    # -------------------------------------------------------------- interface
    def take_readings(self) -> List[dict]:
        raise NotImplementedError

    def poll(self) -> List[Event]:
        now = time.monotonic()
        if self.link_cut_passes > 0 or now < self.link_cut_until:
            self.link_cut_passes = max(0, self.link_cut_passes - 1)
            self._fail(TwinError("city_unreachable", "link to the Twin cut (Test Book fault injection on the Brain side)"))
            self.take_readings()                      # what arrives meanwhile is lost, as on a cut link
            return []
        if self._connected is False and now - getattr(self, "_retry_at", -1e9) >= 2.0:
            self._retry_at = now
            self.refresh_registry(force=True)         # the link came back? (at most every 2 s)
        else:
            self.refresh_registry()
        out: List[Event] = []
        for r in self.take_readings():
            dev = str(r.get("device_id", "?")) if isinstance(r, dict) else "?"
            try:
                ev = self.norm.event(r, self.registry)
            except (ValueError, TypeError) as e:
                self._refuse(dev, str(e).split("\n")[0][:300], r)
                continue
            self.latest[dev] = r
            out.append(ev)
        return out

    def send(self, action: Action) -> Event:
        req = action.twin_request()
        if self.actuator_fault:
            return self.norm.feedback(action, None, TwinError("unavailable", f"{action.target.actuator_id} did not answer "
                                                              "(actuator channel fault injected by the Test Book)"))
        try:
            answer = self.client.request(req["tool"], req["arguments"])
            self._ok()
            ans = answer if isinstance(answer, dict) else {"result": answer}
            if action.target.device_id and action.target.device_id in self.registry:
                st = dict(self.registry[action.target.device_id].get("actuator_state") or {})
                st.update({k: v for k, v in ans.items() if k in ("signal_plan", "valve_position", "grid_state")})
                self.registry[action.target.device_id]["actuator_state"] = st
            return self.norm.feedback(action, ans, None)
        except TwinError as e:
            if e.code in ("city_unreachable", "unauthorized"):
                self._fail(e)
            return self.norm.feedback(action, None, e)

    def query(self, tool: str, args: Optional[dict] = None):
        if tool not in self.QUERIES:
            raise TwinError("not_a_query", f"{tool} is not a read-only Twin query")
        return self.client.request(tool, dict(args or {}))

    def devices(self) -> List[dict]:
        out = []
        for dev, row in sorted(self.registry.items()):
            r = self.latest.get(dev) or {}
            out.append({"id": dev, "family": row.get("device_type") or family_of(dev), "zone": row.get("zone_id") or zone_of(dev),
                        "status": r.get("status") or row.get("status", "ok"), "value": r.get("value"),
                        "unit": row.get("unit") or r.get("unit"), "ts": r.get("ts"),
                        "actuator_state": row.get("actuator_state") or {}})
        return out

    def snapshot(self) -> dict:
        return {"sim_time": self._sim_time or max((str(r.get("ts", "")) for r in self.latest.values()), default=None),
                "active_dispatches": dict(self._dispatches)}

    def status(self) -> dict:
        return {"source": self.name, "connected": bool(self._connected), "last_ok": self._last_ok,
                "last_error": self._last_error, "down_for_s": round(self.down_for(), 1),
                "endpoint": getattr(self.client, "url", "in-process mock Twin"),
                "devices": len(self.registry), "rejected_messages": self.rejected[-5:]}

    def close(self) -> None:
        close = getattr(self.client, "close", None)
        if close:
            close()


class LiveSource(TwinBackedSource):
    """The Triplet C Twin: readings from Kafka, commands and queries over MCP."""

    def __init__(self, cfg: Config, client=None, consumer=None):
        from .kafka_io import ConsumerThread, make_consumer
        from .mcp_client import McpTwinClient
        client = client or McpTwinClient(cfg.twin.url(), cfg.twin.token(), cfg.twin.timeout_s)
        super().__init__(cfg, client, "live")
        self._lock = threading.Lock()
        self._pending: Dict[str, dict] = {}
        consumer = consumer or make_consumer(cfg.kafka, cfg.project_root(), "sensors", [cfg.kafka.topics.sensors])
        self.thread = ConsumerThread(consumer, self._on_message, "sensors").start()

    def _on_message(self, topic: str, data: dict) -> None:
        with self._lock:
            self._pending[str(data.get("device_id", ""))[:48]] = data

    def take_readings(self) -> List[dict]:
        with self._lock:
            out, self._pending = list(self._pending.values()), {}
        return sorted(out, key=lambda r: str(r.get("ts", "")))

    def status(self) -> dict:
        s = super().status()
        t = self.thread.status()
        silent = t["silent_for_s"]
        s["kafka"] = t
        s["connected"] = bool(self._connected) and silent is not None and silent < self.cfg.kafka.stale_after_s
        if not s["connected"] and not s["last_error"]:
            s["last_error"] = self.thread.error() or (f"no reading on {self.cfg.kafka.topics.sensors} "
                                                      + (f"for {silent:.0f} s" if silent is not None else "yet"))
        return s

    def close(self) -> None:
        self.thread.close()
        super().close()


class MockSource(TwinBackedSource):
    """The Triplet C Twin stand-in (brain/mocks/twin_standin.py) in-process. Scenarios drive it."""

    def __init__(self, cfg: Config, twin=None):
        from mocks.twin_standin import MockTwin      # brain/mocks (on sys.path, see run_brain.py)
        self.twin = twin or MockTwin(seed=cfg.mock.seed)
        super().__init__(cfg, self.twin, "mock")
        self.speed = 1.0                              # a scenario started from the control center runs faster

    def take_readings(self) -> List[dict]:
        return self.twin.step(self.cfg.mock.step_s * self.speed)

    def sim_now(self) -> str:
        return iso_s(self.twin.now)


def make_source(cfg: Config, kind: Optional[str] = None) -> TwinSource:
    kind = kind or cfg.source
    if kind == "live":
        return LiveSource(cfg)
    if kind == "mock":
        return MockSource(cfg)
    raise ValueError(f"unknown source '{kind}' (use live or mock)")
