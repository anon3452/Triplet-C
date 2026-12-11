"""Triplet-C advisor: the energy engine as an advisory service for the City Brain orchestrator.

It reads Triplet-C zone loads (pushed over HTTP, or from a built-in mock feed), forecasts each zone 45 s ahead
with the engine's AdaptiveForecaster, ranks the ``switch_grid`` states with the engine's risk measures
(decision.p_overload / decision.expected_exposure) and answers::

    GET /triplet-c/advice?zone=zone-N -> {"zone","load_mw","forecast_mw","horizon_s":45,"p_overload",
                                          "recommend":"none|shed|grid_b|grid_a","reason"}
    GET /triplet-c/advice             -> {"zones":[...]}

Advisory only: nothing here can call the Twin. The orchestrator decides and sends ``switch_grid`` itself, and
may tell us what it did with ``POST /triplet-c/grid-state`` so the advice follows the real grid state.

Model (Twin physics spec): the zone load relaxes towards target = demand x grid factor with tau = 120 s. The
forecast's 45 s change gives the current target, L + (F - L) / g with g = 1 - exp(-45/120); a grid state s moves
that target by factor_s / factor_now. Risk is measured against the 114 MW blackout threshold.

Rules: act only when P(overload) >= trigger or the zone is measured over 114 MW. Prefer grid_b (transfer).
Shed only as a last resort: grid_b does not bring the risk under the trigger and the zone is measured over
114 MW now. Zone-5 (University & Hospital) is never shed, islanded or put on standby. grid_a (restore) once the
zone's demand at grid_a is under 85 % of the limit.

Run:  PYTHONPATH=src:. python -m energy_brain.triplet_c --port 8400 [--mock]
"""
from __future__ import annotations

import argparse
import math
import random
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from .adapters.triplet_c import (BLACKOUT_HOLD_S, BLACKOUT_MW, CAPACITY_MW, GRID_FACTOR, GRID_OPTIONS,
                                 PRIORITY_ZONES, SUBSTATIONS, TAU_S, ZONE_NAMES, ZONES, GridState,
                                 TripletCFeed, allowed_options, substation_of)
from .decision import expected_exposure, p_overload
from .forecast import AdaptiveForecaster

HORIZON_S = 45


@dataclass
class AdvisorConfig:
    horizon_s: int = HORIZON_S
    limit_mw: float = BLACKOUT_MW
    tau_s: float = TAU_S
    trigger_p: float = 0.30           # act when P(overload within the horizon) reaches this
    restore_margin: float = 0.85      # back to grid_a when demand at grid_a <= margin x limit
    restore_p: float = 0.05
    restore_hold_s: float = 120.0     # keep a relief state at least this long (sim seconds) before restoring
    settle_s: float = 30.0            # after a state change, wait this long before asking for more relief
    priority_weight: float = 3.0
    warmup_samples: int = 10
    windows: tuple[int, int, int] = (10, 20, 40)
    stale_s: float = 30.0             # advice says "no recent readings" after this (sim seconds)


@dataclass
class ZoneTrack:
    model: AdaptiveForecaster
    last_mw: Optional[float] = None
    last_t: Optional[float] = None
    last_seq: Optional[int] = None
    over_since: Optional[float] = None
    accepted: int = 0


@dataclass
class OptionEval:
    state: GridState
    mu_mw: float                      # expected load at the horizon under this state
    p_overload: float
    score: float
    eligible: bool = True
    why_not: Optional[str] = None

    def brief(self) -> dict:
        return {"state": self.state.value, "forecast_mw": round(self.mu_mw, 2), "p_overload": round(self.p_overload, 3),
                "score": round(self.score, 4), "eligible": self.eligible, "why_not": self.why_not}


