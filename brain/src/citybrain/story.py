"""
The story of a scenario run: what the scenario did to the city and what the Brain did about it, in simulation time,
one line per step a person can follow (trigger, situation, question between axes, decision with its commands and the
Twin's answer, conflict, Guardian refusal). Lines outside the scenario's zones are counted as background instead.

The same story feeds the readable report (logs/<ID>-<stamp>.txt) and the control center's map (/v1/scenario/story),
so the dashboard and the log tell it the same way.

StoryBuilder is an audit sink (it has write(line)): the scenario runner adds it beside the .jsonl file, so the story
grows while the run plays. It never raises.
"""
from __future__ import annotations

import json
import re
import textwrap
from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional

_DEV_RE = re.compile(r"\bz([1-6])-[a-z]{2}[0-9]{1,2}\b")
_ZONE_RE = re.compile(r"\bzone-([1-6])\b")


def _ts(v) -> Optional[datetime]:
    if not v or not isinstance(v, str):
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


def _nice(s) -> str:
    return str(s or "").replace("_", " ")


def step_text(step: dict) -> str:
    """One scenario step, as a sentence."""
    do = step.get("do")
    if do == "inject_event":
        where = step.get("zone_id") or ""
        if step.get("device_id"):
            where += f" at {step['device_id']}"
        extra = []
        if step.get("intensity") is not None:
            extra.append(f"intensity {step['intensity']:g}")
        if step.get("duration_s"):
            extra.append(f"for {step['duration_s']:g} s")
        return f"{_nice(step.get('type'))} in {where}" + (f" ({', '.join(extra)})" if extra else "")
    if do == "inject_attack":
        return f"attack '{_nice(step.get('capability'))}'" + (f" on {step['target_device_id']}" if step.get("target_device_id") else "")
    if do == "clear":
        return "every event and attack cleared"
    if do == "guardian":
        return f"the Guardian marks {step.get('device')} {step.get('status')}: {step.get('reason', '')}".rstrip(": ")
    if do == "guardian_down":
        return "the Guardian stops answering" if step.get("value", True) else "the Guardian answers again"
    if do == "cut_link":
        return f"the Brain's link to the Twin is cut for {step.get('seconds', 10)} s"
    if do == "actuator_fault":
        return "every command fails on the actuator channel" if step.get("value", True) else "the actuator channel works again"
    if do == "push_event":
        ev = step.get("event") or {}
        return f"a partner pushes an event ({ev.get('type', '?')}" + (f", {ev.get('origin', {}).get('device_id')}" if isinstance(ev.get("origin"), dict) else "") + ")"
    if do == "push_raw":
        return "a partner pushes a malformed message"
    return _nice(do)


def step_where(step: dict) -> tuple:
    dev = step.get("device_id") or step.get("target_device_id") or step.get("device")
    zone = step.get("zone_id")
    if not zone and dev:
        m = _DEV_RE.search(str(dev))
        zone = f"zone-{m.group(1)}" if m else None
    return zone, dev


