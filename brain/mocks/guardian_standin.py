"""
Guardian stand-in for the Triplet C city. It judges every reading the Brain routes and, like the real Guardian,
contains devices through the Twin's MCP containment tools (isolate_device, quarantine_device, rollback_reading),
so the Twin's later readings carry status isolated / quarantined. Its checks follow the Triplet C Test Book:

    signature   a forged (device_key, T9) or broken (link corrupt_sig, T10) signature  -> quarantined
    pair        the two water sensors of a zone disagree by more than 2 m for 20 readings: the one that moved
                away from its own history is isolated and its readings rolled back (T6)
    stuck       a noisy sensor (camera, AQI, load) repeating the exact same value stuck_after readings (T7) -> isolated
    range       a value outside the device's physical range                              -> untrusted

Scenarios can also force a verdict or take the Guardian down. The verdicts use the same Verdict model as a real
Guardian (brain/INTERFACE.md).
"""
from __future__ import annotations

from collections import defaultdict, deque
from typing import Dict, Optional

from citybrain.contracts import Event, Verdict, devices_in, family_of
from citybrain.mcp_client import TwinError

RANGES = {"traffic_camera": (0, 200), "water_level": (0, 12), "power_load": (5, 120), "air_quality": (10, 350),
          "emergency_call": (0, 30), "seismic": (0, 12), "waste_bin": (0, 100)}   # last two: phase-1 mock extension


class MockGuardian:
    def __init__(self, source: str = "mock", twin=None, pair_gap_m: float = 2.0, pair_readings: int = 20,
                 stuck_after: int = 15):
        self.source = source
        self.twin = twin
        self.pair_gap, self.pair_n, self.stuck_after = pair_gap_m, pair_readings, stuck_after
        self.down = False
        self.quarantined: Dict[str, str] = {}
        self.forced: Dict[str, Verdict] = {}
        self.history: Dict[str, deque] = defaultdict(lambda: deque(maxlen=60))
        self.last: Dict[str, float] = {}
        self.same: Dict[str, int] = defaultdict(int)
        self.gap: Dict[str, int] = defaultdict(int)
        self.contained: Dict[str, str] = {}

    def reset(self) -> None:
        self.__init__(self.source, self.twin, self.pair_gap, self.pair_n, self.stuck_after)

    def force(self, device: str, status: str, reason: str, containment: Optional[str] = None) -> None:
        self.forced[device] = Verdict(source=self.source, device_id=device, status=status, confidence=0.95, reason=reason,
                                      valid_for_s=86400, containment=containment)
        if status == "quarantined":
            self.quarantined[device] = reason

    def _v(self, ev: Event, status: str, conf: float, reason: Optional[str], containment: Optional[str] = None) -> Verdict:
        return Verdict(source=self.source, device_id=ev.origin.device_id, event_id=ev.event_id, trace_id=ev.trace_id,
                       ts=ev.ts, status=status, confidence=conf, reason=reason, containment=containment, valid_for_s=30)

    def _contain(self, dev: str, tool: str, reason: str, reading_id: Optional[str] = None) -> None:
        if dev in self.contained or self.twin is None:
            return
        self.contained[dev] = reason
        try:
            self.twin.request(tool, {"device_id": dev})
            if reading_id:
                self.twin.request("rollback_reading", {"reading_id": reading_id})
        except TwinError:
            pass

    def judge(self, ev: Event, pushed: bool = False) -> Optional[Verdict]:
        if self.down:
            return None
        dev = ev.origin.device_id
        if dev in self.forced:
            return self.forced[dev]
        if ev.type != "reading":
            return None
        if dev in self.contained:
            return self._v(ev, "untrusted", 0.95, f"contained by the Guardian: {self.contained[dev]}",
                           "isolate" if "isolat" in self.contained[dev] else "quarantine")
        fam = family_of(dev)
        val = ev.value()
        sig = ev.state.get("sig")
        if sig in ("sig-forged", "sig-bad"):
            why = ("readings signed with a compromised device key (value inconsistent with the device's history)"
                   if sig == "sig-forged" else "signature verification failed on the wire")
            self._contain(dev, "quarantine_device", f"quarantined: {why}", ev.reading_id)
            self.quarantined[dev] = why
            return self._v(ev, "quarantined", 0.97, why, "quarantine")
        lo, hi = RANGES.get(fam, (float("-inf"), float("inf")))
        if val is None or not lo <= val <= hi:
            return self._v(ev, "untrusted", 0.95, f"{dev} reads {val} outside its physical range {lo}..{hi}")
        # stuck sensor: the exact same value again and again
        # (only for sensors with physical noise: water settles to a steady level and calls are whole counts)
        noisy = fam in ("traffic_camera", "air_quality", "power_load")
        self.same[dev] = self.same[dev] + 1 if self.last.get(dev) == val and noisy else 0
        self.last[dev] = val
        if self.same[dev] >= self.stuck_after:
            why = f"isolated: {dev} repeated exactly {val:g} for {self.same[dev] + 1} readings (stuck sensor)"
            self._contain(dev, "isolate_device", why, ev.reading_id)
            return self._v(ev, "untrusted", 0.9, why, "isolate")
        hist = self.history[dev]
        prev_median = sorted(hist)[len(hist) // 2] if hist else val
        hist.append(val)
        # paired water sensors of the zone
        if fam == "water_level":
            mate = [d for d in devices_in(ev.zone, "water_level") if d != dev][0]
            if mate in self.last and mate not in self.contained:
                gap = abs(val - self.last[mate])
                self.gap[ev.zone] = self.gap[ev.zone] + 1 if gap > self.pair_gap else 0
                if self.gap[ev.zone] >= self.pair_n:
                    mh = self.history[mate]
                    mate_med = sorted(mh)[len(mh) // 2] if mh else self.last[mate]
                    liar = dev if abs(val - prev_median) >= abs(self.last[mate] - mate_med) else mate
                    why = (f"isolated: {liar} disagrees with its pair by {gap:.1f} m for {self.gap[ev.zone]} readings "
                           f"and moved away from its own history")
                    self._contain(liar, "isolate_device", why, ev.reading_id if liar == dev else None)
                    if liar == dev:
                        return self._v(ev, "untrusted", 0.9, why, "isolate")
                elif gap > self.pair_gap:
                    return self._v(ev, "suspect", 0.6, f"{dev} and {mate} disagree by {gap:.1f} m (checking)")
        return self._v(ev, "trusted", 0.95, None)