class TripletCAdvisor:
    def __init__(self, cfg: Optional[AdvisorConfig] = None, feed: Optional[TripletCFeed] = None):
        self.cfg = cfg or AdvisorConfig()
        self.feed = feed or TripletCFeed()
        self.city = self.feed.get_city()
        self._lock = threading.RLock()
        self.zones: dict[str, ZoneTrack] = {z: self._track() for z in ZONES}
        self.state_since: dict[str, Optional[float]] = {z: None for z in ZONES}   # sim time of last state change
        self.rejected_total = 0
        self.last_rejects: list[dict] = []

    def _track(self) -> ZoneTrack:
        w = self.cfg.windows
        return ZoneTrack(AdaptiveForecaster(max(w), self.cfg.warmup_samples, float(self.cfg.horizon_s), windows=w))

    # ------------------------------------------------------------------ ingest
    def ingest(self, items: list[Any]) -> dict:
        with self._lock:
            self.feed.push(items)
            batch = self.feed.get_readings()
            rejects = [{"reading_id": raw.get("reading_id") if isinstance(raw, dict) else None, "reason": why}
                       for raw, why in batch.rejected]
            accepted = 0
            for rd in sorted(batch.valid, key=lambda r: r.ts):
                why = self._accept(rd.zone_id, rd.ts.timestamp(), rd.kw / 1000.0, rd.seq)
                if why:
                    rejects.append({"reading_id": None, "device_id": rd.sensor_id, "reason": why})
                else:
                    accepted += 1
            self.rejected_total += len(rejects)
            self.last_rejects = (self.last_rejects + rejects)[-20:]
        return {"accepted": accepted, "rejected": rejects}

    def _accept(self, zone: str, t: float, mw: float, seq: Optional[int]) -> Optional[str]:
        z = self.zones[zone]
        if z.last_t is not None:
            restarted = seq is not None and z.last_seq is not None and seq < z.last_seq and t > z.last_t + 5
            if restarted:                                   # Twin restart: sequence reset, start the trend again
                self.zones[zone] = z = self._track()
            elif t < z.last_t:
                return "stale: older than the last accepted reading"
            elif seq is not None and z.last_seq is not None and seq <= z.last_seq:
                return "replayed sequence number"
        if z.last_t is None or t > z.last_t:
            z.model.update(t, mw)                           # one sample per timestamp feeds the trend
        z.last_mw, z.last_t, z.accepted = mw, t, z.accepted + 1
        if seq is not None:
            z.last_seq = seq
        if mw > self.cfg.limit_mw:
            z.over_since = t if z.over_since is None else z.over_since
        else:
            z.over_since = None
        return None

    def set_grid_state(self, device_id: str, state: GridState) -> None:
        with self._lock:
            zone = SUBSTATIONS[device_id]
            if self.feed.grid_state(device_id) != state:
                self.state_since[zone] = self.zones[zone].last_t
            self.feed.set_grid_state(device_id, state)

    # ------------------------------------------------------------------ evaluate
    def _evaluate(self, zone: str) -> Optional[dict]:
        z = self.zones[zone]
        if z.last_mw is None:
            return None
        c, L, h = self.cfg, z.last_mw, float(self.cfg.horizon_s)
        fc = z.model.snapshot()
        floor_s = 0.01 * c.limit_mw
        if fc.ready:
            f_h = fc.at(h)
            s = max(fc.std(h), floor_s)
        else:
            f_h, s = L, floor_s
        g = 1.0 - math.exp(-h / c.tau_s)
        cur = self.feed.grid_state(substation_of(zone))
        f_cur = GRID_FACTOR[cur]
        target = min(250.0, max(0.0, L + (f_h - L) / g))   # where the load is heading under the current state
        demand = target / f_cur                               # target at grid_a
        w = c.priority_weight if zone in PRIORITY_ZONES else 1.0
        opts: dict[GridState, OptionEval] = {}
        for o in allowed_options(zone):
            mu = f_h if o.state == cur else max(0.0, L + (demand * o.factor - L) * g)
            peak = max(mu, L) if o.state == cur else mu      # doing nothing: the worst point is now or at h
            cost = 0.0 if o.state == cur else o.cost
            opts[o.state] = OptionEval(o.state, mu, p_overload(peak, s, c.limit_mw),
                                       w * expected_exposure(peak, s, c.limit_mw) + cost)
        since = self.state_since[zone]
        held = (z.last_t - since) if since is not None else float("inf")
        return {"zone": zone, "L": L, "f_h": f_h, "s": s, "cur": cur, "demand": demand, "opts": opts, "held": held,
                "ready": fc.ready, "over_for": (z.last_t - z.over_since) if z.over_since is not None else 0.0}

    def _decide(self, ev: dict) -> tuple[str, str]:
        c, zone, L, cur, opts = self.cfg, ev["zone"], ev["L"], ev["cur"], ev["opts"]
        nothing = opts[cur]
        prio = zone in PRIORITY_ZONES
        lim = c.limit_mw
        # restore
        if cur != GridState.grid_a and ev["held"] >= c.restore_hold_s:
            if (ev["demand"] <= c.restore_margin * lim and opts[GridState.grid_a].p_overload < c.restore_p
                    and nothing.p_overload < c.trigger_p):
                return "grid_a", (f"demand at grid_a ~{ev['demand']:.0f} MW is under {c.restore_margin:.0%} of "
                                  f"{lim:.0f} MW: restore the normal feed")
        if nothing.p_overload < c.trigger_p and L <= lim:
            if cur != GridState.grid_a:
                return "none", f"relief on {cur.value} still needed: demand at grid_a ~{ev['demand']:.0f} MW"
            if nothing.p_overload >= 0.05:
                return "none", (f"load {L:.0f} MW, forecast {ev['f_h']:.0f} MW: P(overload) "
                                f"{nothing.p_overload:.0%} below the {c.trigger_p:.0%} trigger, watching")
            return "none", f"load {L:.0f} MW, forecast {ev['f_h']:.0f} MW: within limits"
        # relief: states that lower the load further than now
        cands = [e for s, e in opts.items() if GRID_OPTIONS[s].recommendable and GRID_FACTOR[s] < GRID_FACTOR[cur]]
        b = opts.get(GridState.grid_b) if GridState.grid_b in [e.state for e in cands] else None
        shed = opts.get(GridState.shed) if GridState.shed in [e.state for e in cands] else None
        if shed is not None:
            if b is not None and b.p_overload < c.trigger_p:
                shed.eligible, shed.why_not = False, "grid_b is enough"
            elif L <= lim:
                shed.eligible, shed.why_not = False, f"last resort only: not measured over {lim:.0f} MW yet"
        good = sorted((e for e in cands if e.eligible and e.score < nothing.score), key=lambda e: e.score)
        risk = f"P(overload) {nothing.p_overload:.0%} within {c.horizon_s} s"
        if L > lim:
            risk = f"measured {L:.0f} MW > {lim:.0f} MW for {ev['over_for']:.0f}/{BLACKOUT_HOLD_S:.0f} s"
        if not good:
            if ev["held"] < c.settle_s:
                return "none", f"{risk}; {cur.value} applied {ev['held']:.0f} s ago, waiting for the load to respond"
            if prio:
                return "none", f"{risk}; {ZONE_NAMES[zone]} is a priority zone, never shed: operator action needed"
            if shed is not None and shed.why_not:
                return "none", f"{risk}; shed {shed.why_not}"
            return "none", f"{risk}; no grid state left to relieve it from {cur.value}"
        best = good[0]
        if best.state == GridState.grid_b:
            return "grid_b", f"{risk}; transfer to grid_b brings it to ~{best.mu_mw:.0f} MW"
        return "shed", f"{risk}; grid_b not enough (~{b.mu_mw:.0f} MW), shed as last resort" if b else \
            f"{risk}; shed as last resort, ~{best.mu_mw:.0f} MW in {c.horizon_s} s"

    # ------------------------------------------------------------------ outputs
    def advice(self, zone: str) -> dict:
        if zone not in self.zones:
            raise KeyError(zone)
        with self._lock:
            ev = self._evaluate(zone)
            if ev is None:
                return {"zone": zone, "load_mw": 0.0, "forecast_mw": 0.0, "horizon_s": self.cfg.horizon_s,
                        "p_overload": 0.0, "recommend": "none", "reason": "no readings yet"}
            rec, reason = self._decide(ev)
        if zone in PRIORITY_ZONES and rec == "shed":       # defensive: can never happen by construction
            rec, reason = "none", "priority zone: never shed"
        return {"zone": zone, "load_mw": round(ev["L"], 2), "forecast_mw": round(ev["f_h"], 2),
                "horizon_s": self.cfg.horizon_s, "p_overload": round(ev["opts"][ev["cur"]].p_overload, 3),
                "recommend": rec, "reason": reason}

    def all_advice(self) -> dict:
        return {"zones": [self.advice(z) for z in ZONES]}

    def options(self, zone: str) -> dict:
        if zone not in self.zones:
            raise KeyError(zone)
        with self._lock:
            ev = self._evaluate(zone)
            if ev is None:
                return {"zone": zone, "grid_state": self.feed.grid_state(substation_of(zone)).value, "options": []}
            self._decide(ev)                                  # marks eligibility
            ranked = sorted(ev["opts"].values(), key=lambda e: e.score)
            return {"zone": zone, "device_id": substation_of(zone), "grid_state": ev["cur"].value,
                    "priority": zone in PRIORITY_ZONES, "forecast_ready": ev["ready"],
                    "demand_at_grid_a_mw": round(ev["demand"], 2), "sigma_mw": round(ev["s"], 2),
                    "limit_mw": self.cfg.limit_mw, "options": [e.brief() for e in ranked]}

    def health(self) -> dict:
        with self._lock:
            return {"status": "ok", "mode": "advisory", "commands_twin": False, "city": self.city.city_id,
                    "zones": {z: {"readings": t.accepted, "grid_state": self.feed.grid_state(substation_of(z)).value}
                              for z, t in self.zones.items()},
                    "rejected_total": self.rejected_total, "last_rejects": self.last_rejects[-5:]}


