"""lo-check: does a converter chain work? Borrow one watcher's receiver, tune WWV/WWVH (5, 10, 15 MHz carriers, on
the air around the clock) through the converter's LO, and save each spectrum with what was found.

Built for the Ham It Up between the MLA-30 and the NESDR (2026-12-08): with output = input + 125 MHz, the 10 MHz
carrier should show at 135.000 MHz, within the two oscillators' error (a few hundred Hz). A carrier well above the
noise floor near the expected frequency says the converter, its LO and the loop are working; the measured offset is
the combined LO and dongle frequency error.

Only the named receiver pauses (control.json released_receivers, auto-resuming after the check, or in 10 minutes
if this process dies); the other watchers keep listening. The receiver is leased from the broker under its own
owner, so a booking still wins. Bias tee and direct sampling stay off (radio.SoapySource).
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import time
from typing import Any, Callable

import numpy as np

from ..piratewatch.lease import BrokerClient, LeaseError, read_token
from .config import Settings, Watcher
from .radio import RadioError, Source, SoapySource
from .store import iso
from .watch import read_control, write_control

UTC = dt.timezone.utc
WWV_HZ = (5_000_000, 10_000_000, 15_000_000)
OFFSET_HZ = 100_000          # the carrier sits this far above the tuned center: clear of the dongle's DC spike
SEARCH_HZ = 5_000            # look for the carrier within this of where it should be
NFFT = 16_384


def spectrum(iq: np.ndarray, rate: int, nfft: int = NFFT) -> tuple[np.ndarray, np.ndarray]:
    """Averaged power spectrum (dB, arbitrary reference) and bin offsets from the center (Hz)."""
    n = len(iq) // nfft
    if n == 0:
        raise ValueError("not enough samples for one FFT")
    win = np.hanning(nfft).astype(np.float32)
    blocks = iq[: n * nfft].reshape(n, nfft) * win
    p = np.mean(np.abs(np.fft.fftshift(np.fft.fft(blocks, axis=1), axes=1)) ** 2, axis=0)
    freqs = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    return 10 * np.log10(p + 1e-20), freqs


def find_carrier(db: np.ndarray, freqs: np.ndarray, expect_hz: float, search_hz: float = SEARCH_HZ) -> dict[str, Any]:
    """The strongest bin within search_hz of expect_hz, against the median of the surrounding +/-50 kHz."""
    near = np.abs(freqs - expect_hz) <= search_hz
    around = (np.abs(freqs - expect_hz) <= 50_000) & ~near & (np.abs(freqs) > 2_000)   # no DC spike in the floor
    i = int(np.flatnonzero(near)[np.argmax(db[near])])
    floor = float(np.median(db[around])) if around.any() else float(np.median(db))
    snr = float(db[i] - floor)
    return {"peak_offset_hz": round(float(freqs[i] - expect_hz), 1), "snr_db": round(snr, 1),
            "found": snr >= 10.0}


def plot(path: pathlib.Path, db: np.ndarray, freqs: np.ndarray, center_hz: int, expect_hz: float, title: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, (a, b) = plt.subplots(2, 1, figsize=(10, 7))
    a.plot((center_hz + freqs) / 1e6, db, lw=0.6)
    a.axvline((center_hz + expect_hz) / 1e6, color="r", lw=0.8, ls="--", label="expected carrier")
    a.set_xlabel("receiver frequency (MHz)")
    a.set_ylabel("dB")
    a.legend(loc="upper right")
    a.set_title(title)
    z = np.abs(freqs - expect_hz) <= 3 * SEARCH_HZ
    b.plot(freqs[z] - expect_hz, db[z], lw=0.8)
    b.axvline(0, color="r", lw=0.8, ls="--")
    b.set_xlabel("offset from the expected carrier (Hz)")
    b.set_ylabel("dB")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _wait_released(s: Settings, receiver: str, timeout_s: float = 45.0) -> bool:
    """True once the watch reports this receiver released and its lease let go (or the watch is not running)."""
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        try:
            st = json.loads(s.path("status.json").read_text())
        except (OSError, ValueError):
            return True
        age = (dt.datetime.now(UTC) - dt.datetime.fromisoformat(st["at"].replace("Z", "+00:00"))).total_seconds()
        if age > 30:
            return True                                   # the watch is not running: nothing holds the receiver
        w = next((x for x in st.get("watchers", []) if x.get("receiver") == receiver), None)
        if w is None or (w.get("state") == "released" and not w.get("lease_held")):
            return True
        time.sleep(1)
    return False


def run(s: Settings, w: Watcher, lo_hz: int, freqs: tuple[int, ...] = WWV_HZ, seconds: float = 8.0,
        out_dir: pathlib.Path | None = None, gain_db: float | None = None,
        source: Callable[[Watcher, float | None], Source] | None = None,
        client: BrokerClient | None = None, say: Callable[[str], None] = print) -> dict[str, Any]:
    now = dt.datetime.now(UTC)
    out = out_dir or s.path("lo-check", now.strftime("%Y%m%dT%H%M%SZ"))
    out.mkdir(parents=True, exist_ok=True)
    rx = w.receiver
    ctl = read_control(s)
    held = dict(ctl.get("released_receivers") or {})
    prior = held.get(rx, False)
    held[rx] = iso(now + dt.timedelta(minutes=10))        # the watch takes it back by itself if this process dies
    write_control(s, released_receivers=held)
    report: dict[str, Any] = {"receiver": rx, "lo_offset_hz": lo_hz, "at": iso(now), "dir": str(out), "results": []}
    client = client or BrokerClient(s.broker_url, read_token(s.broker_token_file))
    token = None
    src: Source | None = None
    try:
        say(f"pausing the SSTV watch on {rx} ...")
        if not _wait_released(s, rx):
            raise RuntimeError(f"the watch did not let go of {rx} within 45 s")
        try:
            lease = client.call("POST", "/v1/lease", {"owner": "sstv-lo-check", "purpose": "converter check (WWV)",
                                                      "ttl_s": 120, "receiver": rx, "port": w.lease_port})
        except LeaseError as exc:
            raise RuntimeError(f"no lease on {rx}: {exc}") from None
        token = lease["token"]
        src = (source or (lambda ww, g: SoapySource(ww.driver, ww.serial, ww.sample_rate_hz, g)))(w, gain_db)
        offset = min(OFFSET_HZ, src.rate // 4)            # inside the captured band at any rate
        for f in freqs:
            center = f + lo_hz - offset
            src.tune(center)
            blocks, n, t_end = [], 0, time.monotonic() + seconds + 0.5
            while n < src.rate * seconds and time.monotonic() < t_end + 5:
                b = src.read()
                blocks.append(b)
                n += len(b)
            iq = np.concatenate(blocks)[int(src.rate * 0.25):]          # drop the retune settling
            db, fr = spectrum(iq, src.rate)
            res = {"wwv_hz": f, "tuned_center_hz": center, "expected_hz": f + lo_hz, **find_carrier(db, fr, offset)}
            png = out / f"wwv-{f // 1_000_000}MHz.png"
            plot(png, db, fr, center, offset,
                 f"{rx}: WWV {f / 1e6:g} MHz through LO {lo_hz / 1e6:g} MHz -> {(f + lo_hz) / 1e6:.3f} MHz: "
                 + (f"carrier {res['snr_db']} dB above the floor, {res['peak_offset_hz']:+} Hz" if res["found"]
                    else "no carrier found"))
            res["plot"] = str(png)
            report["results"].append(res)
            say(f"  WWV {f / 1e6:4.1f} MHz -> {(f + lo_hz) / 1e6:9.3f} MHz: " +
                (f"carrier at {res['peak_offset_hz']:+.0f} Hz, {res['snr_db']} dB above the floor" if res["found"]
                 else f"no carrier (best {res['snr_db']} dB at {res['peak_offset_hz']:+.0f} Hz)") + f"  {png}")
            if token:
                client.call("POST", f"/v1/lease/{token}/renew", {"ttl_s": 120})
    finally:
        if src is not None:
            src.close()
        if token:
            try:
                client.call("DELETE", f"/v1/lease/{token}")
            except LeaseError:
                pass
        ctl = read_control(s)
        held = dict(ctl.get("released_receivers") or {})
        if prior is False:
            held.pop(rx, None)
        else:
            held[rx] = prior
        write_control(s, released_receivers=held)
        say(f"{rx} handed back to the SSTV watch")
    found = [r for r in report["results"] if r["found"]]
    report["verdict"] = (f"converter chain works: {len(found)} of {len(report['results'])} WWV carriers heard"
                         if found else "no WWV carrier heard through the chain")
    (out / "lo-check.json").write_text(json.dumps(report, indent=2))
    return report


__all__ = ["run", "spectrum", "find_carrier", "RadioError"]
