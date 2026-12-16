"""Signal-chain bench test for OBS-R05, OBS-R02 and OBS-R09 (2026-12-16): is each LaNA amplifying, is the antenna
delivering more noise than a terminator, does the 2 m band-pass cost signal, what is around 140-175 MHz, and where is
the 750 kHz comb (144.750 / 145.500 / 146.250 MHz) coming from: antenna or receiver.

Run as root (it reads the broker token; nothing is printed of it), with Tommy at the hardware:

  sudo /opt/starlab/venv/bin/python -I /home/tommy/starlab-dev/scripts/chain_test.py [--only OBS-R05,...]
       [--out DIR] [--dry-run]

For each receiver it borrows the receiver from the watch that holds it (2m Sats idle APRS on R05, the pirate watch on
R02, the RF log on R09), takes a broker lease, and for each configuration asks you to set the hardware, then records
  - 10 s of IQ at 2.048 MS/s at the receiver's fixed gain, the same for every configuration so floors compare:
    R05/R09 centred on 145.620 MHz (144.60-146.64: the comb lines and the 2 m satellite downlinks), R02 on
    250.120 MHz (inside its 230-297 MHz band-pass);
  - an rtl_power sweep (25 kHz bins, 10 s) for overload/blocking: 140-175 MHz on R05/R09 (pagers, NOAA, 2 m
    terrestrial), 225-300 MHz on R02.
Configurations (any can be skipped with "s"):
  baseline       as wired, LaNA powered
  lna_off        (R05, R09) LaNA unpowered, everything still connected
  terminator     (R05, R09) LaNA powered, a 50 ohm terminator on the LaNA input instead of the antenna/filter
  terminator_rx  (R02: no LNA) a 50 ohm terminator on the receiver input instead of the band-pass
  no_bpf         (R05) the 2 m band-pass taken out: antenna straight into the LaNA
After each receiver it asks you to put it back as wired, releases the lease and hands the receiver back to its watch
(also on Ctrl-C or an error). The bias tee is never touched (all three LaNAs have their own supply).

It refuses to start, and stops before a receiver, if that receiver has a booking within the next 45 minutes; the broker
also caps every lease before the next reservation. Results: <out>/report.md, report.json, floors.png, sweeps.png and
the raw captures, owned by tommy.

Reading the results (per receiver, against its own baseline):
  lna_off      floor >= 10 dB lower than baseline: the LaNA amplifies. Within ~2 dB: it is not (no power, dead) and the
               chain runs on the dongle's own noise figure.
  terminator   (and terminator_rx) floor within ~1 dB of baseline: the antenna delivers no more noise than a resistor, i.e. the chain is
               receiver-noise-limited (weak signals are lost). Several dB lower: the antenna is alive.
               Comb lines that stay with the terminator are generated in the receiver/LaNA/USB, not picked up.
  no_bpf       baseline vs no_bpf floor and signal levels: the filter's insertion loss, and what it keeps out.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import pwd
import signal
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable

import numpy as np

UTC = dt.timezone.utc
BROKER = "http://127.0.0.1:8751"
HOME = pathlib.Path("/home/tommy")
CFG = HOME / ".config/starlab"
IQ_RATE, IQ_S = 2_048_000, 10.0
SWEEP = {"bin_hz": 25_000, "seconds": 10.0, "crop": 0.3}
COMB_STEP_HZ = 750_000
DOWNLINKS_HZ = {"ISS 145.800": 145_800_000, "SONATE-2 145.825": 145_825_000, "AO-73 145.935": 145_935_000}
BOOKING_GUARD_MIN = 45

RECEIVERS: dict[str, dict[str, Any]] = {
    "OBS-R05": {"gain_db": 25.4, "watch": "sats2m", "iq_hz": 145_620_000, "sweep_hz": (140_000_000, 175_000_000),
                "chain": "M2 Eggbeater 135-150 > 2 m band-pass > LaNA (own USB power) > NESDR SMArt v5",
                "configs": ["baseline", "lna_off", "terminator", "no_bpf"]},
    "OBS-R02": {"gain_db": 44.5, "watch": "piratewatch", "iq_hz": 250_120_000, "sweep_hz": (225_000_000, 300_000_000),
                "chain": "Trivec Avant AV2055-3 > 230-297 MHz band-pass > OBS-R02 (no LNA)",
                "configs": ["baseline", "terminator_rx"]},
    "OBS-R09": {"gain_db": 40.2, "watch": "rflog", "iq_hz": 145_620_000, "sweep_hz": (140_000_000, 175_000_000),
                "chain": "discone > LaNA (external power) > OBS-R09",
                "configs": ["baseline", "lna_off", "terminator"]},
}
ASK = {
    "baseline": "{rx} as wired: antenna connected, LaNA powered (LED on).",
    "lna_off": "{rx}: unpower the LaNA (unplug its supply), leave its input and output connected.",
    "terminator": "{rx}: LaNA powered again; take the antenna/filter cable off the LaNA input and put the 50 ohm "
                  "terminator on it.",
    "terminator_rx": "{rx}: take the band-pass output cable off the receiver's antenna input and put the 50 ohm "
                     "terminator on the receiver itself.",
    "no_bpf": "{rx}: terminator off; take the 2 m band-pass out and connect the antenna straight to the LaNA input "
              "(LaNA powered).",
    "restore": "{rx}: put it back exactly as wired (antenna, filter, LaNA powered).",
}


class Stop(Exception):
    pass


def say(msg: str) -> None:
    print(f"{dt.datetime.now(UTC):%H:%M:%SZ}  {msg}", flush=True)


# ------------------------------------------------------------------ HTTP
def call(url: str, token: str, method: str = "GET", body: dict[str, Any] | None = None, raw: bool = False,
         timeout: float = 120) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = r.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode(errors="replace")
        raise Stop(f"{method} {url.split('/v1/')[0]}/v1/{url.split('/v1/')[-1].split('/')[0]}...: HTTP {exc.code} "
                   f"{detail}") from None
    return out if raw else json.loads(out or b"null")


def broker_token() -> str:
    from aobs.config import load_config
    path = load_config("/etc/starlab/starlab.toml").section("broker")["token_file"]
    return pathlib.Path(path).read_text().strip()


# ------------------------------------------------------------------ the watches that hold each receiver
class Holder:
    """Take a receiver away from its watch and give it back as it was."""

    def __init__(self, kind: str, token: str):
        self.kind, self.token = kind, token
        self.restore: Callable[[], None] | None = None
        if kind == "sats2m":
            from aobs.sats2m.config import load
            self.url = f"http://127.0.0.1:{load(str(CFG / 'sats2m.toml')).control_port}/v1/sats2m"
        elif kind == "rflog":
            from aobs.rflog.config import load
            self.url = f"http://127.0.0.1:{load(str(CFG / 'rflog.toml')).control_port}/v1/rflog"
        else:
            from aobs.piratewatch.config import load
            s = load(CFG / "piratewatch.toml")
            self.url = f"http://{s.control_host}:{s.control_port}/v1/piratewatch"

    def status(self) -> dict[str, Any]:
        return call(self.url, self.token)

    def take(self) -> None:
        if self.kind == "sats2m":
            before = (self.status().get("settings") or {}).get("idle_aprs", True)
            if before:
                call(f"{self.url}/settings", self.token, "POST", {"idle_aprs": False})
                self.restore = lambda: call(f"{self.url}/settings", self.token, "POST", {"idle_aprs": True})
            say(f"2m Sats: idle APRS {'turned off' if before else 'was already off'}")
        elif self.kind == "rflog":
            before = self.status().get("owner")
            if before != "none":
                call(f"{self.url}/owner", self.token, "POST", {"owner": "none"})
                self.restore = lambda: call(f"{self.url}/owner", self.token, "POST", {"owner": before})
            say(f"RF log: owner {before} -> none")
        else:
            was_released = bool(self.status().get("released"))
            if not was_released:
                # timed, so the watch comes back on its own even if this script dies hard
                call(f"{self.url}/release", self.token, "POST", {"minutes": 60})
                self.restore = lambda: call(f"{self.url}/resume", self.token, "POST", {})
            say(f"pirate watch: {'already released' if was_released else 'released (60 min at most)'}")

    def give_back(self) -> None:
        if self.restore is not None:
            try:
                self.restore()
                say(f"{self.kind}: handed back")
            except Exception as exc:  # noqa: BLE001
                say(f"!! {self.kind}: could not hand back ({exc}); do it from its page")
            self.restore = None


# ------------------------------------------------------------------ schedule
def booking_soon(token: str, rx: str, minutes: float) -> str | None:
    now = dt.datetime.now(UTC)
    jobs = call(f"{BROKER}/v1/jobs?receiver={rx}&hours_back=1&hours_ahead=3", token)
    for j in (jobs.get("jobs", jobs) if isinstance(jobs, dict) else jobs):
        if j.get("status") not in ("scheduled", "preparing", "recording"):
            continue
        a = dt.datetime.fromisoformat(str(j["reservation_start"]).replace("Z", "+00:00"))
        b = dt.datetime.fromisoformat(str(j["reservation_end"]).replace("Z", "+00:00"))
        a, b = (x if x.tzinfo else x.replace(tzinfo=UTC) for x in (a, b))
        if a - dt.timedelta(minutes=minutes) < now < b:
            return f"{j.get('job_name')} on {rx} reserved from {a:%H:%M}Z"
    return None


# ------------------------------------------------------------------ analysis
def comb_lines(center_hz: int, half: int = 880_000) -> list[int]:
    """Multiples of 750 kHz inside the usable IQ band (more than 20 kHz from the DC spike)."""
    n0, n1 = -(-(center_hz - half) // COMB_STEP_HZ), (center_hz + half) // COMB_STEP_HZ
    return [n * COMB_STEP_HZ for n in range(n0, n1 + 1) if abs(n * COMB_STEP_HZ - center_hz) > 20_000]


def iq_stats(path: pathlib.Path, center_hz: int, nfft: int = 8192) -> dict[str, Any]:
    raw = np.fromfile(path, dtype=np.uint8)
    raw = raw[: len(raw) // (2 * nfft) * 2 * nfft]
    x = (raw.astype(np.float32) - 127.4) / 127.5
    z = x[0::2] + 1j * x[1::2]
    clip = float(np.mean((raw == 0) | (raw == 255)))
    rms_dbfs = float(10 * np.log10(np.mean(np.abs(z) ** 2) + 1e-20))
    win = np.hanning(nfft).astype(np.float32)
    seg = z.reshape(-1, nfft)
    psd = np.fft.fftshift((np.abs(np.fft.fft(seg * win, axis=1)) ** 2).mean(axis=0))
    psd /= (win ** 2).sum() * IQ_RATE                              # dBFS/Hz
    f = center_hz + (np.arange(nfft) - nfft // 2) * IQ_RATE / nfft
    inner = (np.abs(f - center_hz) < 800_000) & (np.abs(f - center_hz) > 20_000)
    db = 10 * np.log10(psd + 1e-30)
    floor = float(np.median(db[inner]))

    def line(hz: float, half: float = 3_000) -> float:
        m = np.abs(f - hz) <= half
        return round(float(db[m].max() - floor), 1) if m.any() else float("nan")

    spurs = []
    order = np.argsort(db)[::-1]
    for k in order:
        if not inner[k] or db[k] - floor < 10:
            break
        if all(abs(f[k] - s[0]) > 10_000 for s in spurs):
            spurs.append((float(f[k]), float(db[k] - floor)))
        if len(spurs) >= 10:
            break
    return {"floor_dbfs_hz": round(floor, 2), "rms_dbfs": round(rms_dbfs, 1), "clip_frac": clip,
            "comb_db": {f"{h / 1e6:.3f}": line(h) for h in comb_lines(center_hz)},
            "downlinks_db": {k: line(h) for k, h in DOWNLINKS_HZ.items() if abs(h - center_hz) < 880_000},
            "spurs": [{"mhz": round(a / 1e6, 4), "db_over_floor": round(b, 1)} for a, b in spurs],
            "_psd": (f, db)}


def sweep_stats(path: pathlib.Path) -> dict[str, Any]:
    from aobs.coordination.radio import parse_rtl_power
    bins = parse_rtl_power(path.read_text())
    if not bins:
        return {"bins": 0}
    hz = np.array([b[0] for b in bins], float)
    db = np.array([b[1] for b in bins], float)
    med = float(np.median(db))
    top = []
    for k in np.argsort(db)[::-1]:
        if all(abs(hz[k] - t[0]) > 200_000 for t in top):
            top.append((float(hz[k]), float(db[k] - med)))
        if len(top) >= 8:
            break
    return {"bins": int(len(hz)), "median_db": round(med, 1),
            "strongest": [{"mhz": round(a / 1e6, 3), "db_over_median": round(b, 1)} for a, b in top], "_sw": (hz, db)}


# ------------------------------------------------------------------ the run
def capture(token: str, lease: str, out: pathlib.Path, rx: str, cfg: str, gain: float) -> dict[str, Any]:
    spec = RECEIVERS[rx]
    call(f"{BROKER}/v1/lease/{lease}/renew", token, "POST", {"ttl_s": 600})
    iq = call(f"{BROKER}/v1/lease/{lease}/iq", token, "POST",
              {"freq_hz": spec["iq_hz"], "sample_rate": IQ_RATE, "seconds": IQ_S, "gain_db": gain}, timeout=90)
    p_iq = out / f"{rx}_{cfg}.cu8"
    p_iq.write_bytes(call(f"{BROKER}/v1/captures/{iq['file']}", token, raw=True, timeout=120))
    sw = call(f"{BROKER}/v1/lease/{lease}/sweep", token, "POST", {**SWEEP, "start_hz": spec["sweep_hz"][0], "stop_hz": spec["sweep_hz"][1], "gain_db": gain}, timeout=120)
    p_sw = out / f"{rx}_{cfg}_sweep.csv"
    p_sw.write_bytes(call(f"{BROKER}/v1/captures/{sw['file']}", token, raw=True))
    r = {"receiver": rx, "config": cfg, "gain_db": gain, "at": dt.datetime.now(UTC).isoformat(timespec="seconds"),
         "iq_hz": spec["iq_hz"], "iq": iq_stats(p_iq, spec["iq_hz"]), "sweep": sweep_stats(p_sw), "files": [p_iq.name, p_sw.name]}
    say(f"  {cfg:10} floor {r['iq']['floor_dbfs_hz']:7.2f} dBFS/Hz  rms {r['iq']['rms_dbfs']:6.1f} dBFS  "
        f"clip {r['iq']['clip_frac']:.1e}  comb {r['iq']['comb_db']}")
    return r


def ask(prompt: str) -> str:
    while True:
        a = input(f"\n>>> {prompt}\n    Enter when done, s = skip this one, q = stop: ").strip().lower()
        if a in ("", "s", "q"):
            return a


def run_receiver(token: str, rx: str, spec: dict[str, Any], out: pathlib.Path, gain: float) -> list[dict[str, Any]]:
    why = booking_soon(token, rx, BOOKING_GUARD_MIN)
    if why:
        say(f"skipping {rx}: {why}")
        return []
    say(f"== {rx}: {spec['chain']}  (gain {gain} dB)")
    holder = Holder(spec["watch"], token)
    results, lease = [], None
    try:
        holder.take()
        deadline = time.monotonic() + 90
        while True:
            try:
                lease = call(f"{BROKER}/v1/lease", token, "POST",
                             {"owner": "chain-test", "purpose": "signal-chain bench test (LaNA, terminator, BPF)",
                              "ttl_s": 600, "receiver": rx})["token"]
                break
            except Stop as exc:
                if "leased by" not in str(exc) or time.monotonic() > deadline:
                    raise
                time.sleep(3)
        say(f"{rx} leased")
        for cfg in spec["configs"]:
            a = ask(ASK[cfg].format(rx=rx))
            if a == "q":
                raise KeyboardInterrupt
            if a == "s":
                continue
            results.append(capture(token, lease, out, rx, cfg, gain))
        ask(ASK["restore"].format(rx=rx))
    finally:
        if lease:
            try:
                call(f"{BROKER}/v1/lease/{lease}", token, "DELETE")
                say(f"{rx} lease released")
            except Exception as exc:  # noqa: BLE001
                say(f"!! {rx}: lease release failed ({exc}); it expires on its own within 10 min")
        holder.give_back()
    return results


def report(results: list[dict[str, Any]], out: pathlib.Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rxs = list(dict.fromkeys(r["receiver"] for r in results))
    lines = ["# Signal-chain bench test", "", f"{dt.datetime.now(UTC):%Y-%m-%d %H:%MZ}. IQ {IQ_RATE / 1e6:.3f} MS/s, {IQ_S:.0f} s at the "
             "receiver's fixed gain; sweeps in 25 kHz bins.", "",
             "| receiver | config | IQ centre MHz | floor dBFS/Hz | vs baseline | rms dBFS | clip | 750 kHz comb lines "
             "(dB over floor) | strongest in the sweep (dB over median) |", "|---|---|---|---|---|---|---|---|---|"]
    fig, axes = plt.subplots(len(rxs), 1, figsize=(13, 4 * len(rxs)), squeeze=False)
    fig2, axes2 = plt.subplots(len(rxs), 1, figsize=(13, 4 * len(rxs)), squeeze=False)
    for i, rx in enumerate(rxs):
        mine = [r for r in results if r["receiver"] == rx]
        base = next((r["iq"]["floor_dbfs_hz"] for r in mine if r["config"] == "baseline"), None)
        for r in mine:
            q = r["iq"]
            d = "" if base is None or r["config"] == "baseline" else f"{q['floor_dbfs_hz'] - base:+.1f}"
            top = ", ".join(f"{t['mhz']} (+{t['db_over_median']})" for t in r["sweep"].get("strongest", [])[:3])
            comb = ", ".join(f"{k} {v}" for k, v in q["comb_db"].items())
            lines.append(f"| {rx} | {r['config']} | {r['iq_hz'] / 1e6:.3f} | {q['floor_dbfs_hz']} | {d} | {q['rms_dbfs']} | {q['clip_frac']:.1e} "
                         f"| {comb} | {top} |")
            f, db = q.pop("_psd")
            axes[i][0].plot(f / 1e6, db, lw=0.5, label=r["config"])
            sw = r["sweep"].pop("_sw", None)
            if sw is not None:
                axes2[i][0].plot(sw[0] / 1e6, sw[1], lw=0.6, label=r["config"])
        for ax, t in ((axes[i][0], "IQ spectrum (dBFS/Hz)"), (axes2[i][0], "sweep (dB)")):
            ax.set_title(f"{rx}: {t}")
            ax.legend(fontsize=8)
            ax.grid(alpha=0.3)
        for h in comb_lines(mine[0]["iq_hz"]):
            axes[i][0].axvline(h / 1e6, color="grey", ls=":", lw=0.6)
    axes[-1][0].set_xlabel("MHz")
    axes2[-1][0].set_xlabel("MHz")
    fig.tight_layout()
    fig.savefig(out / "floors.png", dpi=90)
    fig2.tight_layout()
    fig2.savefig(out / "sweeps.png", dpi=90)
    lines += ["", "Reading it: see the top of scripts/chain_test.py (LaNA off >= 10 dB lower = amplifying; terminator "
              "within ~1 dB of baseline = receiver-noise-limited; comb lines that stay with the terminator are made "
              "inside the chain)."]
    (out / "report.md").write_text("\n".join(lines) + "\n")
    (out / "report.json").write_text(json.dumps(results, indent=1, default=float))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--only", default="", help="comma-separated receivers (default: OBS-R05,OBS-R02,OBS-R09)")
    ap.add_argument("--out", default="")
    ap.add_argument("--gain", action="append", default=[], metavar="RX=DB", help="override a receiver's gain")
    ap.add_argument("--dry-run", action="store_true", help="check the schedule and the watches; touch nothing")
    a = ap.parse_args()
    if os.geteuid() != 0:
        print("run it with sudo (it reads the broker token)", file=sys.stderr)
        return 2
    rxs = [x.strip() for x in a.only.split(",") if x.strip()] or list(RECEIVERS)
    bad = [x for x in rxs if x not in RECEIVERS]
    if bad:
        print(f"unknown receiver(s): {bad}; known: {list(RECEIVERS)}", file=sys.stderr)
        return 2
    gains = {rx: RECEIVERS[rx]["gain_db"] for rx in rxs}
    for g in a.gain:
        k, _, v = g.partition("=")
        gains[k] = float(v)
    token = broker_token()
    if a.dry_run:
        for rx in rxs:
            h = Holder(RECEIVERS[rx]["watch"], token)
            st = h.status()
            say(f"{rx}: {booking_soon(token, rx, BOOKING_GUARD_MIN) or 'no booking within 45 min'}; "
                f"{RECEIVERS[rx]['watch']} answers ({', '.join(sorted(st)[:6])}...)")
        return 0
    tommy = pwd.getpwnam("tommy")
    out = pathlib.Path(a.out or HOME / f"chain-test-{dt.datetime.now(UTC):%Y%m%dT%H%MZ}")
    out.mkdir(parents=True, exist_ok=True)

    def on_hup(*_: Any) -> None:
        raise KeyboardInterrupt
    signal.signal(signal.SIGHUP, on_hup)
    signal.signal(signal.SIGTERM, on_hup)
    results: list[dict[str, Any]] = []
    try:
        for rx in rxs:
            results += run_receiver(token, rx, RECEIVERS[rx], out, gains[rx])
    except KeyboardInterrupt:
        say("stopped; everything taken has been handed back")
    except Stop as exc:
        say(f"STOPPED: {exc}")
    finally:
        if results:
            report(results, out)
        for p in [out, *out.iterdir()]:
            os.chown(p, tommy.pw_uid, tommy.pw_gid)
    say(f"results in {out}" + (" (report.md, floors.png, sweeps.png)" if results else " (nothing captured)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