# ====================================================================== mock feed (standalone runs)

def power_target(t_hour: float) -> float:
    """Twin daily demand curve P*(t), MW (Triplet-C physics spec)."""
    t = t_hour % 24.0
    if t >= 21.0 or t < 5.0:
        return 30.0 + 3.0 * math.sin(2 * math.pi * ((t - 21.0) % 24.0) / 8.0)
    if t < 6.0:
        return 30.0 + 14.0 * (1.0 - math.cos(math.pi * (t - 5.0)))
    if t <= 20.0:
        return 30.0 + 70.0 * (0.6 * math.sin(math.pi * (t - 6.0) / 14.0) + 0.4)
    return 30.0 + (power_target(20.0) - 30.0) * (21.0 - t)        # 20:00-21:00 ramp down


@dataclass
class MockTwin:
    """A small Triplet-C power model: P* x grid factor, tau 120 s, grid_overload incidents. It reads the grid
    states the orchestrator reported to the advisor (it never receives commands from the advisor)."""
    advisor: TripletCAdvisor
    start: datetime = field(default_factory=lambda: datetime(2026, 11, 15, 11, 0, tzinfo=timezone.utc))
    incidents: dict[str, float] = field(default_factory=dict)      # zone -> sim second the overload starts
    seed: int = 7
    t: float = 0.0

    def __post_init__(self):
        self.rng = random.Random(self.seed)
        self.load = {z: power_target(self.start.hour + self.start.minute / 60) * (0.9 + 0.02 * i)
                     for i, z in enumerate(ZONES)}
        self.seq = {z: 0 for z in ZONES}
        self.active = set()

    def step(self, dt: float = 1.0) -> list[dict]:
        self.t += dt
        now = self.start + timedelta(seconds=self.t)
        p_star = power_target(now.hour + now.minute / 60 + now.second / 3600)
        out = []
        for i, z in enumerate(ZONES):
            dev = substation_of(z)
            state = self.advisor.feed.grid_state(dev)
            if z in self.incidents and self.t >= self.incidents[z]:
                self.active.add(z)
                del self.incidents[z]
            if z in self.active and state in (GridState.grid_b, GridState.shed, GridState.standby):
                self.active.discard(z)                                    # switch_grid resolves the incident
            target = p_star * (0.9 + 0.02 * i) * GRID_FACTOR[state]
            if z in self.active:
                target = max(target * 1.35, 118.0)
            a = 1.0 - math.exp(-dt / TAU_S)
            self.load[z] = min(CAPACITY_MW, max(5.0, self.load[z] + a * (target - self.load[z])
                                                + 0.3 * math.sqrt(dt) * self.rng.gauss(0, 1)))
            self.seq[z] += 1
            out.append({"reading_id": f"r-{dev}-{self.seq[z]}", "device_id": dev, "device_type": "power_load",
                        "ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "seq": self.seq[z], "value": round(self.load[z], 3),
                        "unit": "MW", "location": z, "status": "ok", "sig": None})
        return out

    def run(self, speed: float, stop: threading.Event) -> None:
        while not stop.is_set():
            self.advisor.ingest(self.step(1.0))
            stop.wait(1.0 / speed)


