"""What the frequencies the YS1 can tune are used for (US), and labels for the band monitor's peaks.

ALLOCATIONS are (lo MHz, hi MHz, short name, what uses it). A frequency can sit in several (433.92 is in the 70 cm ham
band and in the 433 MHz ISM band); the narrowest one is the best guess. find_peaks() looks at the per-minute spectrum:
a bin is "busy" in a minute when its peak is BUSY_DB over the segment's typical floor, and runs of busy bins make a peak.
A narrow peak that is busy in nearly every minute is most likely the dongle's own spur (or a carrier that never stops),
whatever band it lands in: garage remotes, sensors and radios don't transmit non-stop. So is a narrow peak on a
multiple of 12 MHz: harmonics of the CC1111's 24 MHz crystal and of the USB clock land there (seen at 312, 336, 396
and 420 MHz on 2026-12-08)."""
from __future__ import annotations

from typing import Any, Iterable

ALLOCATIONS: list[tuple[float, float, str, str]] = [
    (300.0, 348.0, "300-348 MHz low-power", "unlicensed remotes, key fobs and sensors"),
    (303.7, 304.05, "303.875 MHz remotes", "ceiling-fan and older garage-door remotes"),
    (309.8, 310.2, "310 MHz garage", "garage-door and gate remotes"),
    (314.7, 315.3, "315 MHz fobs, TPMS", "car key fobs, tire-pressure sensors (TPMS), garage remotes"),
    (317.8, 318.2, "318 MHz garage", "garage-door remotes and some alarm sensors"),
    (319.3, 319.7, "319.5 MHz security", "GE / Interlogix alarm door and window sensors"),
    (344.8, 345.2, "345 MHz security", "Honeywell / Ademco alarm door and window sensors"),
    (389.8, 390.2, "390 MHz garage", "garage-door remotes (just below the YS1's 391 MHz limit)"),
    (406.0, 406.1, "406 MHz beacons", "emergency beacons (EPIRB / PLB / ELT); only in an emergency"),
    (406.1, 420.0, "406-420 MHz federal", "U.S. government radio"),
    (420.0, 450.0, "70 cm ham", "amateur (ham) radio, 70 cm band"),
    (433.05, 434.79, "433.92 MHz ISM", "weather sensors, doorbells, remotes, pool and meat thermometers"),
    (442.0, 450.0, "70 cm ham repeaters", "ham repeater outputs (they transmit while someone is talking)"),
    (450.0, 470.0, "450-470 MHz two-way", "business and public-safety two-way radio"),
    (462.55, 462.73, "FRS / GMRS", "walkie-talkies (FRS / GMRS)"),
    (758.0, 806.0, "700 MHz public safety / LTE", "700 MHz public-safety radio and LTE"),
    (806.0, 824.0, "800 MHz trunked (mobile)", "public-safety and trunked radio, the handsets' side"),
    (824.0, 849.0, "850 MHz cell (phones)", "cell phones transmitting (850 MHz band)"),
    (851.0, 869.0, "800 MHz trunked (towers)", "public-safety and trunked radio towers"),
    (869.0, 894.0, "850 MHz cell (towers)", "cell towers (850 MHz band)"),
    (896.0, 901.0, "900 MHz business", "900 MHz business radio and private LTE"),
    (902.0, 928.0, "902-928 MHz ISM", "meters, LoRa, Z-Wave, Meshtastic and other unlicensed devices"),
    (902.3, 914.9, "LoRa 915 (uplink)", "LoRa / LoRaWAN sensors and Meshtastic"),
    (906.725, 907.025, "Meshtastic LongFast", "Meshtastic radios on the US default channel"),
    (908.27, 908.57, "Z-Wave 908.42", "Z-Wave smart-home devices"),
    (912.0, 920.0, "Utility meters", "gas, water and electric meters (ERT / SCM)"),
    (915.85, 916.15, "Z-Wave 916", "Z-Wave smart-home devices (100 kbit/s)"),
    (923.3, 927.5, "LoRa 915 (downlink)", "LoRaWAN gateways"),
]

BUSY_DB = 10.0                 # a bin is busy in a minute when its peak is this far over the segment's typical floor
ALWAYS = 0.95                  # busy in this share of minutes: "always on"
MAX_PEAK_BINS = 6              # wider than this is a band of activity, not a spur
PER_SEGMENT = 8                # peaks listed per segment, busiest first
CLOCK_MHZ = 12.0               # crystal / USB clock harmonics land on multiples of this


