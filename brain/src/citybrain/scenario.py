"""
Test Book scenario runner (spec R2: one trigger, one log file per run), Triplet C.

A scenario is a JSON file in brain/mocks/scenarios/<ID>.json: a timeline of steps played on the city, then checks on
the Brain's audit records and on what the Twin received. brain/mocks/scenarios/index.json lists them in order; only
the scenarios listed there are loaded.

Time is SIMULATION time. On the mock Twin a run is played as fast as the Brain can go (each Brain pass advances
mock.step_s simulated seconds), so a 30-minute storm takes seconds and every run is reproducible. On the live Twin
the steps use its Red Team API (RED_TEAM_URL, default http://127.0.0.1:8100, header X-Red-Team-Token from
RED_TEAM_TOKEN) and the run follows the Twin's own clock (get_city_state sim_time).

Steps ({"at": sim seconds, "do": ...}):
    inject_event   {"type", "zone_id", "device_id"?, "intensity"?, "duration_s"?}     rain_storm, traffic_accident, fire,
                                                                                    grid_overload, air_hazard
    inject_attack  {"capability", "target_device_id"?, "params"?}                    link, rogue, device_key,
                                                                                    device_physical, actuator, sensor_fault
    clear          {}                                                               every event and attack cleared
    push_event     {"event": {...}}       an event pushed over the network (validated like any partner input)
    push_raw       {"body": "..."}        a malformed message pushed over the network
    guardian       {"device", "status", "reason"}   the mock Guardian forces a verdict
    guardian_down  {"value": true|false}            the mock Guardian stops / resumes answering
    cut_link       {"seconds": n}                   the Brain's link to the Twin is cut for n sim seconds (both sources)
    actuator_fault {"value": true|false}            every command fails on the Brain's actuator channel (both sources)
Any step and any check may carry "modes": ["mock"] or ["live"].

"city": "phase1" (mock only) turns on the phase-1 extension for the run: seismic stations zN-ss1, waste bins
zN-bn1/bn2, the events earthquake, bin_fill and rush_hour, the tool empty_bin and the dispatch types earthquake and
waste_collection. It is turned off again when the run ends, so every other scenario and the live path never see it.
"agent_params": {"<axis>": {"<key>": value}} (mock only) sets agent options for that run only (e.g. reroute_on_crash).

Checks (all must pass):
    {"expect": "action", "agent"?, "tool"?, "device"?, "zone"?, "state"?}     an action the Brain sent
    {"expect": "no_action", same filters}           {"expect": "max_actions", "value": n}
    {"expect": "twin", "tool"?, "device"?, "zone"?, "state"?, "executed"?}   mock: the Twin's journal has this command
    {"expect": "no_twin", same filters}             mock: the Twin never received it
    {"expect": "journal", "event", "contains"?}     mock: e.g. event_resolved by actuation; {"expect": "no_journal", ...}
    {"expect": "value", "device", "below"?|"above"?, "max"?: true}  mock: the device stayed below/above (max over the run)
    {"expect": "decision", "status"?, "tool"?}      a decision record (the brain.decisions message)
    {"expect": "ignored", "device"}   {"expect": "situation", "axis", "kind"?}   {"expect": "feedback_refused"}
    {"expect": "before", "first": {twin filters}, "then": {twin filters}}   mock: the Twin received first before then
    {"expect": "record", "kind", "contains"}        {"expect": "system", "contains"}   {"expect": "conflict"}   {"expect": "error"}
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from .config import BRAIN_DIR
from .story import StoryBuilder, story_text, step_text

SCENARIO_DIR = BRAIN_DIR / "mocks" / "scenarios"


def load_index() -> List[dict]:
    """The groups of the Test Book, in order (index.json); without it, every file in one group."""
    try:
        idx = json.loads((SCENARIO_DIR / "index.json").read_text(encoding="utf-8"))
        return [g for g in idx.get("groups", []) if isinstance(g, dict) and isinstance(g.get("scenarios"), list)]
    except (OSError, ValueError):
        return [{"axis": "all", "title": "Scenarios",
                 "scenarios": sorted(p.stem for p in SCENARIO_DIR.glob("*.json") if p.stem != "index")}]


def load_scenarios() -> Dict[str, dict]:
    out = {}
    for g in load_index():
        for sid in g["scenarios"]:
            p = SCENARIO_DIR / f"{sid}.json"
            try:
                spec = json.loads(p.read_text(encoding="utf-8"))
                spec.setdefault("axis", g.get("axis"))
                out[spec["id"]] = spec
            except (OSError, ValueError, KeyError) as e:
                out[sid] = {"id": sid, "name": f"invalid scenario file: {e}", "steps": [], "checks": [], "invalid": True,
                            "axis": g.get("axis")}
    return out


# ---------------------------------------------------------------------- checks
def _match_target(t: dict, c: dict, agent: Optional[str] = None) -> bool:
    if c.get("agent") and agent != c["agent"]:
        return False
    if c.get("tool") and t.get("tool") != c["tool"]:
        return False
    if c.get("device") and t.get("device_id") != c["device"]:
        return False
    if c.get("zone") and (t.get("zone_id") or ("zone-" + str(t.get("device_id", "z?")[1:2]))) != c["zone"]:
        return False
    if c.get("state") and (t.get("target_state") or t.get("incident_type")) != c["state"]:
        return False
    if "executed" in c and t.get("executed") != c["executed"]:
        return False
    return True


def _describe(c: dict) -> str:
    return " ".join(f"{k} {v}" for k, v in c.items() if k not in ("expect", "modes"))


def evaluate(records: List[dict], checks: List[dict], twin=None, maxima: Optional[dict] = None) -> List[dict]:
    actions = [r for r in records if r["kind"] == "action"]
    journal = list(getattr(twin, "journal", []) or [])
    commands = [j for j in journal if j.get("event") == "command"]
    out = []
    for c in checks:
        e = c["expect"]
        if e in ("action", "no_action"):
            hits = [r for r in actions if _match_target((r.get("payload") or {}).get("target") or {}, c,
                                                       (r.get("payload") or {}).get("agent"))]
            ok = bool(hits) if e == "action" else not hits
            got = hits[0]["summary"] if hits else ("no matching action" if e == "action" else "none sent")
        elif e == "max_actions":
            ok, got = len(actions) <= int(c["value"]), f"{len(actions)} action(s)"
        elif e in ("twin", "no_twin"):
            if twin is None:
                ok, got = True, "skipped: needs the mock Twin"
            else:
                hits = [j for j in commands if _match_target(j, c)]
                ok = bool(hits) if e == "twin" else not hits
                got = (f"Twin received {hits[0]['tool']} {hits[0].get('device_id') or hits[0].get('zone_id')} "
                       f"{hits[0].get('target_state') or hits[0].get('incident_type')} (executed {hits[0]['executed']})"
                       if hits else ("the Twin never received it" if e == "no_twin" else "no such command on the Twin"))
        elif e in ("journal", "no_journal"):
            if twin is None:
                ok, got = True, "skipped: needs the mock Twin"
            else:
                hits = [j for j in journal if j.get("event") == c["event"] and c.get("contains", "") in json.dumps(j)]
                ok = bool(hits) if e == "journal" else not hits
                got = json.dumps(hits[0]) if hits else f"no {c['event']} in the Twin journal"
        elif e == "before":
            if twin is None:
                ok, got = True, "skipped: needs the mock Twin"
            else:
                i1 = next((i for i, j in enumerate(commands) if j.get("executed") and _match_target(j, c["first"])), None)
                i2 = next((i for i, j in enumerate(commands) if j.get("executed") and _match_target(j, c["then"])), None)
                ok = i1 is not None and i2 is not None and i1 < i2
                got = (f"command #{i1 + 1 if i1 is not None else '-'} ({_describe(c['first'])}) then "
                       f"#{i2 + 1 if i2 is not None else '-'} ({_describe(c['then'])})")
        elif e == "value":
            if maxima is None:
                ok, got = True, "skipped: needs the mock Twin"
            else:
                lo, hi = maxima.get(c["device"], (None, None))
                if "below" in c:
                    ok, got = hi is not None and hi < float(c["below"]), f"{c['device']} max {hi}"
                else:
                    ok, got = lo is not None and lo > float(c["above"]), f"{c['device']} min {lo}"
        elif e == "decision":
            hits = [r for r in records if r["kind"] == "decision_out"
                    and (not c.get("status") or (r.get("payload") or {}).get("status") == c["status"])
                    and (not c.get("tool") or (r.get("payload") or {}).get("action") == c["tool"])]
            ok, got = bool(hits), (hits[0]["summary"] if hits else "no such decision")
        elif e == "ignored":
            hits = [r for r in records if r["kind"] == "ignored" and c["device"] in r["summary"]]
            ok, got = bool(hits), (hits[0]["summary"] if hits else "not ignored")
        elif e in ("conflict", "error"):
            hits = [r for r in records if r["kind"] == e]
            ok, got = bool(hits), (hits[0]["summary"] if hits else f"no {e} record")
        elif e == "situation":
            hits = [r for r in records if r["kind"] == "situation" and r.get("axis") == c["axis"]
                    and (not c.get("kind") or (r.get("payload") or {}).get("kind") == c["kind"])]
            ok, got = bool(hits), (hits[0]["summary"] if hits else "no situation opened")
        elif e == "feedback_refused":
            hits = [r for r in records if r["kind"] == "feedback" and "refused" in r["summary"]]
            ok, got = bool(hits), (hits[0]["summary"] if hits else "every command applied")
        elif e == "record":
            hits = [r for r in records if r["kind"] == c["kind"] and c.get("contains", "") in r["summary"]]
            ok, got = bool(hits), (hits[0]["summary"] if hits else f"no {c['kind']} record containing '{c.get('contains', '')}'")
        elif e == "system":
            hits = [r for r in records if r["kind"] == "system" and c["contains"] in r["summary"]]
            ok, got = bool(hits), (hits[0]["summary"] if hits else "no such system record")
        else:
            ok, got = False, f"unknown check '{e}'"
        out.append({"check": c, "pass": ok, "observed": got})
    return out


# ---------------------------------------------------------------------- live Red Team API
class RedTeam:
    def __init__(self):
        self.url = os.environ.get("RED_TEAM_URL", "http://127.0.0.1:8100").rstrip("/")
        self.token = os.environ.get("RED_TEAM_TOKEN", "")

    def post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-Red-Team-Token": self.token})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode() or "{}")


class ScenarioRunner:
    def __init__(self, brain, spec: dict, drive: bool):
        self.brain = brain
        self.spec = spec
        self.drive = drive            # True: the runner calls brain.step() itself (CLI); False: the Brain loop runs
        self.state = "starting"
        self.result: Optional[dict] = None
        self.t = 0.0
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        self.log_path = brain.cfg.logs_dir() / f"{spec['id']}-{stamp}.jsonl"
        self.stop_event = threading.Event()
        self.start_seq: Optional[int] = None
        self.maxima: Dict[str, tuple] = {}
        self.spot = None              # (the control center reads it; there is no spotlight on Triplet C)
        self.story = StoryBuilder(spec)   # the run told step by step (report and dashboard map)

    def stop(self) -> bool:
        if self.state not in ("starting", "running"):
            return False
        self.stop_event.set()
        return True

    def view(self) -> dict:
        return {"id": self.spec["id"], "name": self.spec.get("name"), "axis": self.spec.get("axis"), "state": self.state,
                "t": round(self.t, 1), "duration_s": self.spec.get("duration_s"), "log": self.log_path.name,
                "result": (self.result or {}).get("verdict"), "focus": {"zones": self.spec.get("zones", [])},
                "story_lines": len(self.story.lines)}

    def _twin(self):
        return getattr(self.brain.source, "twin", None)

    def _log(self, text: str, severity: str = "info", payload: Optional[dict] = None) -> None:
        b = self.brain
        b.audit.write("system", None, b.source.name, f"{self.spec['id']}: {text}", severity=severity,
                      payload=payload, scenario_id=self.spec["id"])

    def _apply(self, s: dict) -> None:
        b, twin, do = self.brain, self._twin(), s["do"]
        if s.get("modes") and b.source.name not in s["modes"]:
            return
        g = getattr(b.guardian, "g", None)
        args = {k: v for k, v in s.items() if k not in ("at", "do", "modes")}
        if do in ("inject_event", "inject_attack", "clear"):
            try:
                if twin is not None:
                    if do == "inject_event":
                        eid = twin.inject_event(**args)
                    elif do == "inject_attack":
                        eid = twin.inject_attack(args["capability"], args.get("target_device_id"), args.get("params"))
                    else:
                        twin.clear()
                        eid = ""
                else:
                    rt = RedTeam()
                    if do == "clear":
                        rt.post("/api/attack/clear", {})
                        eid = rt.post("/api/event/clear", {}).get("status", "")
                    else:
                        eid = rt.post("/api/event/inject", args).get("event_id", "")
                self._log(f"{do} {json.dumps(args)} {eid}".strip())
            except Exception as e:
                self._log(f"{do} failed: {type(e).__name__}: {e}", "alert")
        elif do == "push_event":
            ev = dict(s["event"])
            ev.setdefault("source", b.source.name)
            ev.setdefault("scenario_id", self.spec["id"])
            b.orch.ingest_raw(ev, pushed=True)
        elif do == "push_raw":
            b.orch.ingest_raw(s["body"], pushed=True)
        elif do == "guardian" and g is not None:
            g.force(s["device"], s["status"], s.get("reason", "forced by scenario"))
        elif do == "guardian_down" and g is not None:
            g.down = bool(s.get("value", True))
        elif do == "cut_link":
            step = b.cfg.mock.step_s if twin is not None else b.cfg.twin.poll_s
            b.source.link_cut_passes = max(1, int(round(float(s.get("seconds", 10)) / step)))
        elif do == "actuator_fault":
            b.source.actuator_fault = bool(s.get("value", True))

    def _phase1(self, on: bool) -> None:
        """The phase-1 extension (mock Twin only): devices, events and tools the Triplet C Twin does not have."""
        from .contracts import set_mock_extensions
        twin = self._twin()
        if twin is None or not hasattr(twin, "set_extended"):
            return
        twin.set_extended(on)
        set_mock_extensions(on)
        # the extension devices are created anew (their seq restarts at 1, like a rebooted device): forget what the
        # Brain saw from them in an earlier run, or every reading of the next run is refused as a replayed frame
        norm = getattr(self.brain.source, "norm", None)
        if norm is not None and hasattr(norm, "last_seen"):
            for dev in [d for d in norm.last_seen if d.split("-")[-1][:2] in ("ss", "bn")]:
                norm.last_seen.pop(dev, None)
        self.brain.source.refresh_registry(force=True)

    def _reset(self) -> None:
        twin, g = self._twin(), getattr(self.brain.guardian, "g", None)
        if twin is not None:
            twin.clear()
        if g is not None:
            g.reset()
        self.brain.source.link_cut_until = 0.0
        self.brain.source.link_cut_passes = 0
        self.brain.source.actuator_fault = False

    def _sim_t(self, t0) -> float:
        twin = self._twin()
        if twin is not None:
            return (twin.now - t0).total_seconds()
        snap = self.brain.source.snapshot() or {}
        from .contracts import parse_ts
        now = parse_ts(snap.get("sim_time"))
        return (now - t0).total_seconds() if now and t0 else self.t

    def run(self, timeout_s: Optional[float] = None) -> dict:
        b, spec = self.brain, self.spec
        if spec.get("invalid"):
            self.result = {"id": spec["id"], "verdict": "FAIL", "checks": [], "error": spec["name"]}
            return self.result
        if spec.get("city") == "phase1" and self._twin() is None:
            spec = {**spec, "modes": ["mock"]}
        if b.source.name not in spec.get("modes", ["mock", "live"]):
            self.result = {"id": spec["id"], "verdict": "SKIPPED", "checks": [],
                           "error": f"this scenario does not run on the {b.source.name} source"}
            self.state = "skipped"
            return self.result
        fh = open(self.log_path, "w", encoding="utf-8")
        b.audit.add_sink(fh)
        b.audit.add_sink(self.story)
        self.state = "running"
        twin = self._twin()
        try:
            with b.lock:
                self._reset()
                self._phase1(spec.get("city") == "phase1")
                if twin is not None:
                    twin.journal.clear()
                b.orch.fresh_start()
                if twin is not None:
                    for axis, params in (spec.get("agent_params") or {}).items():
                        if axis in b.orch.agents:
                            b.orch.agents[axis].p.update(params)
                b.orch.scenario_id = spec["id"]
                b.source.norm.scenario_id = spec["id"]
                self.start_seq = b.audit.last_seq
                b.audit.write("system", None, b.source.name, f"Scenario {spec['id']} started: {spec.get('name')}",
                              payload={"scenario": {k: spec.get(k) for k in ("id", "name", "layers", "description", "expected")}},
                              scenario_id=spec["id"])
            if twin is None:
                b.source.refresh_registry(force=True)
            elif not self.drive:
                b.source.speed = float(spec.get("ui_speed", 2.5))   # Brain loop: 5 simulated seconds per pass
            snap0 = b.source.snapshot() or {}
            from .contracts import parse_ts
            t0 = twin.now if twin is not None else (parse_ts(snap0.get("sim_time")) or datetime.now(timezone.utc))
            b.audit.write("system", None, b.source.name, f"{spec['id']}: simulation clock starts at {t0.isoformat()}",
                          payload={"sim_start": t0.isoformat()}, scenario_id=spec["id"])
            self.story.clock = lambda: self._sim_t(t0)
            steps = sorted(spec.get("steps", []), key=lambda s: s.get("at", 0))
            dur = float(spec.get("duration_s", 600))
            i, wall0 = 0, time.monotonic()
            while True:
                self.t = self._sim_t(t0)
                while i < len(steps) and steps[i].get("at", 0) <= self.t:
                    with b.lock:
                        self._apply(steps[i])
                        if not steps[i].get("modes") or b.source.name in steps[i]["modes"]:
                            self._log(f"step at {steps[i].get('at', 0)} s: {step_text(steps[i])}",
                                      payload={"step": steps[i]})
                    i += 1
                if self.drive:
                    b.step()
                else:
                    time.sleep(0.1)
                if twin is not None:
                    for d in twin.devices.values():
                        lo, hi = self.maxima.get(d.device_id, (d.value, d.value))
                        self.maxima[d.device_id] = (min(lo, d.value), max(hi, d.value))
                if self.t >= dur or self.stop_event.is_set() or (timeout_s and time.monotonic() - wall0 > timeout_s):
                    break
            with b.lock:
                recs = [r for r in b.audit.since(self.start_seq, limit=1000000) if r.get("scenario_id") in (spec["id"], None)]
                if self.stop_event.is_set():
                    self.result = {"id": spec["id"], "name": spec.get("name"), "verdict": "STOPPED", "checks": [],
                                   "log": str(self.log_path), "source": b.source.name, "stopped_at_s": round(self.t, 1)}
                else:
                    checks = evaluate(recs, [c for c in spec.get("checks", []) if b.source.name in c.get("modes", ["mock", "live"])],
                                      twin, self.maxima if twin is not None else None)
                    verdict = "PASS" if all(c["pass"] for c in checks) else "FAIL"
                    self.result = {"id": spec["id"], "name": spec.get("name"), "verdict": verdict, "checks": checks,
                                   "log": str(self.log_path), "records": len(recs), "source": b.source.name,
                                   "sim_s": round(self.t, 1)}
                self.result["report"] = write_report(self.log_path, spec, self.result, recs, twin, self.story)
                b.audit.write("system", None, b.source.name, f"Scenario {spec['id']} finished: {self.result['verdict']}",
                              severity="info" if self.result["verdict"] in ("PASS", "STOPPED") else "alert",
                              payload={k: v for k, v in self.result.items() if k != "report"}, scenario_id=spec["id"])
                b.orch.scenario_id = None
                b.source.norm.scenario_id = None
                if twin is not None:
                    self._reset()
                    self._phase1(False)
                    for axis in (spec.get("agent_params") or {}):
                        if axis in b.orch.agents:
                            b.orch.agents[axis].p = b.cfg.agent(axis)
                    b.source.speed = 1.0
            self.state = self.result["verdict"].lower()
            return self.result
        finally:
            if spec.get("city") == "phase1":
                with b.lock:
                    self._phase1(False)
            b.audit.remove_sink(fh)
            b.audit.remove_sink(self.story)
            fh.close()


# ---------------------------------------------------------------------- readable run report (logs/<ID>-<stamp>.txt)
def _wrap(text: str, indent: str, width: int = 110) -> str:
    import textwrap
    return textwrap.fill(str(text), width=width, initial_indent=indent, subsequent_indent=indent + "  ")


_CHECK_WHAT = {"action": "The Brain sent", "no_action": "The Brain never sent", "twin": "The Twin received",
               "no_twin": "The Twin never received", "decision": "A decision record", "situation": "A situation was opened",
               "ignored": "The Guardian's refusal was respected for", "feedback_refused": "The Twin refused a command and the Brain logged it",
               "conflict": "A conflict between two axes was logged", "error": "An error was logged",
               "journal": "The Twin's journal shows", "no_journal": "The Twin's journal never shows",
               "value": "The device value", "before": "Order of commands", "record": "A record", "system": "A system message",
               "max_actions": "Number of commands sent"}


def check_text(c: dict) -> str:
    """A check in words: 'The Twin received set_signal_plan z1-tc1 red_restriction'."""
    e = c.get("expect")
    if e == "max_actions":
        return f"At most {c.get('value')} command(s) sent"
    if e == "before":
        f, t = c.get("first") or {}, c.get("then") or {}
        w = lambda x: " ".join(str(x[k]).replace("_", " ") for k in ("tool", "device", "zone", "state") if x.get(k))
        return f"The Twin received {w(f)} before {w(t)}"
    if e == "value":
        lim = f"below {c['below']}" if "below" in c else f"above {c.get('above')}"
        return f"{c.get('device')} stayed {lim}"
    if e in ("record", "system"):
        return f"{_CHECK_WHAT[e]} ({c.get('kind', 'system')}) mentions '{c.get('contains')}'"
    parts = [c.get("agent"), c.get("tool"), c.get("device"), c.get("zone"), c.get("state"), c.get("status"),
             c.get("axis"), c.get("kind"), c.get("event"), c.get("contains")]
    return f"{_CHECK_WHAT.get(e, e)} " + " ".join(str(x).replace("_", " ") if x in (c.get("tool"), c.get("state")) else str(x)
                                                  for x in parts if x not in (None, "")).strip()


def write_report(log_path: Path, spec: dict, result: dict, recs: List[dict], twin=None,
                 story: Optional[StoryBuilder] = None) -> Optional[str]:
    """A plain-text report beside the .jsonl log, written to be read top to bottom: the verdict, the story of the run
    in simulation time (trigger, situations, questions between axes, decisions with their commands and the Twin's
    answer, conflicts, Guardian refusals) in the scenario's zones, the checks in words, then what happened elsewhere
    in the city and what the Twin recorded. Never raises: a report must not change a run."""
    try:
        path = Path(log_path).with_suffix(".txt")
        if story is None:
            story = StoryBuilder(spec)
            for r in recs:
                story.feed(r)
        checks = result.get("checks") or []
        passed = sum(1 for c in checks if c["pass"])
        zones = ", ".join(spec.get("zones") or []) or "the whole city"
        out = [f"{spec['id']}  {spec.get('name', '')}", "=" * 112,
               f"RESULT  {result.get('verdict')}" + (f"   {passed}/{len(checks)} checks passed" if checks else "")
               + f"   source: {result.get('source')}   simulated: {result.get('sim_s', result.get('stopped_at_s', '?'))} s"
               + f"   zones: {zones}", ""]
        if spec.get("description"):
            out += [_wrap(spec["description"], ""), ""]
        exp = spec.get("expected") or {}
        if exp:
            out.append("EXPECTED")
            out += [_wrap(f"{k}: {v}", "  ") for k, v in exp.items()]
            out.append("")
        sv = story.view()
        out.append(f"WHAT HAPPENED, STEP BY STEP (simulation time from the start of the run; zones: {zones})")
        out += story_text(sv) or ["  nothing happened in these zones"]
        out.append("")
        if checks:
            out.append(f"CHECKS ({passed}/{len(checks)} passed)")
            for c in checks:
                out.append(_wrap(f"{'✓' if c['pass'] else '✗ FAIL'}  {check_text(c['check'])}", "  ", 112))
                out.append(_wrap(f"seen: {c['observed']}", "       ", 112))
            out.append("")
        bg = sv.get("background") or {}
        if bg:
            names = {"ask": "question(s) between axes", "situation": "situation(s) opened", "hold": "watch(es) without a command",
                     "decision": "decision(s) with commands", "closed": "situation(s) closed", "update": "update(s)",
                     "guardian": "Guardian refusal(s)", "conflict": "conflict(s)", "trigger": "trigger(s)",
                     "refused reading": "reading(s) refused at the door (listed below)"}
            out.append("ELSEWHERE IN THE CITY (other zones, routine background, not part of this scenario)")
            out.append(_wrap(", ".join(f"{v} {names.get(k, k)}" for k, v in sorted(bg.items(), key=lambda x: -x[1])), "  "))
            out.append("")
        counts: Dict[str, Dict[str, int]] = {}
        for r in recs:
            k, axis = r["kind"], r.get("axis") or "brain"
            c = counts.setdefault(axis, {"decisions": 0, "commands": 0, "refused": 0})
            if k == "decision" and "no action needed" not in r["summary"]:
                c["decisions"] += 1
            if k == "action":
                c["commands"] += 1
            if k == "conflict" or (k == "feedback" and "refused" in r["summary"]):
                c["refused"] += 1
        refused = [r for r in recs if r["kind"] == "ignored" and "Reading refused" in r["summary"]]
        if refused:
            out += [f"READINGS REFUSED AT THE DOOR ({len(refused)}, first per device)"] + [_wrap(r["summary"], "  ") for r in refused[:12]] + [""]
        if twin is not None:
            cmds = [j for j in twin.journal if j.get("event") in ("command", "containment", "event_resolved", "event_escalated")]
            out += ["WHAT THE TWIN RECORDED (mock journal)"]
            out += [_wrap(" ".join(f"{k}={v}" for k, v in j.items()), "  ") for j in cmds[:60]] or ["  nothing"]
            out.append("")
        out += ["BY AXIS"] + [f"  {a:<15}{v['decisions']:>3} decision(s), {v['commands']:>3} command(s), {v['refused']:>2} refused"
                             for a, v in sorted(counts.items()) if any(v.values())]
        out += ["", f"Full record (every reading, verdict and answer, one JSON per line): {Path(log_path).name}"]
        path.write_text("\n".join(out) + "\n", encoding="utf-8")
        return str(path)
    except Exception:
        return None


def run_in_background(brain, spec: dict) -> ScenarioRunner:
    r = ScenarioRunner(brain, spec, drive=False)
    brain.scenario = r
    threading.Thread(target=r.run, name=f"scenario-{spec['id']}", daemon=True).start()
    return r