# ====================================================================== HTTP app

def create_app(advisor: Optional[TripletCAdvisor] = None):
    from fastapi import Body, FastAPI, HTTPException, Query

    adv = advisor or TripletCAdvisor()
    app = FastAPI(title="Energy advisor for Triplet-C", version="1.0",
                  description="Advisory only: never commands the Twin.")
    app.state.advisor = adv

    @app.post("/triplet-c/readings")
    def post_readings(body: Any = Body(...)):
        if isinstance(body, dict):
            items = body.get("readings", [body])
        elif isinstance(body, list):
            items = body
        else:
            raise HTTPException(422, "expected a list of Triplet-C readings")
        return adv.ingest(items)

    @app.get("/triplet-c/advice")
    def get_advice(zone: Optional[str] = Query(default=None)):
        if zone is None:
            return adv.all_advice()
        try:
            return adv.advice(zone)
        except KeyError:
            raise HTTPException(404, f"unknown zone {zone} (expected zone-1..zone-6)")

    @app.get("/triplet-c/options")
    def get_options(zone: str):
        try:
            return adv.options(zone)
        except KeyError:
            raise HTTPException(404, f"unknown zone {zone}")

    @app.post("/triplet-c/grid-state")
    def post_grid_state(body: dict = Body(...)):
        """The orchestrator reports a switch_grid it executed: {"device_id": "z3-pl1", "state": "grid_b"}."""
        dev, st = body.get("device_id"), body.get("state") or body.get("target_state")
        if dev not in SUBSTATIONS:
            raise HTTPException(404, f"unknown substation {dev}")
        try:
            adv.set_grid_state(dev, GridState(st))
        except ValueError:
            raise HTTPException(422, f"unknown grid state {st} (expected {[s.value for s in GridState]})")
        return {"device_id": dev, "grid_state": st}

    @app.get("/triplet-c/city")
    def get_city():
        return adv.city.model_dump(mode="json")

    @app.get("/triplet-c/health")
    def get_health():
        return adv.health()

    return app


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Energy advisor for the Triplet-C Twin (advisory only)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8400)
    ap.add_argument("--mock", action="store_true", help="feed it from a built-in mock of the Twin's power loads")
    ap.add_argument("--mock-speed", type=float, default=1.0, help="mock sim seconds per real second")
    ap.add_argument("--mock-incident", action="append", default=[], metavar="ZONE@SECONDS",
                    help="grid_overload in ZONE after SECONDS of mock time (repeatable), e.g. zone-3@60")
    a = ap.parse_args(argv)

    import uvicorn

    adv = TripletCAdvisor()
    stop = threading.Event()
    if a.mock:
        inc = {}
        for spec in a.mock_incident:
            z, _, s = spec.partition("@")
            if z not in ZONES:
                ap.error(f"unknown zone in --mock-incident {spec}")
            inc[z] = float(s or 60)
        twin = MockTwin(adv, incidents=inc)
        threading.Thread(target=twin.run, args=(a.mock_speed, stop), daemon=True).start()
    try:
        uvicorn.run(create_app(adv), host=a.host, port=a.port, log_level="warning")
    finally:
        stop.set()


if __name__ == "__main__":
    main()
