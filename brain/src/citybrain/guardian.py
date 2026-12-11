"""
GuardianSource: where trust verdicts come from.

    MockGuardianSource   brain/mocks/guardian_standin.MockGuardian, in-process, next to the mock Twin
    HttpGuardianSource   a real Guardian: POST <url><verdict_path> with the event, answer = a Verdict (brain/INTERFACE.md)
    OffGuardianSource    no Guardian: every event gets no verdict and the 'on_missing' policy applies
    KafkaGuardianSource  the Triplet C Guardian's verdicts on the shared Kafka broker (guardian.verdicts)

A real Guardian can also push verdicts to POST /v1/verdicts at any time (they are cached per device).
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Dict, Optional

from pydantic import ValidationError

from .config import Config
from .contracts import DEVICE_ID_RE, Event, Verdict, explain_validation, new_id, parse_ts, utc_now

VERDICT_STATUS = {"trusted": "trusted", "degraded": "suspect", "untrusted": "untrusted"}


def verdict_from_wire(v: dict, valid_s: float) -> Verdict:
    """One guardian.verdicts message (Triplet C INTEGRATION.md section 2) -> Verdict. ValueError if it is not one."""
    dev = str(v.get("device_id", ""))
    status = VERDICT_STATUS.get(str(v.get("verdict", "")).lower())
    if not DEVICE_ID_RE.match(dev):
        raise ValueError(f"verdict for unknown device '{dev}'")
    if status is None:
        raise ValueError(f"{dev}: verdict '{v.get('verdict')}' is not trusted, degraded or untrusted")
    try:
        score = float(v.get("score", 1.0 if status == "trusted" else 0.0))
    except (TypeError, ValueError):
        raise ValueError(f"{dev}: score '{v.get('score')}' is not a number")
    reason = str(v.get("reason") or "")[:400] or (None if status == "trusted" else f"Guardian: {v.get('verdict')}")
    return Verdict(source="live", device_id=dev, status=status, confidence=max(0.0, min(1.0, score)), reason=reason,
                   ts=parse_ts(v.get("ts")) or utc_now(), valid_for_s=valid_s,
                   event_id=str(v.get("reading_id") or "")[:64] or None,
                   verdict_id=str(v.get("verdict_id") or new_id("vd"))[:64])


class GuardianSource:
    mode = "?"

    def __init__(self) -> None:
        self.pushed: Dict[str, Verdict] = {}          # device -> latest pushed verdict
        self.last_error: Optional[str] = None
        self.available = True

    def verdict(self, ev: Event, pushed: bool = False) -> Optional[Verdict]:
        tw = ev.twin_status
        if tw in ("isolated", "quarantined"):           # the Twin itself says the device is contained
            return Verdict(source=ev.source, device_id=ev.origin.device_id, event_id=ev.event_id, confidence=1.0,
                           status="untrusted" if tw == "isolated" else "quarantined", ts=ev.ts,
                           containment="isolate" if tw == "isolated" else "quarantine",
                           reason=f"the Twin reports {ev.origin.device_id} {tw} (contained by the Guardian)")
        if tw == "rolled_back":                         # the Guardian flagged this reading as falsified
            return Verdict(source=ev.source, device_id=ev.origin.device_id, event_id=ev.event_id, confidence=1.0,
                           status="untrusted", ts=ev.ts, containment="rollback",
                           reason=f"the Twin reports reading {ev.reading_id} of {ev.origin.device_id} rolled back (falsified)")
        if tw == "modelled":                            # an estimate, not a measurement: reversible actions only
            return Verdict(source=ev.source, device_id=ev.origin.device_id, event_id=ev.event_id, confidence=0.5,
                           status="suspect", ts=ev.ts,
                           reason=f"the Twin reports {ev.origin.device_id} modelled (estimated, not measured)")
        cached = self.pushed.get(ev.origin.device_id)
        if cached is not None:
            age = (ev.ts - cached.ts).total_seconds()
            if age <= cached.valid_for_s:
                return cached
            self.pushed.pop(ev.origin.device_id, None)
        return self._ask(ev, pushed)

    def _ask(self, ev: Event, pushed: bool) -> Optional[Verdict]:
        return None

    def push(self, v: Verdict) -> None:
        self.pushed[v.device_id] = v

    def is_quarantined(self, device: str) -> Optional[str]:
        v = self.pushed.get(device)
        return v.reason if v is not None and v.status == "quarantined" else None

    def close(self) -> None:
        pass

    def status(self) -> dict:
        return {"mode": self.mode, "available": self.available, "last_error": self.last_error,
                "quarantined": {d: v.reason for d, v in self.pushed.items() if v.status == "quarantined"}}


class MockGuardianSource(GuardianSource):
    mode = "mock"

    def __init__(self, source):
        super().__init__()
        from mocks.guardian_standin import MockGuardian
        self.g = MockGuardian(source.name, getattr(source, "twin", None))

    def _ask(self, ev: Event, pushed: bool) -> Optional[Verdict]:
        v = self.g.judge(ev, pushed=pushed)
        self.available = not self.g.down
        self.last_error = "mock Guardian down (scenario)" if self.g.down else None
        return v

    def is_quarantined(self, device: str) -> Optional[str]:
        return self.g.quarantined.get(device) or super().is_quarantined(device)

    def status(self) -> dict:
        s = super().status()
        s["quarantined"] = {**s["quarantined"], **self.g.quarantined}
        s["available"] = not self.g.down
        return s


class HttpGuardianSource(GuardianSource):
    mode = "http"

    def __init__(self, cfg: Config):
        super().__init__()
        self.url = cfg.guardian.url.rstrip("/") + cfg.guardian.verdict_path
        self.timeout = cfg.guardian.timeout_s
        self.token = os.environ.get(cfg.guardian.token_env, "")
        self._retry_at = 0.0

    def _ask(self, ev: Event, pushed: bool) -> Optional[Verdict]:
        if time.monotonic() < self._retry_at:
            return None
        body = json.dumps({"event": ev.dump()}).encode()
        req = urllib.request.Request(self.url, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              **({"Authorization": f"Bearer {self.token}"} if self.token else {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.loads(r.read().decode() or "{}")
            v = Verdict(**data)
            self.available, self.last_error = True, None
            return v
        except ValidationError as e:
            self.last_error = "Guardian answer is not a valid verdict: " + explain_validation(e, "verdict")
        except (urllib.error.URLError, OSError, ValueError) as e:
            self.available = False
            self.last_error = f"Guardian unreachable at {self.url}: {e}"
            self._retry_at = time.monotonic() + 5.0
        return None


class OffGuardianSource(GuardianSource):
    mode = "off"

    def _ask(self, ev: Event, pushed: bool) -> Optional[Verdict]:
        self.available = False
        return None


class KafkaGuardianSource(GuardianSource):
    """The Triplet C Guardian on the shared Kafka broker: its verdicts arrive on guardian.verdicts, one per judged
    reading, and are kept per device for kafka.verdict_valid_s (simulation seconds).
    The Guardian judges after the reading, so a reading with no verdict yet follows guardian.on_missing."""

    mode = "kafka"

    def __init__(self, cfg: Config, consumer=None):
        import threading
        from .kafka_io import ConsumerThread, make_consumer
        super().__init__()
        self.k = cfg.kafka
        self._lock = threading.Lock()
        self.by_tc: Dict[str, Verdict] = {}
        self.rejected: list = []
        consumer = consumer or make_consumer(self.k, cfg.project_root(), "verdicts", [self.k.topics.verdicts])
        self.thread = ConsumerThread(consumer, self._on_message, "verdicts").start()

    def _on_message(self, topic: str, data: dict) -> None:
        try:
            v = verdict_from_wire(data, self.k.verdict_valid_s)
        except (ValueError, ValidationError) as e:
            self.rejected = (self.rejected + [str(e)[:200]])[-20:]
            return
        with self._lock:
            self.by_tc[v.device_id] = v

    def verdict(self, ev: Event, pushed: bool = False) -> Optional[Verdict]:
        first = super().verdict(ev, pushed)             # Twin-side containment, then verdicts pushed over HTTP
        if first is not None:
            return first
        with self._lock:
            v = self.by_tc.get(ev.origin.device_id)
        if v is None or (ev.ts - v.ts).total_seconds() > v.valid_for_s:
            return None
        return v

    def _ask(self, ev: Event, pushed: bool) -> Optional[Verdict]:
        return None

    def status(self) -> dict:
        s = super().status()
        t = self.thread.status()
        silent = t["silent_for_s"]
        self.available = t["alive"] and silent is not None and silent < self.k.stale_after_s
        self.last_error = t["last_error"] or (None if self.available else
                                              f"no verdict on {self.k.topics.verdicts} "
                                              + (f"for {silent:.0f} s" if silent is not None else "yet"))
        with self._lock:
            q = {d: v.reason for d, v in self.by_tc.items() if v.status in ("untrusted", "quarantined")}
        s.update({"available": self.available, "last_error": self.last_error, "consumer": t,
                  "untrusted_devices": q, "rejected_messages": self.rejected[-5:]})
        return s

    def close(self) -> None:
        self.thread.close()


def make_guardian(cfg: Config, source) -> GuardianSource:
    if cfg.guardian.mode == "mock":
        return MockGuardianSource(source)
    if cfg.guardian.mode == "http":
        return HttpGuardianSource(cfg)
    if cfg.guardian.mode == "kafka":
        return KafkaGuardianSource(cfg)
    return OffGuardianSource()
