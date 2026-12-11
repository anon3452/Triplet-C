"""
Axis engines as advisors (optional). The four agents decide; an engine only gives a second opinion, and the Brain
works the same without it. Nothing here ever commands the Twin.

    energy     GET {energy_url}/triplet-c/advice?zone=zone-N   -> {load_mw, forecast_mw, horizon_s, p_overload, recommend, reason}
    emergency  GET {emergency_url}/triplet-c/flood?zone=zone-N -> {risk_index, level, drivers, reason}
    pollution  GET {pollution_url}/triplet-c/air?zone=zone-N   -> {aqi, risk, level, reason}

With engines.push_readings, the trusted readings each engine needs are forwarded to it once per Brain pass
(POST {url}/triplet-c/readings, a list of Triplet C reading objects): power loads to energy, water levels to
emergency, AQI to pollution. Answers are cached for one second; an engine that does not answer is skipped for 10 s.
"""
from __future__ import annotations

import json
import time
import urllib.request
from typing import Dict, List, Optional

from .contracts import Event

FEEDS = {"energy": "power_load", "emergency": "water_level", "pollution": "air_quality"}
PATHS = {"energy": "/triplet-c/advice", "emergency": "/triplet-c/flood", "pollution": "/triplet-c/air"}


class EngineAdvisors:
    def __init__(self, cfg):
        e = cfg.engines
        self.urls = {k: (u or "").rstrip("/") for k, u in
                     (("energy", e.energy_url), ("emergency", e.emergency_url), ("pollution", e.pollution_url)) if u}
        self.timeout = e.timeout_s
        self.push = e.push_readings
        self.cache: Dict[tuple, tuple] = {}
        self.down_until: Dict[str, float] = {}
        self.pending: Dict[str, List[dict]] = {k: [] for k in self.urls}
        self.errors: Dict[str, str] = {}

    def _get(self, engine: str, zone: str) -> Optional[dict]:
        url = self.urls.get(engine)
        if not url or time.monotonic() < self.down_until.get(engine, 0):
            return None
        key, now = (engine, zone), time.monotonic()
        hit = self.cache.get(key)
        if hit and now - hit[0] < 1.0:
            return hit[1]
        try:
            with urllib.request.urlopen(f"{url}{PATHS[engine]}?zone={zone}", timeout=self.timeout) as r:
                data = json.loads(r.read().decode() or "{}")
            self.cache[key] = (now, data)
            self.errors.pop(engine, None)
            return data
        except (OSError, ValueError) as e:
            self.down_until[engine] = now + 10
            self.errors[engine] = f"{type(e).__name__}: {e}"
            return None

    def energy(self, zone: str) -> Optional[dict]:
        return self._get("energy", zone)

    def flood(self, zone: str) -> Optional[dict]:
        return self._get("emergency", zone)

    def air(self, zone: str) -> Optional[dict]:
        return self._get("pollution", zone)

    def observe(self, ev: Event) -> None:
        """A trusted reading: queue it for the engine that uses this device type."""
        if not self.push or ev.type != "reading":
            return
        for engine, fam in FEEDS.items():
            if engine in self.pending and ev.origin.family == fam:
                self.pending[engine].append({"reading_id": ev.reading_id, "device_id": ev.origin.device_id,
                                             "device_type": fam, "ts": ev.ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "seq": ev.seq,
                                             "value": ev.value(), "unit": next(iter(ev.readings.values())).unit,
                                             "location": ev.zone, "status": ev.twin_status})

    def flush(self) -> None:
        for engine, batch in self.pending.items():
            if not batch or time.monotonic() < self.down_until.get(engine, 0):
                batch.clear()
                continue
            body = json.dumps(batch[-200:]).encode()
            batch.clear()
            req = urllib.request.Request(self.urls[engine] + "/triplet-c/readings", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(req, timeout=self.timeout).close()
            except OSError as e:
                self.down_until[engine] = time.monotonic() + 10
                self.errors[engine] = f"{type(e).__name__}: {e}"

    def grid_state(self, device_id: str, state: str) -> None:
        """Tell the energy engine about a switch_grid the Twin applied, so its advice follows the real state."""
        url = self.urls.get("energy")
        if not url or time.monotonic() < self.down_until.get("energy", 0):
            return
        req = urllib.request.Request(url + "/triplet-c/grid-state", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"device_id": device_id, "state": state}).encode())
        try:
            urllib.request.urlopen(req, timeout=self.timeout).close()
        except OSError as e:
            self.errors["energy"] = f"{type(e).__name__}: {e}"

    def status(self) -> dict:
        return {k: {"url": u, "up": time.monotonic() >= self.down_until.get(k, 0), "last_error": self.errors.get(k)}
                for k, u in self.urls.items()}
