"""The R07 card's IQ check: a short rtl_power sweep of 400-406 MHz (with the bias tee on, so the LaNA is in the
chain as it is for decoding). The floor is the median bin, so a sonde or two on the band doesn't lift it."""
from __future__ import annotations

import statistics
import subprocess
from typing import Any, Callable

BINS = 300                    # kept per check (each the strongest of the raw bins it covers, so carriers show)


def argv(rtl_power: str, serial: str, seconds: float, bias: bool, start_mhz: float = 400.0, stop_mhz: float = 406.0,
         step_khz: float = 10.0, gain: float = -1) -> list[str]:
    a = [rtl_power, "-d", serial, "-f", f"{start_mhz:g}M:{stop_mhz:g}M:{step_khz:g}k", "-i", "1",
         "-e", f"{int(seconds)}s", "-c", "0.2"]
    if gain != -1:
        a += ["-g", f"{gain:g}"]
    return a + (["-T"] if bias else []) + ["-"]


def parse(text: str) -> dict[str, Any]:
    """rtl_power CSV (date, time, Hz low, Hz high, Hz step, samples, dB, dB, …; one line per hop per integration)
    -> {floor_db, peak_db, peak_mhz, start_mhz, step_khz, bins}."""
    acc: dict[float, list[float]] = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 7:
            continue
        try:
            lo, step = float(parts[2]), float(parts[4])
            vals = [float(x) for x in parts[6:] if x not in ("", "nan", "-nan")]
        except ValueError:
            continue
        for i, v in enumerate(vals):
            acc.setdefault(round(lo + i * step), []).append(v)
    if not acc:
        raise ValueError("rtl_power gave no samples")
    freqs = sorted(acc)
    db = [statistics.fmean(acc[f]) for f in freqs]
    k = max(1, -(-len(db) // BINS))
    bins = [round(max(db[i:i + k]), 1) for i in range(0, len(db), k)]
    pk = max(range(len(db)), key=db.__getitem__)
    return {"floor_db": round(statistics.median(db), 1), "peak_db": round(db[pk], 1),
            "peak_mhz": round(freqs[pk] / 1e6, 4), "start_mhz": round(freqs[0] / 1e6, 4),
            "step_khz": round((freqs[-1] - freqs[0]) / max(1, len(freqs) - 1) * k / 1e3, 3), "bins": bins}


def run(rtl_power: str, serial: str, seconds: float, bias: bool, gain: float = -1,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> dict[str, Any]:
    p = runner(argv(rtl_power, serial, seconds, bias, gain=gain), capture_output=True, text=True,
               timeout=seconds + 30)
    if p.returncode != 0 and not p.stdout:
        raise RuntimeError(f"rtl_power exit {p.returncode}: {(p.stderr or '').strip()[-200:]}")
    return parse(p.stdout)
