"""AO-73 (FUNcube-1) telemetry from a pass recording: Doppler-corrected baseband, then gr-satellites.

  1. the cu8 IQ, streamed: shift the downlink to 0 Hz following the pass's Doppler curve (fmaudio.doppler_curve and
     Mixer: Starlab's orbital elements, range rate every second), low-pass and resample to 48 kS/s complex;
  2. gr_satellites AO-73 --rawfile <that> --iq --samp_rate 48e3 --kiss_out frames.kiss, run as its own process with a
     private HOME whose ~/.gr_satellites/config.ini says submit_tlm = no, and GR_SATELLITES_SUBMIT_TLM=0 (which
     gr-satellites checks first): no telemetry goes to SatNOGS DB or the FUNcube warehouse, ever.
Outputs in <data_dir>/passes/<pass_id>/: ao73-48k.c64 (deleted after decoding), frames.kiss, telemetry.txt.
"""
from __future__ import annotations

import datetime as dt
import os
import pathlib
import re
import subprocess
from fractions import Fraction
from typing import Any

import numpy as np

OUT_RATE = 48_000
CUTOFF_HZ = 18_000                 # ±18 kHz around the downlink: the BPSK signal plus Doppler and a little margin
CHUNK = 1 << 20
PRIVATE_CONFIG = """[Groundstation]
callsign =
latitude = 0
longitude = 0
submit_tlm = no

[FUNcube]
site_id =
auth_code =
"""
PACKET = re.compile(r"^-> Packet from", re.M)


def baseband(raw: pathlib.Path, rate: int, center_hz: int, target_hz: int, curve: tuple[np.ndarray, np.ndarray] | None,
             out: pathlib.Path) -> int:
    """cu8 IQ -> complex64 at 48 kS/s with the target (Doppler-corrected) at 0 Hz. Returns samples written."""
    from scipy.signal import firwin
    from ..scheduling.fmaudio import Mixer, Resampler
    ratio = Fraction(OUT_RATE, int(rate)).limit_denominator(1000)
    up, down = ratio.numerator, ratio.denominator
    fs = rate * up
    h = firwin(int(8 * fs / (OUT_RATE / 2 - CUTOFF_HZ) / 4) | 1, CUTOFF_HZ, fs=fs, window=("kaiser", 7.0))
    mix = Mixer(rate, float(target_hz - center_hz), curve)
    res = Resampler(h, up, down)
    n = 0
    with raw.open("rb") as fi, out.open("wb") as fo:
        while True:
            b = fi.read(CHUNK * 2)
            if len(b) < 2:
                break
            u = np.frombuffer(b[: len(b) // 2 * 2], dtype=np.uint8).astype(np.float32)
            x = ((u[0::2] - 127.5) + 1j * (u[1::2] - 127.5)).astype(np.complex64) / 127.5
            y = res(mix(x)).astype(np.complex64)
            fo.write(y.tobytes())
            n += len(y)
    return n


def private_home(base: pathlib.Path) -> pathlib.Path:
    home = base / "gr-satellites-home"
    (home / ".gr_satellites").mkdir(parents=True, exist_ok=True)
    (home / ".gr_satellites" / "config.ini").write_text(PRIVATE_CONFIG)
    return home


def env_for(home: pathlib.Path) -> dict[str, str]:
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "PYTHONPATH", "LD_LIBRARY_PATH")}
    return {**keep, "HOME": str(home), "GR_SATELLITES_SUBMIT_TLM": "0", "XDG_CONFIG_HOME": str(home / ".config")}


def argv(s: Any, rawfile: pathlib.Path, kiss: pathlib.Path, name: str = "AO-73") -> list[str]:
    return [s.gr_satellites_python, s.gr_satellites, name, "--rawfile", str(rawfile), "--iq",
            "--samp_rate", f"{OUT_RATE:g}", "--kiss_out", str(kiss)]


def kiss_frames(path: pathlib.Path) -> int:
    try:
        data = path.read_bytes()
    except OSError:
        return 0
    return max(0, data.count(b"\xc0\x00") if data else 0)


def decode(s: Any, raw: pathlib.Path, rate: int, center_hz: int, target_hz: int,
           curve: tuple[np.ndarray, np.ndarray] | None, out_dir: pathlib.Path, name: str = "AO-73",
           run: Any = subprocess.run, timeout_s: float = 1800) -> dict[str, Any]:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    bb = out_dir / "ao73-48k.c64"
    kiss, log = out_dir / "frames.kiss", out_dir / "telemetry.txt"
    started = dt.datetime.now(dt.timezone.utc)
    try:
        n = baseband(raw, rate, center_hz, target_hz, curve, bb)
        home = private_home(pathlib.Path(s.data_dir).expanduser())
        r = run(argv(s, bb, kiss, name), env=env_for(home), cwd=str(out_dir), capture_output=True, text=True,
                timeout=timeout_s, stdin=subprocess.DEVNULL)
        text = (r.stdout or "") + (r.stderr or "")
        log.write_text(text)
        packets = len(PACKET.findall(text))
        return {"ok": r.returncode == 0, "exit": r.returncode, "samples": n, "packets": packets,
                "frames": kiss_frames(kiss), "doppler_corrected": curve is not None,
                "log": str(log), "kiss": str(kiss), "seconds": round((dt.datetime.now(dt.timezone.utc) - started)
                                                                    .total_seconds(), 1),
                "last_telemetry": last_block(text)}
    finally:
        bb.unlink(missing_ok=True)


def last_block(text: str, limit: int = 1500) -> str:
    """The last decoded packet's telemetry dump (gr-satellites prints one block per packet)."""
    i = text.rfind("-> Packet from")
    return text[i:i + limit].strip() if i >= 0 else ""