def allocations(lo_hz: float, hi_hz: float | None = None) -> list[dict[str, Any]]:
    """Allocations overlapping [lo, hi] (or containing lo), narrowest first."""
    lo, hi = lo_hz / 1e6, (hi_hz if hi_hz is not None else lo_hz) / 1e6
    hits = [a for a in ALLOCATIONS if a[0] <= hi and a[1] >= lo]
    return [{"lo_mhz": a[0], "hi_mhz": a[1], "name": a[2], "use": a[3]} for a in sorted(hits, key=lambda a: a[1] - a[0])]


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    return s[len(s) // 2]


def on_clock_harmonic(freq_hz: float, step_hz: float) -> bool:
    n = round(freq_hz / 1e6 / CLOCK_MHZ)
    return abs(freq_hz - n * CLOCK_MHZ * 1e6) <= min(step_hz / 2, 60e3)


def label(occupancy: float, minutes: int, width_bins: int, alloc: list[dict[str, Any]],
          harmonic: bool = False) -> tuple[str, str]:
    """(kind, plain-English label) for one peak."""
    if harmonic and width_bins <= MAX_PEAK_BINS:
        return "spur", "On a multiple of 12 MHz, where the dongle's crystal and USB clock make interference: most " \
                       "likely the YARD Stick One's own spur."
    if occupancy >= ALWAYS and minutes >= 30:
        if width_bins > MAX_PEAK_BINS:
            return "constant", "Always there and spread out: broadband noise (a power supply or LED driver nearby, " \
                               "or the dongle itself), not a device sending messages."
        where = f" It sits in {alloc[0]['name']}, but those devices don't transmit non-stop." if alloc else ""
        return "constant", "Always there: most likely the YARD Stick One's own spur, or a carrier nearby that never " \
                           "switches off." + where
    if not alloc:
        return "unknown", "Not in a band we have a name for."
    return ("often" if occupancy >= 0.3 else "sometimes"), f"Probably {alloc[0]['use']} ({alloc[0]['name']})."


def find_peaks(rows: Iterable[dict[str, Any]], busy_db: float = BUSY_DB, per_segment: int = PER_SEGMENT,
               min_minutes: int = 3) -> list[dict[str, Any]]:
    """Peaks per segment over per-minute spectrum rows ({seg, lo_hz, step_hz, n, peak: [dBm], mean: [dBm]})."""
    segs: dict[int, dict[str, Any]] = {}
    for r in rows:
        s = segs.setdefault(r["seg"], {"lo_hz": r["lo_hz"], "step_hz": r["step_hz"], "n": r["n"], "peaks": [],
                                        "means": []})
        if (r["n"], r["lo_hz"], r["step_hz"]) != (s["n"], s["lo_hz"], s["step_hz"]):
            continue                                            # the plan changed: keep the first
        s["peaks"].append(r["peak"])
        s["means"].append(r["mean"])
    out: list[dict[str, Any]] = []
    for seg, s in sorted(segs.items()):
        minutes = len(s["peaks"])
        floor_bin = [_median(list(col)) for col in zip(*s["means"])]
        base = _median(floor_bin)
        busy = [sum(1 for p in col if p >= base + busy_db) for col in zip(*s["peaks"])]
        top = [max(col) for col in zip(*s["peaks"])]
        need = max(min_minutes, int(0.01 * minutes))
        used = [False] * s["n"]
        found = []
        while len(found) < per_segment:
            free = [b for b in range(s["n"]) if not used[b] and busy[b] >= need]
            free = [b for b in free if not (b > 0 and used[b - 1] and busy[b - 1] >= busy[b])]
            if not free:
                break
            k = max(free, key=lambda b: (busy[b], top[b]))
            i = j = k                               # the peak's width: neighbours at least half as busy
            while i > 0 and not used[i - 1] and busy[i - 1] >= max(need, busy[k] / 2):
                i -= 1
            while j + 1 < s["n"] and not used[j + 1] and busy[j + 1] >= max(need, busy[k] / 2):
                j += 1
            for b in range(max(0, i - 2), min(s["n"], j + 3)):     # and its shoulders
                used[b] = True
            f = s["lo_hz"] + k * s["step_hz"]
            alloc = allocations(f - s["step_hz"] / 2, f + s["step_hz"] / 2)
            occ = busy[k] / minutes
            kind, text = label(occ, minutes, j - i + 1, alloc, on_clock_harmonic(f, s["step_hz"]))
            found.append({"seg": seg, "freq_hz": f, "lo_hz": s["lo_hz"] + i * s["step_hz"],
                          "hi_hz": s["lo_hz"] + j * s["step_hz"], "width_bins": j - i + 1,
                          "busy_share": round(occ, 3), "minutes": minutes, "max_dbm": top[k],
                          "over_floor_db": round(top[k] - base, 1), "floor_dbm": base, "kind": kind, "label": text,
                          "allocation": alloc[0] if alloc else None})
        found.sort(key=lambda p: (-p["busy_share"], -p["over_floor_db"]))
        out += found[:per_segment]
    return out
