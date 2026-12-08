"""Plain English for a burst, and a decode attempt with rtl_433.

How a listen capture is built (why most bursts can't be decoded): the CC1111 demodulates at the preset's data rate
(4.8 kBd, one sample every ~209 µs for the OOK presets) and hands the bits over in reads of ~50 ms; the gaps between
reads are not recorded. Many 433 MHz sensors use pulses of 200-500 µs, one or two samples here. At full gain the OOK
demodulator also tends to sit at "on" through a whole burst. So a burst is shown as "unknown, N pulses" unless rtl_433
finds a protocol in it.

decode() writes the burst as rtl_433 pulse data (";pulse data" text: one "pulse gap" pair per line, in µs) and runs
`rtl_433 -r FILE`: a file input, no SDR is opened. Its results are shaped like the RF observatory's devices (key
"model:id[:channel]") so a later "Devices heard" list can merge both."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from typing import Any

from . import bands
from .config import PACKET_SECONDS
from .detect import runs

STUCK_ON = 0.8                  # share of "on" samples above which the pulse pattern is mostly lost
SHORT_PULSE_US = 400            # typical sensor pulses are shorter than this


def read_bytes(baud: float) -> int:
    """Bytes per read (hand-up) for this data rate: what config.listen_config() asks the dongle for."""
    return int(min(240, max(16, baud * PACKET_SECONDS / 8)))


def ms(us: float) -> str:
    return f"{us / 1000:.1f} ms" if us >= 1000 else f"{us:.0f} µs"


def describe(b: dict[str, Any]) -> dict[str, Any]:
    """What can be said about one stored burst, in plain English."""
    alloc = bands.allocations(b["freq_hz"])
    shape = b.get("shape")
    ook = b["modulation"] == "ook"
    sample_us = 1e6 / b["baud"]
    rb = read_bytes(b["baud"])
    notes: list[str] = []
    if not ook:
        headline = f"Unknown, {b['modulation'].upper()} signal"
        notes.append("Listening in FSK shows when something transmits, not its pulses.")
    elif shape and shape.get("pulses"):
        n = shape["pulses"]
        headline = f"Unknown, {n} pulse{'s' if n != 1 else ''}"
    else:
        headline = "Unknown, no pulses"
    if ook and b.get("ones", 0) >= STUCK_ON:
        notes.append(f"The receiver's output was “on” for {b['ones'] * 100:.0f} % of the burst, so most of the "
                     "pulse pattern is lost.")
    if ook and sample_us > SHORT_PULSE_US / 2:
        notes.append(f"It samples every {sample_us:.0f} µs; most sensors use pulses of 200–500 µs, too short to see "
                     "clearly.")
    if b.get("handups", 0) > 1:
        notes.append(f"Recorded as {b['handups']} reads of {rb * 8 * sample_us / 1000:.0f} ms; the short gaps between "
                     "reads are not recorded.")
    pulses = None
    if ook and shape and shape.get("pulses"):
        on = ", ".join(ms(x) for x in shape.get("high_us") or [])
        off = ", ".join(ms(x) for x in shape.get("gap_us") or [])
        pulses = f"most common on-times {on or '–'}; gaps {off or '–'}"
    return {"headline": headline, "pulses": pulses, "notes": notes,
            "band": alloc[0] if alloc else None,
            "likely": f"On {b['freq_hz'] / 1e6:.2f} MHz: {alloc[0]['use']}." if alloc else None,
            "read_bytes": rb, "sample_us": round(sample_us, 1)}


# ------------------------------------------------------------------ rtl_433
def pulse_data(bits_hex: str, baud: float, freq_hz: float) -> str | None:
    """The burst's OOK bits as rtl_433 pulse data (MSB first, a 1 = carrier on), or None with no pulses."""
    us = 1e6 / baud
    r = runs(bytes.fromhex(bits_hex))
    while r and r[0][0] == 0:
        r.pop(0)
    pairs = []
    for i, (bit, n) in enumerate(r):
        if bit == 1:
            gap = r[i + 1][1] if i + 1 < len(r) else 0
            pairs.append((round(n * us), round(gap * us) if gap else 10_000))
    if not pairs:
        return None
    return (f";pulse data\n;version 1\n;timescale 1us\n;freq1 {int(freq_hz)}\n"
            + "".join(f"{p} {g}\n" for p, g in pairs) + ";end\n")


def device_key(d: dict[str, Any]) -> str:
    """The RF observatory's device key: model:id[:channel]."""
    parts = [str(d.get("model", "?")), str(d.get("id", ""))]
    if d.get("channel") not in (None, ""):
        parts.append(str(d["channel"]))
    return ":".join(parts)


def decode(b: dict[str, Any], binary: str = "rtl_433", timeout: float = 20.0) -> dict[str, Any]:
    """Run rtl_433's decoders over one burst. Never raises: problems come back in "error"."""
    out: dict[str, Any] = {"tool": "rtl_433", "ran": False, "decodes": [], "error": None}
    if b["modulation"] != "ook":
        out["error"] = "Only OOK bursts can be given to rtl_433 (FSK bursts have no pulse timing here)."
        return out
    exe = shutil.which(binary)
    if not exe:
        out["error"] = "rtl_433 is not installed on this computer."
        return out
    text = pulse_data(b["bits"], b["baud"], b["freq_hz"])
    if text is None:
        out["error"] = "No pulses to decode."
        return out
    fd, path = tempfile.mkstemp(suffix=".ook", prefix="subghz-")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        p = subprocess.run([exe, "-F", "json", "-r", path], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        out["ran"] = True
        for line in p.stdout.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("model"):
                d.pop("time", None)
                out["decodes"].append({"key": device_key(d), "model": d["model"], "id": d.get("id"),
                                       "channel": d.get("channel"), "fields": d})
        if p.returncode not in (0, 2) and not out["decodes"]:
            out["error"] = (p.stderr.strip().splitlines() or [f"rtl_433 exited with {p.returncode}"])[-1][:200]
    except subprocess.TimeoutExpired:
        out["error"] = f"rtl_433 took longer than {timeout:.0f} s."
    except OSError as exc:
        out["error"] = f"rtl_433 could not run: {exc}"
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    return out