class StoryBuilder:
    def __init__(self, spec: dict):
        self.spec = spec
        self.focus = list(spec.get("zones") or [])
        self.t0: Optional[datetime] = None
        self.now: Optional[datetime] = None
        self.lines: List[dict] = []
        self.background: Counter = Counter()
        self._trace: Dict[str, dict] = {}
        self._a2a: Dict[str, dict] = {}
        self._holds: set = set()
        self.clock = None             # the runner's simulation clock (seconds since the start), when it runs live

    # an audit sink
    def write(self, line: str) -> None:
        try:
            self.feed(json.loads(line))
        except Exception:
            pass

    def flush(self) -> None:
        pass

    # ------------------------------------------------------------------ helpers
    def _t(self) -> Optional[float]:
        if self.clock is not None:
            try:
                return max(0.0, round(float(self.clock()), 1))
            except Exception:
                pass
        if self.t0 and self.now:
            return max(0.0, round((self.now - self.t0).total_seconds(), 1))
        return None

    def _in_focus(self, zone: Optional[str]) -> bool:
        return not self.focus or zone is None or zone in self.focus

    def _add(self, kind: str, text: str, zone=None, device=None, axis=None, **kw) -> Optional[dict]:
        if not self._in_focus(zone):
            self.background[kind] += 1
            return None
        line = {"t": self._t(), "kind": kind, "text": text, "zone": zone, "device": device,
                "axis": axis, **kw}
        self.lines.append(line)
        return line

    @staticmethod
    def _zone_of(p: dict, summary: str = "") -> Optional[str]:
        for cand in ((p.get("location") or {}).get("zone"), p.get("zone"), p.get("zone_id"),
                     ((p.get("event") or {}).get("location") or {}).get("zone"),
                     ((p.get("input") or {}) if isinstance(p.get("input"), dict) else {}).get("zone"),
                     ((p.get("action") or {}).get("location") or {}).get("zone")):
            if cand:
                return cand
        m = _DEV_RE.search(summary) or _ZONE_RE.search(summary)
        return f"zone-{m.group(1)}" if m else None

    # ------------------------------------------------------------------ one audit record
    def feed(self, r: dict) -> None:
        k, p, s = r.get("kind"), r.get("payload") or {}, r.get("summary") or ""
        sim = (_ts((p.get("event") or {}).get("ts")) if k in ("event", "feedback") and isinstance(p.get("event"), dict) else None) \
            or _ts(p.get("sim_ts")) or (_ts(p.get("ts")) if k in ("verdict", "decision_out") else None) \
            or (_ts((p.get("action") or {}).get("sim_ts")) if k == "conflict" else None)
        if k == "system" and p.get("sim_start"):
            self.t0 = self.now = _ts(p["sim_start"])
            return
        if k == "system" and p.get("sim_now"):
            sim = _ts(p["sim_now"])
        if sim and (self.now is None or sim > self.now):
            self.now = sim
        if self.t0 is None and self.now is not None:
            self.t0 = self.now

        if k == "system":
            step = p.get("step")
            if step:
                zone, dev = step_where(step)
                line = self._add("trigger", step_text(step), zone, dev, at=step.get("at"))
                if line is not None and step.get("at") is not None:
                    line["t"] = float(step["at"])
                return
            if s.startswith("Scenario ") or ": inject_" in s or ": clear" in s:
                return
            self._add("system", s, None, None)
            return
        if k == "situation":
            title, zone = p.get("title") or s, p.get("zone") or self._zone_of(p, s)
            if p.get("kind") in ("wave",) and not s.startswith("Opened"):
                return
            if s.startswith("Opened"):
                self._add("situation", f"{title} ({p.get('severity')})", zone, None, r.get("axis"), why=p.get("reason"), state="opened")
            elif s.startswith("Closed"):
                self._add("closed", f"{title} is over", zone, None, r.get("axis"), state="closed")
            else:
                self._add("update", f"{title}: now {p.get('status')}, {p.get('severity')}", zone, None, r.get("axis"), state=p.get("status"))
            return
        if k == "decision":
            m = re.match(r"\[(\w+)\] (.*?): (.*?)(?: -> (.*))?$", s)
            title, why, out = (m.group(2), m.group(3), m.group(4)) if m else (s, None, None)
            zone = self._zone_of(p, s) or self._zone_of({}, title)
            if out and "no action needed" in out:
                key = p.get("situation") or title
                if key in self._holds:
                    return
                self._holds.add(key)
                prev = next((x for x in reversed(self.lines[-3:]) if x.get("axis") == r.get("axis")), None)
                if prev is not None and prev["kind"] == "situation" and prev["text"].startswith(title):
                    prev["kind"], prev["text"] = "hold", f"{title}: watching, no command"
                    return
                self._add("hold", f"{title}: watching, no command", zone, None, r.get("axis"), why=why)
                return
            prev = next((x for x in reversed(self.lines[-4:]) if x.get("axis") == r.get("axis")), None)
            if prev is not None and prev["kind"] in ("situation", "closed") and prev["text"].startswith(title) and "commands" not in prev:
                line = prev                       # the decision that goes with the situation just opened or closed
                if prev["kind"] == "situation":
                    prev["kind"], prev["text"] = "decision", f"{title}: new {p.get('severity') or prev['text'].rsplit('(', 1)[-1].rstrip(')')} situation"
                prev["why"] = why or prev.get("why")
                prev["commands"] = []
            elif not self._in_focus(zone):
                self.background["decision"] += 1
                return
            else:
                line = self._add("decision", title, zone, None, r.get("axis"), why=why, commands=[])
            if line is not None and r.get("trace_id"):
                self._trace[(r["trace_id"], r.get("axis"))] = line
            return
        if k == "action":
            t = p.get("target") or {}
            zone = (p.get("location") or {}).get("zone") or t.get("zone_id") or self._zone_of({}, str(t.get("device_id")))
            line = self._trace.get((r.get("trace_id"), r.get("axis")))
            if line is None:
                line = self._add("decision", f"[{p.get('agent')}] {_nice(p.get('action_type'))}", zone, None, r.get("axis"),
                                 why=(p.get("reason") or ""), commands=[])
                if line is None:
                    return
                self._trace[(r.get("trace_id"), r.get("axis"))] = line
            if t.get("tool") == "dispatch":
                what = f"dispatch {_nice(t.get('incident_type'))} to {t.get('zone_id')}"
            else:
                what = f"{t.get('device_id')} → {_nice(t.get('target_state'))}"
            line["commands"].append({"text": what, "tool": t.get("tool"), "device": t.get("device_id"), "zone": t.get("zone_id") or zone,
                                     "state": t.get("target_state") or t.get("incident_type"), "twin": "sent", "action_id": p.get("action_id")})
            if not line.get("device") and t.get("device_id"):
                line["device"] = t.get("device_id")
            if not line.get("zone"):
                line["zone"] = zone
            return
        if k in ("feedback", "decision_out"):
            line = self._trace.get((r.get("trace_id"), r.get("axis") or p.get("agent")))
            if not line:
                return
            if k == "feedback":
                st = (p.get("state") or {})
                aid, ok = st.get("action_id"), st.get("ok")
                for c in line.get("commands", []):
                    if c.get("action_id") == aid or (aid is None and c["twin"] == "sent"):
                        err = st.get("error")
                        err = err.get("message") or err.get("code") if isinstance(err, dict) else err
                        c["twin"] = "done" if ok else f"refused: {err or ''}".strip().rstrip(":")
                        break
            else:
                status = p.get("status")
                if status in ("held", "refused"):
                    for c in line.get("commands", []):
                        if c["twin"] == "sent" and p.get("target") in (c.get("device"), c.get("zone")):
                            c["twin"] = f"{status}: {p.get('reason') or ''}".strip().rstrip(":")
                            break
            return
        if k == "conflict":
            a = p.get("action") or {}
            t = a.get("target") or {}
            zone = self._zone_of(a, s)
            m = re.search(r"conflict: (.*?); rule: (.*)$", s)
            self._add("conflict", f"{a.get('agent', r.get('axis'))} wanted {t.get('device_id') or t.get('zone_id')} → {_nice(t.get('target_state') or t.get('incident_type'))}: not sent",
                      zone, t.get("device_id"), r.get("axis"), why=(m.group(1) if m else s), rule=(m.group(2) if m else None))
            return
        if k == "a2a":
            tid, state = p.get("task_id"), p.get("state")
            zone = ((p.get("input") or {}) if isinstance(p.get("input"), dict) else {}).get("zone") or self._zone_of(p, s)
            if state == "submitted":
                line = self._add("ask", f"{p.get('from_agent')} asks {p.get('to_agent')}: {_nice(p.get('skill'))}" + (f" ({zone})" if zone else ""),
                                 zone, None, p.get("from_agent"), why=p.get("reason"), answer=None)
                if line is not None and tid:
                    self._a2a[tid] = line
            elif state in ("completed", "rejected", "failed", "canceled") and tid in self._a2a:
                note = re.sub(r": \{.*\}$", "", str(p.get("note") or ""))
                line = self._a2a.pop(tid)
                line["answer"] = f"{state}: {note}".strip().rstrip(":")
                same = next((x for x in self.lines if x is not line and x["kind"] == "ask" and x["text"] == line["text"]
                             and x.get("answer") == line["answer"]), None)
                if same is not None:          # the same question with the same answer: one line, counted
                    same["repeat"] = same.get("repeat", 1) + 1
                    same["t_last"] = line["t"]
                    self.lines.remove(line)
            return
        if k == "ignored":
            if s.startswith("Unrouted"):
                return
            if s.startswith("Reading refused"):          # malformed or replayed frames: counted, listed in the report
                self.background["refused reading"] += 1
                return
            dev = p.get("device")
            zone = self._zone_of({}, str(dev))
            self._add("guardian", f"Guardian: {dev} {p.get('status')}, its data is not used", zone, dev, r.get("axis"), why=p.get("reason"))
            return
        if k == "error":
            self._add("error", s, self._zone_of(p, s), None, r.get("axis"))

    # ------------------------------------------------------------------ views
    def view(self, last: int = 0) -> dict:
        lines = sorted(self.lines, key=lambda x: x["t"] if x.get("t") is not None else -1)
        lines = [{**x, "n": i + 1} for i, x in enumerate(lines)]
        lines = lines[-last:] if last else lines
        return {"id": self.spec.get("id"), "name": self.spec.get("name"), "zones": self.focus, "t": self._t(),
                "lines": lines, "count": len(self.lines), "background": dict(self.background)}


