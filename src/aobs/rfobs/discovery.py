"""The discovery engine: noteworthy changes in the RF environment, each reported once.

Per decode (`on_ingest`):
  new_protocol    a protocol (rtl_433 model) heard for the first time                      notice
  new_device      an identity heard for the first time (not for third-party vehicles)      info
  new_band        the first decode in a monitoring band                                     notice
  new_frequency   the first decode in a 1 MHz slice (not for hopping utility meters)         info
  new_modulation  a modulation never decoded before                                         notice
  unusual         a known device off its usual frequency, changing modulation, sending much
                  faster than usual, or two transmitters sharing its identity               notice (once a day)
  battery_low     battery_ok = 0 from a device marked owned / authorized / monitored         warning (once per episode)

Periodic (`check`):
  silent          a monitored device not heard for max_silence_s (or 4x its interval, at least 15 min)  warning
  feed_down       a receiver feed down for feed_down_alert_s                                critical
  quiet           a connected feed with no decode for quiet_alert_h                         warning

Conditions that end (silent, battery_low, feed_down, quiet) are resolved when they clear, so a later recurrence is
a new event; everything else happens once per dedupe key. Users acknowledge or dismiss in the timeline.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from . import health, registry
from .store import Store, authorized, iso, parse

LOG = logging.getLogger("aobs.rfobs.discovery")


def _name(dev: dict[str, Any]) -> str:
    return dev.get("name") or f"{dev['model']} {dev.get('native_id') or dev.get('channel') or ''}".strip()


def on_ingest(store: Store, r: dict[str, Any], at: dt.datetime) -> list[int]:
    s = store.s
    dev, obs, made = r["device"], r["obs"], []

    def add(*a: Any, **k: Any) -> None:
        i = store.discover(*a, at=at, **k)
        if i:
            made.append(i)

    ephemeral = dev["category"] in s.ephemeral_categories and not authorized(dev.get("ownership")) and not dev["monitor"]
    if r["new_protocol"]:
        add("new_protocol", "notice", "protocol", f"New protocol: {obs.model}",
            f"rtl_433 decoded {obs.model} for the first time ({obs.classification['category_label']}"
            f"{f', {obs.freq_mhz} MHz' if obs.freq_mhz else ''}).", f"protocol:{obs.model}", subject=obs.model)
    if r["new_device"] and not ephemeral:
        add("new_device", "info", "device", f"New device: {_name(dev)}",
            f"{registry.category_label(dev['category'])} · identity by "
            f"{dev['confidence']}{f' · {obs.freq_mhz} MHz' if obs.freq_mhz else ''}.",
            f"device:{dev['key']}", subject=dev["key"], device_id=dev["id"])
    firsts = r["firsts"]
    if firsts.get("band"):
        add("new_band", "notice", "frequency", f"First decode in the {r['band']} band",
            f"{obs.model} at {obs.freq_mhz} MHz.", f"band:{r['band']}", subject=r["band"])
    if firsts.get("freq") and dev["category"] != "utility":
        mhz = round(obs.freq_mhz)
        add("new_frequency", "info", "frequency", f"New operating frequency: {mhz} MHz",
            f"{obs.model} at {obs.freq_mhz} MHz, the first decode within 0.5 MHz of {mhz} MHz.", f"freq:{mhz}",
            subject=str(mhz))
    if firsts.get("modulation"):
        add("new_modulation", "notice", "modulation", f"New modulation: {obs.modulation}",
            f"First {obs.modulation} decode ({obs.model}).", f"mod:{obs.modulation}", subject=obs.modulation)
    before, day = r["before"], at.strftime("%Y-%m-%d")
    if before and not r["new_device"] and not ephemeral and (before.get("packets") or 0) >= 10:
        why = unusual(before, obs, at, s.repeat_window_s)
        if r["collision"]:
            why.append("two transmitters seem to share this identity (different readings within "
                       f"{s.repeat_window_s:g} s)")
        if why:
            add("unusual", "notice", "behaviour", f"Unusual transmission: {_name(dev)}", "; ".join(why) + ".",
                f"unusual:{dev['id']}:{day}", subject=dev["key"], device_id=dev["id"])
    watched = authorized(dev.get("ownership")) or dev["monitor"]
    if watched:
        key = f"battery:{dev['id']}"
        if obs.battery_low:
            add("battery_low", "warning", "battery", f"Low battery: {_name(dev)}",
                "The device reports battery_ok = 0.", key, subject=dev["key"], device_id=dev["id"])
        elif r["obs"].raw.get("battery_ok") in (1, True) and store.is_open(key):
            store.resolve(key, at)
        if store.is_open(f"silent:{dev['id']}"):
            store.resolve(f"silent:{dev['id']}", at)
    return made


def unusual(before: dict[str, Any], obs: Any, at: dt.datetime, repeat_window_s: float) -> list[str]:
    why: list[str] = []
    f, lo, hi = obs.freq_mhz, before.get("freq_min"), before.get("freq_max")
    if f is not None and lo is not None and hi is not None and (f < lo - 0.25 or f > hi + 0.25) \
            and before.get("category") != "utility":
        why.append(f"frequency {f} MHz, outside its usual {lo}-{hi} MHz")
    mods = [m for m in (before.get("modulations") or "").split(",") if m]
    if obs.modulation and mods and obs.modulation not in mods:
        why.append(f"modulation {obs.modulation} instead of {', '.join(mods)}")
    iv, last = before.get("interval_s"), parse(before.get("last_tx_at"))
    if iv and last and iv >= 20:
        gap = (at - last).total_seconds()
        if repeat_window_s < gap < iv * 0.25:
            why.append(f"sent {gap:.0f} s after the last transmission, usually every {iv:.0f} s")
    return why


def silence_limit(dev: dict[str, Any]) -> float:
    if dev.get("max_silence_s"):
        return float(dev["max_silence_s"])
    iv = dev.get("interval_s") or 300.0
    return max(900.0, 4 * float(iv))


def check(store: Store, at: dt.datetime) -> list[int]:
    s, made = store.s, []
    for dev in store.q("SELECT * FROM devices WHERE monitor=1"):
        last = parse(dev["last_seen"])
        if not last:
            continue
        limit = silence_limit(dev)
        silent = (at - last).total_seconds()
        if silent > limit:
            i = store.discover("silent", "warning", "monitoring", f"Not heard: {_name(dev)}",
                               f"Last heard {iso(last)}, {silent / 60:.0f} min ago (limit {limit / 60:.0f} min).",
                               f"silent:{dev['id']}", at, subject=dev["key"], device_id=dev["id"])
            if i:
                made.append(i)
    for rx in store.q("SELECT * FROM receivers"):
        key = f"feed:{rx['name']}"
        down_since = parse(rx.get("disconnected_at"))
        if not rx["connected"] and down_since and (at - down_since).total_seconds() > s.feed_down_alert_s:
            i = store.discover("feed_down", "critical", "receiver", f"Receiver feed down: {rx['name']}",
                               f"No connection to {rx.get('target') or 'the feed'} since {iso(down_since)}"
                               + (f" ({rx['last_error']})" if rx.get("last_error") else "") + ".",
                               key, at, subject=rx["name"])
            if i:
                made.append(i)
        elif rx["connected"] and store.is_open(key):
            store.resolve(key, at)
        if rx["connected"]:
            made += health_discoveries(store, rx, at)
    return made


# A health check that goes warn/bad opens one discovery; it resolves when the check is ok again (and can recur).
# "decodes" keeps the kind "quiet" it always had. "off" and "unknown" never alert: a watch that is off, or a baseline
# still being built, is not a fault (unplugged or idle receivers are normal here).
HEALTH_KINDS = {"service": "watch_error", "sdr": "usb_error", "lease": "lease_lost", "samples": "samples_stalled",
                "hopping": "not_hopping", "decoder": "decoder_stalled", "decodes": "quiet", "noise": "noise_floor",
                "pipeline": "feed_stalled"}
HEALTH_TITLES = {"service": "RF log watch in trouble", "sdr": "USB error", "lease": "Running without a lease",
                 "samples": "No samples", "hopping": "Not hopping", "decoder": "Decoder stalled",
                 "decodes": "No decodes", "noise": "Noise floor changed", "pipeline": "Feed stalled"}


def health_discoveries(store: Store, rx: dict[str, Any], at: dt.datetime) -> list[int]:
    made = []
    for c in health.checks(store, rx, at):
        key = f"{'quiet' if c['key'] == 'decodes' else 'health:' + c['key']}:{rx['name']}"
        if c["state"] in ("warn", "bad"):
            i = store.discover(HEALTH_KINDS[c["key"]], "critical" if c["state"] == "bad" else "warning", "receiver",
                               f"{HEALTH_TITLES[c['key']]}: {rx['name']}", c["detail"], key, at, subject=rx["name"])
            if i:
                made.append(i)
        elif c["state"] == "ok" and store.is_open(key):
            store.resolve(key, at)
    return made
