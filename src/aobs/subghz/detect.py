"""Burst detection on the raw receive stream (no I/O; the daemon feeds it).

The YS1 listens with no sync word, so it hands up a continuous stream of fixed-size packets of demodulated bits; the
daemon samples RSSI at ~25 Hz and passes the highest level seen during each hand-up. A hand-up is "active" when that
level is squelch_db above the running floor. Only the level counts: at full gain the OOK demodulator's output on pure
noise is a constant run of ones or zeros (both seen on 2026-12-07), so the bits say nothing about whether a signal is
there. Consecutive active hand-ups (bridging one quiet one) make a burst; a lone active hand-up is a noise spike (the
peak of a few RSSI reads), so a burst needs min_handups. The first warmup_s after tuning only set the floor (their median). For OOK the bit runs inside a burst give pulse
and gap widths, the shape rtl_433 would decode.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

MAX_BITS_BYTES = 1024                      # stored per burst
MAX_BURST_S = 10.0                         # a longer burst is cut here (a continuous carrier is not a burst)


def ones_fraction(data: bytes) -> float:
    return sum(bin(b).count("1") for b in data) / (8 * len(data)) if data else 0.0


def runs(data: bytes) -> list[tuple[int, int]]:
    """(bit, run length) over the bits, MSB first."""
    out: list[tuple[int, int]] = []
    for byte in data:
        for i in range(7, -1, -1):
            bit = (byte >> i) & 1
            if out and out[-1][0] == bit:
                out[-1] = (bit, out[-1][1] + 1)
            else:
                out.append((bit, 1))
    return out


def pulse_shape(data: bytes, baud: float) -> dict[str, Any]:
    """OOK pulse and gap widths (µs) inside a burst: count, and the most common widths, rounded to one sample."""
    r = runs(data)
    while r and r[0][0] == 0:
        r.pop(0)
    while r and r[-1][0] == 0:
        r.pop()
    us = 1e6 / baud
    highs = Counter(n for b, n in r if b == 1)
    lows = Counter(n for b, n in r if b == 0 and n * us < 20_000)       # gaps over 20 ms are between repeats
    top = lambda c: [round(n * us) for n, _ in sorted(c.most_common(3), key=lambda kv: kv[0])]  # noqa: E731
    return {"pulses": sum(highs.values()), "high_us": top(highs), "gap_us": top(lows), "sample_us": round(us)}


def summary(b: dict[str, Any]) -> str:
    p = b.get("shape")
    if not p or not p["pulses"]:
        return f"{b['duration_s'] * 1000:.0f} ms, {b['rssi_max']:.1f} dBm"
    hi = "/".join(str(x) for x in p["high_us"]) or "–"
    gap = "/".join(str(x) for x in p["gap_us"]) or "–"
    return f"{p['pulses']} pulses, high {hi} µs, gaps {gap} µs"


class BurstDetector:
    def __init__(self, ook: bool, baud: float, packet_s: float, squelch_db: float = 8.0, hangover: int = 1,
                 min_handups: int = 2, warmup_s: float = 0.5):
        self.ook, self.baud, self.packet_s = ook, baud, packet_s
        self.squelch_db, self.hangover, self.min_handups = squelch_db, hangover, min_handups
        self.warmup = max(3, int(warmup_s / packet_s + 0.999))
        self.dropped = 0                    # lone spikes not kept as bursts
        self._warm: list[float] = []
        self.floor: float | None = None
        self.cur: dict[str, Any] | None = None
        self.quiet = 0
        self.handups = 0

    def threshold(self) -> float | None:
        return None if self.floor is None else self.floor + self.squelch_db

    def _active(self, rssi: float) -> bool:
        return self.floor is not None and rssi >= self.floor + self.squelch_db

    def feed(self, t: float, data: bytes, rssi: float) -> list[dict[str, Any]]:
        """One hand-up (t = when it arrived, seconds; rssi = the highest level during it); returns completed bursts."""
        self.handups += 1
        out: list[dict[str, Any]] = []
        if self.handups <= self.warmup:     # just tuned: the floor starts at the median of the first levels
            self._warm.append(rssi)
            self.floor = sorted(self._warm)[len(self._warm) // 2]
            return out
        active = self._active(rssi)
        if not active:
            # the floor follows the quiet level: fast down, slow up (a long carrier doesn't lift it much)
            if self.floor is None:
                self.floor = rssi
            else:
                self.floor += (rssi - self.floor) * (0.3 if rssi < self.floor else 0.02)
        if active:
            self.quiet = 0
            if self.cur is None:
                self.cur = {"t0": t - self.packet_s, "t1": t, "handups": 0, "rssi_max": rssi, "bits": bytearray(),
                            "floor": self.floor}
            c = self.cur
            c["t1"], c["handups"] = t, c["handups"] + 1
            c["rssi_max"] = max(c["rssi_max"], rssi)
            if len(c["bits"]) < MAX_BITS_BYTES:
                c["bits"] += data[:MAX_BITS_BYTES - len(c["bits"])]
            if t - c["t0"] >= MAX_BURST_S:
                out.append(self._finish())
        elif self.cur is not None:
            self.quiet += 1
            if self.quiet > self.hangover:
                out.append(self._finish())
        return [b for b in out if b is not None]

    def flush(self) -> list[dict[str, Any]]:
        b = self._finish() if self.cur is not None else None
        return [b] if b is not None else []

    def _finish(self) -> dict[str, Any] | None:
        c, self.cur, self.quiet = self.cur, None, 0
        assert c is not None
        if c["handups"] < self.min_handups:
            self.dropped += 1
            return None
        bits = bytes(c["bits"])
        b = {"t0": c["t0"], "duration_s": round(c["t1"] - c["t0"], 3), "handups": c["handups"],
             "rssi_max": round(c["rssi_max"], 1), "floor": round(c["floor"], 1) if c["floor"] is not None else None,
             "ones": round(ones_fraction(bits), 3), "bits": bits.hex(),
             "shape": pulse_shape(bits, self.baud) if self.ook else None}
        b["summary"] = summary(b)
        return b