KIND_LABEL = {"trigger": "TRIGGER", "situation": "SITUATION", "update": "UPDATE", "closed": "OVER", "hold": "WATCHING",
              "decision": "DECISION", "conflict": "CONFLICT", "ask": "ASKS", "guardian": "GUARDIAN", "system": "SYSTEM",
              "error": "ERROR"}


def story_text(story: dict, width: int = 112) -> List[str]:
    """The story as aligned text lines: '  t= 312 s  DECISION   ...' with why / commands / answers indented below."""
    out: List[str] = []
    pad = " " * 23

    def wrap(text, first, rest=None):
        return textwrap.wrap(str(text), width=width, initial_indent=first, subsequent_indent=rest or first + "  ") or [first]

    for ln in story.get("lines", []):
        t = ln.get("t")
        head = f"  {('t=' + format(t, '6.0f') + ' s') if t is not None else '      -   '}  {KIND_LABEL.get(ln['kind'], ln['kind'].upper()):<10} "
        axis = f"[{ln['axis']}] " if ln.get("axis") and ln["kind"] in ("decision", "situation", "hold", "conflict") else ""
        out += wrap(axis + ln["text"], head, pad)
        if ln.get("why"):
            out += wrap(f"why: {ln['why']}", pad)
        if ln.get("rule"):
            out += wrap(f"rule: {ln['rule']}", pad)
        for c in ln.get("commands") or []:
            out += wrap(f"→ {c['text']:<42} Twin: {c['twin']}", pad)
        if ln["kind"] == "ask":
            out += wrap(f"answer: {ln.get('answer') or 'no answer yet'}", pad)
            if ln.get("repeat"):
                out += wrap(f"asked {ln['repeat']} times in all, the last at t={ln.get('t_last', 0):.0f} s, same answer", pad)
    return out
