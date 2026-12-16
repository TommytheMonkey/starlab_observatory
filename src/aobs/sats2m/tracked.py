"""Was the satellite there? A Doppler-tracked look at a pass recording (2026-12-16, from the R05 "no signal"
investigation: Starlab's fixed-frequency band power missed SONATE-2 bursts that this finds).

Spectra: 4096-point Hann FFT of the 288 kS/s cu8 IQ (70.3 Hz bins), 17 averaged per row. A row is 17 x 4096 samples =
0.2418 s at 288 kS/s (not 0.25 s: using 0.25 skews the Doppler timing by a few seconds over a pass). Each bin is divided
by its own median over the pass, which removes steady carriers and the filter shape: the waterfall is "dB over that
bin's usual".
For each downlink, while the satellite is up (AOS to LOS), the strongest 70 Hz bin within +-1.5 kHz of the predicted
Doppler track (peak_bin_db), and the same along control tracks shifted 9-30 kHz either way (skipping any within 6 kHz
of another downlink). A real signal clears the controls, not just the floor:
  heard      peak_bin_db >= ctl_peak_bin_max_db + HEARD_MARGIN_DB and at least HEARD_ROWS rows over the controls' max
  decodable  peak_bin_db >= DECODABLE_DB (calibration 2026-12-15: synthetic APRS FM injected into real R05 noise decodes
             in Direwolf from about this level, CNR ~4-6 dB in 16 kHz)
Reads the file in chunks (memory ~ rows x 4096 floats, ~40 MB for a 10 minute pass).
"""
from __future__ import annotations

import datetime as dt
import pathlib
from typing import Any, Callable

import numpy as np

NFFT = 4096
PER_ROW = 17
HALF_HZ = 1500.0
SHIFTS_HZ = (-30e3, -23e3, -16e3, -9e3, 9e3, 16e3, 23e3, 30e3)
HEARD_MARGIN_DB = 3.0
HEARD_ROWS = 3
DECODABLE_DB = 20.0
EDGE = 0.43                           # use the inner +-43 % of the sample rate (the decimation filter's skirts)


def spectra(raw: pathlib.Path, rate: int, rows_per_chunk: int = 32) -> np.ndarray:
    """rows x NFFT averaged power. Plain reads in small chunks: ~100 MB of working memory whatever the pass length."""
    per = PER_ROW * NFFT
    rows = raw.stat().st_size // 2 // per
    win = np.hanning(NFFT).astype(np.float32)
    P = np.empty((rows, NFFT), np.float32)
    with raw.open("rb") as fh:
        for r0 in range(0, rows, rows_per_chunk):
            r1 = min(rows, r0 + rows_per_chunk)
            a = np.fromfile(fh, dtype=np.uint8, count=(r1 - r0) * per * 2).astype(np.float32) - 127.4
            z = (a[0::2] + 1j * a[1::2]).astype(np.complex64).reshape(r1 - r0, PER_ROW, NFFT)
            P[r0:r1] = np.fft.fftshift((np.abs(np.fft.fft(z * win, axis=2)) ** 2).mean(axis=1), axes=1)
    return P


def measure(raw: pathlib.Path, rate: int, center_hz: int, links_hz: list[int], start: dt.datetime,
            aos: dt.datetime, los: dt.datetime, doppler: Callable[..., Any] | None, norad: int,
            png: pathlib.Path | None = None) -> dict[str, Any]:
    """The tracked look at one recording. doppler(norad, start, duration_s, hz) -> (t_s, shift_hz) or None."""
    P = spectra(raw, rate)
    rows = len(P)
    row_s = PER_ROW * NFFT / rate
    if rows < 8:
        return {"ok": False, "error": f"recording too short ({rows} rows)"}
    t_s = (np.arange(rows) + 0.5) * row_s
    f = center_hz + (np.arange(NFFT) - NFFT // 2) * rate / NFFT
    R = P / np.maximum(np.median(P, axis=0), 1e-12)
    up = (t_s >= (aos - start).total_seconds()) & (t_s <= (los - start).total_seconds())
    if not up.any():
        return {"ok": False, "error": "the recording does not cover the pass"}
    ref = int(links_hz[0])
    curve = doppler(norad, start, rows * row_s, ref) if doppler is not None else None
    shift_ref = np.interp(t_s, curve[0], curve[1]) if curve is not None else np.zeros(rows)
    inner = np.abs(f - center_hz) < EDGE * rate
    bin_hz = rate / NFFT

    def track(hz: float, offset: float) -> np.ndarray:
        """Per row while up: the strongest bin (ratio over its median) within +-HALF_HZ of hz + Doppler + offset."""
        out = np.full(rows, np.nan, np.float32)
        centre = hz + shift_ref * (hz / ref) + offset
        lo = np.searchsorted(f, centre - HALF_HZ)
        hi = np.searchsorted(f, centre + HALF_HZ, side="right")
        for i in np.nonzero(up)[0]:
            a, b = lo[i], hi[i]
            if b - a >= 5 and inner[a] and inner[b - 1]:
                out[i] = R[i, a:b].max()
        return out

    links = []
    for hz in links_hz:
        pk = track(hz, 0.0)
        if not np.isfinite(pk).any():
            links.append({"hz": int(hz), "error": "outside the recording's band"})
            continue
        ctl = [track(hz, s) for s in SHIFTS_HZ
               if all(abs(hz + s - o) > 6e3 for o in links_hz) and abs(hz + s - center_hz) < EDGE * rate]
        ctl = [c for c in ctl if np.isfinite(c).sum() >= 0.5 * up.sum()]
        i = int(np.nanargmax(pk))
        peak = float(10 * np.log10(pk[i]))
        cmax = float(10 * np.log10(max(float(np.nanmax(c)) for c in ctl))) if ctl else None
        over = int(np.nansum(pk > 10 ** (cmax / 10))) if cmax is not None else 0
        heard = cmax is not None and peak >= cmax + HEARD_MARGIN_DB and over >= HEARD_ROWS
        links.append({"hz": int(hz), "peak_bin_db": round(peak, 1),
                      "ctl_peak_bin_max_db": None if cmax is None else round(cmax, 1), "rows_over_ctl_max": over,
                      "n_ctl": len(ctl), "peak_s_after_aos": round(float(t_s[i] - (aos - start).total_seconds()), 1),
                      "heard": bool(heard), "decodable": bool(heard and peak >= DECODABLE_DB)})
    out = {"ok": True, "row_s": round(row_s, 4), "rows": rows, "up_s": round(float(up.sum() * row_s)),
           "doppler": curve is not None, "links": links,
           "heard": any(x.get("heard") for x in links), "decodable": any(x.get("decodable") for x in links),
           "peak_bin_db": max((x["peak_bin_db"] for x in links if "peak_bin_db" in x), default=None)}
    if png is not None:
        try:
            plot(png, R, f, center_hz, t_s, row_s, links_hz, shift_ref, ref, up)
            out["png"] = str(png)
        except Exception as exc:                                    # noqa: BLE001 - the numbers matter more
            out["png_error"] = str(exc)[:200]
    return out


def plot(png: pathlib.Path, R: np.ndarray, f: np.ndarray, center_hz: int, t_s: np.ndarray, row_s: float,
         links_hz: list[int], shift_ref: np.ndarray, ref: int, up: np.ndarray) -> None:
    """A small max-hold waterfall (about 1 s rows, +-20 kHz around the downlinks) with the predicted tracks."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    k = max(1, int(round(1.0 / row_s)))
    n = len(t_s) // k * k
    Rs = R[:n].reshape(-1, k, R.shape[1]).max(axis=1)
    lo, hi = min(links_hz) - 20e3, max(links_hz) + 20e3
    m = (f >= lo) & (f <= hi)
    fig, ax = plt.subplots(figsize=(7, 6))
    ax.imshow(10 * np.log10(Rs[:, m]), aspect="auto", vmin=0, vmax=14, cmap="inferno", interpolation="nearest",
              extent=[(f[m][0] - center_hz) / 1e3, (f[m][-1] - center_hz) / 1e3, t_s[n - 1], 0])
    tt = t_s[:n:k]
    for hz in links_hz:
        x = (hz + shift_ref[:n:k] * (hz / ref) - center_hz) / 1e3
        ax.plot(x - 2, tt, ":", color="cyan", lw=0.6)
        ax.plot(x + 2, tt, ":", color="cyan", lw=0.6)
    if up.any():
        ax.axhline(t_s[up][0], color="lime", lw=0.6)
        ax.axhline(t_s[up][-1], color="lime", lw=0.6)
    ax.set_xlabel(f"kHz from {center_hz / 1e6:.3f} MHz")
    ax.set_ylabel("s from start (green: AOS/LOS; cyan: predicted track +-2 kHz)")
    fig.tight_layout()
    png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png, dpi=72)
    plt.close(fig)
