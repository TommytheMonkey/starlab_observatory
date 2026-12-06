"""What the API answers: the JSON each tab of the page reads. Pure functions of the store and query parameters.

Time ranges (`range_of`): range=1h|24h|7d|30d|all, or from=/to= (ISO); hourly buckets up to 2 days, daily above.
"Packet" views say so: everything here except `noise` is derived from decoded packets, not measured spectrum.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
from typing import Any

from . import climate, health, normalize, registry
from .store import Store, device_view, hour_key, iso, parse

UTC = dt.timezone.utc
RANGES = {"1h": dt.timedelta(hours=1), "24h": dt.timedelta(hours=24), "7d": dt.timedelta(days=7),
          "30d": dt.timedelta(days=30)}
PAGE_MAX = 500


class BadRequest(ValueError):
    pass


def _one(q: dict[str, list[str]], name: str, default: str | None = None) -> str | None:
    v = q.get(name)
    return v[0] if v else default


def _int(q: dict[str, list[str]], name: str, default: int, lo: int, hi: int) -> int:
    v = _one(q, name)
    if v is None or v == "":
        return default
    try:
        return max(lo, min(hi, int(v)))
    except ValueError:
        raise BadRequest(f"{name} must be a number") from None


def range_of(q: dict[str, list[str]], now: dt.datetime, default: str = "24h") -> tuple[dt.datetime, dt.datetime, str]:
    r = _one(q, "range", default) or default
    to = parse(_one(q, "to")) or now
    if _one(q, "from"):
        frm = parse(_one(q, "from"))
        if frm is None:
            raise BadRequest("from must be an ISO time")
        r = "custom"
    elif r == "all":
        frm = dt.datetime(2000, 1, 1, tzinfo=UTC)
    elif r in RANGES:
        frm = to - RANGES[r]
    else:
        raise BadRequest("range must be 1h, 24h, 7d, 30d or all (or from=/to=)")
    if frm >= to:
        raise BadRequest("from must be before to")
    return frm, to, r


def _bucket(frm: dt.datetime, to: dt.datetime) -> str:
    return "hour" if to - frm <= dt.timedelta(days=2) else "day"


# ------------------------------------------------------------------ overview
def overview(st: Store, q: dict[str, list[str]], now: dt.datetime) -> dict[str, Any]:
    today = parse(_one(q, "today")) or now.replace(hour=0, minute=0, second=0, microsecond=0)
    h1, h24 = iso(now - dt.timedelta(hours=1)), iso(now - dt.timedelta(hours=24))
    c = st.one("SELECT COUNT(*) AS total, SUM(last_seen>=?) AS h1, SUM(last_seen>=?) AS h24, SUM(first_seen>=?) AS new_today,"
               " SUM(ownership!='') AS yours, SUM(monitor=1) AS monitored FROM devices", (h1, h24, iso(today))) or {}
    p = st.one("SELECT COALESCE(SUM(packets),0) AS packets, COALESCE(SUM(transmissions),0) AS tx, COUNT(*) AS protocols,"
               " SUM(first_seen>=?) AS new_protocols FROM protocols", (iso(today),)) or {}
    rate5 = st.one("SELECT COUNT(*) AS n FROM packets WHERE at>=?", (iso(now - dt.timedelta(minutes=5)),))["n"]
    rate1h = st.one("SELECT COUNT(*) AS n FROM packets WHERE at>=?", (h1,))["n"]
    bands = st.q("SELECT band, SUM(packets) AS packets, COUNT(DISTINCT model) AS protocols FROM hourly WHERE hour>=? "
                 "AND band!='' GROUP BY band ORDER BY packets DESC", (hour_key(now - dt.timedelta(hours=24)),))
    strongest = [device_view(r) for r in st.q(
        "SELECT * FROM devices WHERE last_seen>=? AND rssi_last IS NOT NULL ORDER BY rssi_last DESC LIMIT 5", (h1,))]
    cats = st.q("SELECT category, COUNT(*) AS n FROM devices GROUP BY category ORDER BY n DESC")
    disc = st.q("SELECT * FROM discoveries WHERE state='new' ORDER BY id DESC LIMIT 6")
    unread = st.one("SELECT COUNT(*) AS n FROM discoveries WHERE state='new'")["n"]
    recent = [_packet(r) for r in st.q("SELECT * FROM packets ORDER BY id DESC LIMIT 8")]
    strip = st.q("SELECT hour, SUM(packets) AS packets, SUM(transmissions) AS tx FROM hourly WHERE hour>=? GROUP BY hour",
                 (hour_key(now - dt.timedelta(hours=23)),))
    by_hour = {r["hour"]: r for r in strip}
    hours = [hour_key(now - dt.timedelta(hours=23 - i)) for i in range(24)]
    return {"at": iso(now), "derived_from": "decoded packets",
            "devices": {"total": c.get("total") or 0, "active_1h": c.get("h1") or 0, "active_24h": c.get("h24") or 0,
                        "new_today": c.get("new_today") or 0, "yours": c.get("yours") or 0,
                        "monitored": c.get("monitored") or 0},
            "packets_total": p.get("packets") or 0, "transmissions_total": p.get("tx") or 0,
            "protocols": p.get("protocols") or 0, "new_protocols_today": p.get("new_protocols") or 0,
            "rate_per_min_5m": round(rate5 / 5, 2), "rate_per_hour": rate1h,
            "active_bands": bands, "strongest": strongest,
            "categories": [{**r, "label": registry.category_label(r["category"])} for r in cats],
            "discoveries": disc, "unread_discoveries": unread, "recent": recent,
            "strip": [{"hour": h, "packets": (by_hour.get(h) or {}).get("packets") or 0,
                       "transmissions": (by_hour.get(h) or {}).get("tx") or 0} for h in hours],
            "receivers": receivers(st, now)["receivers"]}


# ------------------------------------------------------------------ devices
SORTS = {"last_seen": "last_seen DESC", "first_seen": "first_seen DESC", "packets": "packets DESC",
         "rssi": "rssi_last DESC", "model": "model, native_id", "name": "COALESCE(name, model)"}


def devices(st: Store, q: dict[str, list[str]], now: dt.datetime) -> dict[str, Any]:
    where, args = ["1=1"], []
    if _one(q, "q"):
        like = f"%{_one(q, 'q')[:80]}%"
        where.append("(key LIKE ? OR model LIKE ? OR name LIKE ? OR notes LIKE ? OR protocol LIKE ?)")
        args += [like] * 5
    for col in ("category", "model", "band", "ownership", "receiver"):
        v = _one(q, col)
        if v is not None and v != "*":
            where.append(f"{col}=?")
            args.append(v)
    active = _one(q, "active")
    if active in RANGES:
        where.append("last_seen>=?")
        args.append(iso(now - RANGES[active]))
    if _one(q, "monitor") == "1":
        where.append("monitor=1")
    sort = SORTS.get(_one(q, "sort", "last_seen") or "last_seen")
    if not sort:
        raise BadRequest("unknown sort")
    limit = _int(q, "limit", 100, 1, PAGE_MAX)
    offset = _int(q, "offset", 0, 0, 10**7)
    w = " AND ".join(where)
    total = st.one(f"SELECT COUNT(*) AS n FROM devices WHERE {w}", args)["n"]
    rows = st.q(f"SELECT * FROM devices WHERE {w} ORDER BY {sort} LIMIT ? OFFSET ?", [*args, limit, offset])
    out = []
    for r in rows:
        d = device_view(r)
        d["status"] = activity_status(d, now)
        out.append(d)
    return {"total": total, "offset": offset, "limit": limit, "devices": out,
            "facets": {"category": st.q("SELECT category AS v, COUNT(*) AS n FROM devices GROUP BY category ORDER BY n DESC"),
                       "model": st.q("SELECT model AS v, COUNT(*) AS n FROM devices GROUP BY model ORDER BY n DESC"),
                       "band": st.q("SELECT band AS v, COUNT(*) AS n FROM devices WHERE band IS NOT NULL AND band!='' "
                                    "GROUP BY band ORDER BY n DESC"),
                       "receiver": st.q("SELECT receiver AS v, COUNT(*) AS n FROM devices GROUP BY receiver")}}


def activity_status(d: dict[str, Any], now: dt.datetime) -> str:
    """active: heard within 2 intervals (or 10 min); recent: within 24 h; idle otherwise."""
    last = parse(d.get("last_seen"))
    if not last:
        return "idle"
    age = (now - last).total_seconds()
    if age <= max(600.0, 2 * (d.get("interval_s") or 0)):
        return "active"
    return "recent" if age <= 86400 else "idle"


def device_detail(st: Store, device_id: int, q: dict[str, list[str]], now: dt.datetime) -> dict[str, Any] | None:
    d = st.device(device_id)
    if not d:
        return None
    row = st.one("SELECT last_raw, gaps FROM devices WHERE id=?", (device_id,)) or {}
    d["status"] = activity_status(d, now)
    d["last_raw"] = json.loads(row.get("last_raw") or "{}")
    d["gaps"] = json.loads(row.get("gaps") or "[]")
    d["protocol_info"] = registry.describe(d["model"])
    d["fields"] = [registry.field_info(k, d["model"]) for k in d["telemetry"]]
    rx = st.one("SELECT * FROM receivers WHERE name=?", (d.get("receiver"),))
    d["hardware"] = rx
    d["telemetry_fields"] = [r["field"] for r in st.q(
        "SELECT DISTINCT field FROM telemetry WHERE device_id=? ORDER BY field", (device_id,))]
    d["packets_kept"] = st.one("SELECT COUNT(*) AS n, MIN(at) AS first FROM packets WHERE device_id=?", (device_id,))
    d["discoveries"] = st.q("SELECT * FROM discoveries WHERE device_id=? ORDER BY id DESC LIMIT 20", (device_id,))
    frm, to, r = range_of(q, now, "7d")
    if d["authorized"]:
        d["timeline"] = st.q(
            "SELECT substr(at,1,13) AS hour, COUNT(*) AS packets, SUM(repeat=0) AS transmissions, AVG(rssi) AS rssi "
            "FROM packets WHERE device_id=? AND at>=? AND at<? GROUP BY hour ORDER BY hour", (device_id, iso(frm), iso(to)))
    else:
        d["timeline"] = None        # third-party: no per-device history beyond the short packet window
    d["signal"] = st.q("SELECT at, rssi, snr, freq_mhz FROM packets WHERE device_id=? AND at>=? AND at<? "
                       "AND rssi IS NOT NULL ORDER BY id DESC LIMIT 2000", (device_id, iso(frm), iso(to)))[::-1]
    d["range"] = {"from": iso(frm), "to": iso(to), "name": r}
    return d


def telemetry_series(st: Store, device_id: int, q: dict[str, list[str]], now: dt.datetime) -> dict[str, Any]:
    frm, to, r = range_of(q, now, "7d")
    fields = [f for f in (q.get("field") or []) if f][:12]
    if not fields:
        fields = [x["field"] for x in st.q("SELECT DISTINCT field FROM telemetry WHERE device_id=?", (device_id,))]
    out = {}
    d = st.device(device_id) or {}
    for f in fields:
        rows = st.q("SELECT at, value FROM telemetry WHERE device_id=? AND field=? AND at>=? AND at<? ORDER BY at",
                    (device_id, f, iso(frm), iso(to)))
        if len(rows) > 2000:                                     # thin evenly for the chart
            step = len(rows) / 2000
            rows = [rows[int(i * step)] for i in range(2000)]
        out[f] = {"info": registry.field_info(f, d.get("model", "")), "points": [[x["at"], x["value"]] for x in rows]}
    return {"device_id": device_id, "from": iso(frm), "to": iso(to), "range": r, "series": out,
            "authorized": bool(d.get("authorized"))}


# ------------------------------------------------------------------ packets
def _packet(r: dict[str, Any]) -> dict[str, Any]:
    p = dict(r)
    p["raw"] = json.loads(p.get("raw") or "{}")
    p["category_label"] = registry.category_label(p.get("category") or "unknown")
    return p


def _packet_filter(q: dict[str, list[str]], now: dt.datetime) -> tuple[str, list[Any]]:
    where, args = ["1=1"], []
    for col in ("model", "band", "receiver", "category", "modulation"):
        v = _one(q, col)
        if v:
            where.append(f"p.{col}=?")
            args.append(v)
    if _one(q, "device"):
        where.append("p.device_id=?")
        args.append(_int(q, "device", 0, 0, 2**62))
    if _one(q, "q"):
        where.append("(p.raw LIKE ? OR p.model LIKE ?)")
        args += [f"%{_one(q, 'q')[:80]}%"] * 2
    if _one(q, "range") or _one(q, "from"):
        frm, to, _ = range_of(q, now)
        where += ["p.at>=?", "p.at<?"]
        args += [iso(frm), iso(to)]
    if _one(q, "after"):
        where.append("p.id>?")
        args.append(_int(q, "after", 0, 0, 2**62))
    if _one(q, "before"):
        where.append("p.id<?")
        args.append(_int(q, "before", 0, 0, 2**62))
    if _one(q, "repeats") == "0":
        where.append("p.repeat=0")
    return " AND ".join(where), args


def packets(st: Store, q: dict[str, list[str]], now: dt.datetime) -> dict[str, Any]:
    w, args = _packet_filter(q, now)
    limit = _int(q, "limit", 100, 1, PAGE_MAX)
    order = "ASC" if _one(q, "after") else "DESC"
    rows = st.q(f"SELECT p.*, d.name AS device_name, d.ownership FROM packets p LEFT JOIN devices d ON d.id=p.device_id "
                f"WHERE {w} ORDER BY p.id {order} LIMIT ?", [*args, limit])
    if order == "ASC":
        rows.reverse()
    out = [_packet(r) for r in rows]
    last = st.one("SELECT MAX(id) AS id FROM packets")
    return {"packets": out, "last_id": (last or {}).get("id") or 0,
            "retention": {"others_days": st.s.packets_days_other, "yours_days": st.s.packets_days_owned}}


def export(st: Store, q: dict[str, list[str]], now: dt.datetime) -> tuple[str, bytes, str]:
    """Owned / authorized devices' packets only, as CSV or JSON. Third-party observations are not exportable."""
    fmt = _one(q, "format", "json")
    if fmt not in ("json", "csv"):
        raise BadRequest("format must be json or csv")
    w, args = _packet_filter(q, now)
    rows = st.q(f"SELECT p.*, d.name AS device_name, d.key AS device_key FROM packets p JOIN devices d ON d.id=p.device_id "
                f"WHERE {w} AND p.owned=1 ORDER BY p.id LIMIT 200000", args)
    name = f"rf-observations-{now.strftime('%Y%m%d-%H%M')}.{fmt}"
    if fmt == "json":
        body = json.dumps([_packet(r) for r in rows], indent=1).encode()
        return name, body, "application/json"
    fields = sorted({k for r in rows for k in json.loads(r["raw"] or "{}")})
    buf = io.StringIO()
    wr = csv.writer(buf)
    head = ["id", "at", "device_key", "device_name", "model", "receiver", "band", "freq_mhz", "modulation", "rssi", "snr"]
    wr.writerow(head + fields)
    for r in rows:
        raw = json.loads(r["raw"] or "{}")
        wr.writerow([_csv_safe(r.get(k)) for k in head] + [_csv_safe(raw.get(f)) for f in fields])
    return name, buf.getvalue().encode(), "text/csv"


def _csv_safe(v: Any) -> Any:
    """Spreadsheet formula injection: a text cell starting with = + - @ is prefixed with '."""
    if isinstance(v, (list, dict)):
        v = json.dumps(v)
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        try:
            float(v)
        except ValueError:
            return "'" + v
    return v


# ------------------------------------------------------------------ spectrum (packet-derived) and measured noise
def spectrum(st: Store, q: dict[str, list[str]], now: dt.datetime) -> dict[str, Any]:
    frm, to, r = range_of(q, now)
    hf, ht = hour_key(frm), hour_key(to)
    rx = _one(q, "receiver")
    rxw, rxa = (" AND receiver=?", [rx]) if rx else ("", [])
    base = f"FROM hourly WHERE hour>=? AND hour<=?{rxw}"
    a = [hf, ht, *rxa]
    by_band = st.q(f"SELECT band, SUM(packets) AS packets, SUM(transmissions) AS transmissions, COUNT(DISTINCT model) AS "
                   f"protocols, MAX(rssi_max) AS rssi_max, SUM(rssi_sum)/NULLIF(SUM(rssi_n),0) AS rssi_avg {base} "
                   f"GROUP BY band ORDER BY band", a)
    bands_cfg = [{**b, "packets": next((x["packets"] for x in by_band if x["band"] == b["name"]), 0)} for b in st.s.bands]
    freq = st.q(f"SELECT freq_bin, SUM(packets) AS packets, COUNT(DISTINCT model) AS protocols {base} AND freq_bin>=0 "
                f"GROUP BY freq_bin ORDER BY freq_bin", a)
    proto_band = st.q(f"SELECT band, model, category, SUM(packets) AS packets {base} GROUP BY band, model "
                      f"ORDER BY band, packets DESC", a)
    mods = st.q(f"SELECT modulation, SUM(packets) AS packets {base} GROUP BY modulation ORDER BY packets DESC", a)
    bucket = _bucket(frm, to)
    tcol = "hour" if bucket == "hour" else "substr(hour,1,10)"
    heat = st.q(f"SELECT {tcol} AS t, freq_bin, SUM(packets) AS packets {base} AND freq_bin>=0 GROUP BY t, freq_bin", a)
    tz = _int(q, "tz", 0, -840, 840)               # browser offset in minutes east of UTC, for local hours/weekdays
    hourly_rows = st.q(f"SELECT hour, SUM(packets) AS packets {base} GROUP BY hour", a)
    by_hod, by_dow = [0] * 24, [0] * 7
    for row in hourly_rows:
        t = dt.datetime.strptime(row["hour"], "%Y-%m-%dT%H").replace(tzinfo=UTC) + dt.timedelta(minutes=tz)
        by_hod[t.hour] += row["packets"]
        by_dow[t.weekday()] += row["packets"]
    rssi = st.q(f"SELECT bucket, SUM(n) AS n FROM rssi_hist WHERE hour>=? AND hour<=?{rxw} GROUP BY bucket ORDER BY bucket", a)
    per_rx = st.q(f"SELECT receiver, SUM(packets) AS packets, SUM(transmissions) AS transmissions, COUNT(DISTINCT model) "
                  f"AS protocols, SUM(rssi_sum)/NULLIF(SUM(rssi_n),0) AS rssi_avg FROM hourly WHERE hour>=? AND hour<=? "
                  f"GROUP BY receiver", [hf, ht])
    noise = st.q(f"SELECT t, receiver, freq_mhz, level_sum/n AS level, level_min, level_max FROM noise WHERE t>=? AND t<=?"
                 f"{rxw} ORDER BY t", [frm.strftime('%Y-%m-%dT%H:%M'), to.strftime('%Y-%m-%dT%H:%M'), *rxa])
    return {"from": iso(frm), "to": iso(to), "range": r, "bucket": bucket,
            "note": "Packet activity: decoded transmissions only, counted where rtl_433 reported their frequency. "
                    "It is not a spectrum measurement: undecoded signals, and bands the receiver was not tuned to, "
                    "are invisible. The noise floor is the one measured level (rtl_433's estimate at the tuned "
                    "frequency).",
            "bands": bands_cfg, "by_band": by_band, "by_freq": [{"mhz": x["freq_bin"] / 10, **x} for x in freq],
            "protocol_by_band": proto_band, "modulation": mods,
            "heatmap": [{"t": x["t"], "mhz": x["freq_bin"] / 10, "packets": x["packets"]} for x in heat],
            "hour_of_day": by_hod, "day_of_week": by_dow, "rssi_hist": rssi, "receivers": per_rx, "noise": noise,
            "tz_minutes": tz}


# ------------------------------------------------------------------ history
def analytics(st: Store, q: dict[str, list[str]], now: dt.datetime) -> dict[str, Any]:
    frm, to, r = range_of(q, now, "7d")
    bucket = _bucket(frm, to)
    tcol = "hour" if bucket == "hour" else "substr(hour,1,10)"
    a = [hour_key(frm), hour_key(to)]
    act = st.q(f"SELECT {tcol} AS t, SUM(packets) AS packets, SUM(transmissions) AS transmissions, COUNT(DISTINCT model) "
               f"AS protocols, COUNT(DISTINCT band) AS bands, SUM(rssi_sum)/NULLIF(SUM(rssi_n),0) AS rssi_avg, "
               f"MAX(rssi_max) AS rssi_max FROM hourly WHERE hour>=? AND hour<=? GROUP BY t ORDER BY t", a)
    dev = st.q(f"SELECT {tcol} AS t, MAX(devices) AS devices, SUM(new_devices) AS new_devices FROM "
               f"(SELECT hour, SUM(devices) AS devices, SUM(new_devices) AS new_devices FROM hour_devices "
               f"WHERE hour>=? AND hour<=? GROUP BY hour) GROUP BY t ORDER BY t", a)
    band = st.q(f"SELECT {tcol} AS t, band, SUM(packets) AS packets, SUM(rssi_sum)/NULLIF(SUM(rssi_n),0) AS rssi_avg "
                f"FROM hourly WHERE hour>=? AND hour<=? GROUP BY t, band ORDER BY t", a)
    rx = st.q(f"SELECT {tcol} AS t, receiver, SUM(packets) AS packets FROM hourly WHERE hour>=? AND hour<=? "
              f"GROUP BY t, receiver ORDER BY t", a)
    disc = st.q(f"SELECT substr(at,1,{13 if bucket == 'hour' else 10}) AS t, kind, COUNT(*) AS n FROM discoveries "
                f"WHERE at>=? AND at<? GROUP BY t, kind ORDER BY t", (iso(frm), iso(to)))
    protos = st.q("SELECT model, SUM(packets) AS packets FROM hourly WHERE hour>=? AND hour<=? GROUP BY model "
                  "ORDER BY packets DESC LIMIT 20", a)
    return {"from": iso(frm), "to": iso(to), "range": r, "bucket": bucket, "activity": act, "devices": dev,
            "by_band": band, "by_receiver": rx, "discoveries": disc, "protocols": protos,
            "note": "From hourly aggregates (kept " f"{st.s.hourly_days:g} days); devices per hour counts distinct "
                    "identities in each hour, the daily value is the busiest hour."}


# ------------------------------------------------------------------ protocols
def protocols(st: Store, q: dict[str, list[str]]) -> dict[str, Any]:
    seen = {r["model"]: r for r in st.q("SELECT p.*, (SELECT COUNT(*) FROM devices d WHERE d.model=p.model) AS devices "
                                        "FROM protocols p")}
    out = []
    for model, r in sorted(seen.items(), key=lambda kv: -kv[1]["packets"]):
        out.append({**registry.describe(model), "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                    "packets": r["packets"], "transmissions": r["transmissions"], "devices": r["devices"],
                    "observed": True})
    if _one(q, "all") == "1":                                   # the library entries not heard yet
        for p in registry.PROTOCOLS:
            if not any(_match(p.match, m) for m in seen):
                out.append({**registry.describe(p.match.split("|")[0].replace(".*", "").replace("\\", "")),
                            "name": p.name, "observed": False, "packets": 0, "devices": 0})
    return {"protocols": out, "decoders": registry.decoders(),
            "categories": [{"key": k, "label": v} for k, v in registry.CATEGORIES.items()]}


def _match(pattern: str, model: str) -> bool:
    import re
    return re.fullmatch(pattern, model, flags=re.IGNORECASE) is not None


def protocol(st: Store, model: str) -> dict[str, Any]:
    r = st.one("SELECT * FROM protocols WHERE model=?", (model,))
    d = registry.describe(model)
    devs = [device_view(x) for x in st.q("SELECT * FROM devices WHERE model=? ORDER BY last_seen DESC LIMIT 200", (model,))]
    fields = st.q("SELECT raw FROM packets WHERE model=? ORDER BY id DESC LIMIT 50", (model,))
    keys: dict[str, int] = {}
    for f in fields:
        for k in json.loads(f["raw"] or "{}"):
            keys[k] = keys.get(k, 0) + 1
    d["observed_fields"] = [registry.field_info(k, model) | {"seen": n} for k, n in sorted(keys.items())]
    return {**d, **(r or {}), "devices": devs, "observed": r is not None}


# ------------------------------------------------------------------ the long-term record
def climate_view(st: Store, q: dict[str, list[str]], now: dt.datetime) -> dict[str, Any]:
    frm, to, r = range_of(q, now, "30d")
    rx = _one(q, "receiver")
    return {"range": r, "from": iso(frm), "to": iso(to),
            **climate.view(st, None if r == "all" else frm, to, rx or None)}


# ------------------------------------------------------------------ environmental sensors (the Telemetry tab's cards)
def environment(st: Store, q: dict[str, list[str]], now: dt.datetime) -> dict[str, Any]:
    """A card per device whose last decode carries environmental readings (registry.env_fields), whatever its model.

    Every card: the latest readings (devices.last_telemetry, as the device page already shows), battery, signal,
    interval and whether the reading is current. Only devices marked owned / authorized also get history: their
    last 24 h and daily min / max / average for 30 days, from the telemetry table, which holds nothing else
    (telemetry_days). Days are the browser's (tz, minutes east of UTC). Counters (rain totals) give each day's
    increase instead of min / max / average.
    """
    tz = _int(q, "tz", 0, -840, 840)
    s = st.s
    rows = st.q("SELECT * FROM devices WHERE last_telemetry IS NOT NULL AND category NOT IN "
                f"({','.join('?' * len(s.ephemeral_categories))}) ORDER BY ownership='', last_seen DESC",
                s.ephemeral_categories)
    out = []
    for r in rows:
        d = device_view(r)
        keys = registry.env_fields(d["telemetry"])
        if not keys:
            continue
        tel = d["telemetry"]
        age = (now - parse(d["last_seen"])).total_seconds() if parse(d["last_seen"]) else None
        limit = max(s.env_stale_factor * d["interval_s"], s.env_stale_min_s) if d.get("interval_s") else s.env_stale_default_s
        battery = ("low" if d.get("battery_low") else "ok" if tel.get("battery_ok") in (1, True) else "not reported")
        card = {k: d.get(k) for k in ("id", "key", "name", "model", "native_id", "channel", "category", "category_label",
                                      "ownership", "authorized", "last_seen", "rssi_last", "rssi_avg", "snr_last",
                                      "interval_s", "receiver")}
        card.update({
            "battery": battery,
            "battery_V": tel.get("battery_V") if isinstance(tel.get("battery_V"), (int, float)) else None,
            "age_s": round(age, 1) if age is not None else None,
            "stale_after_s": round(limit, 1),
            "current": age is not None and age <= limit,
            "readings": [{**registry.field_info(k, d["model"]), "kind_env": registry.env_kind(k), "value": tel[k]}
                         for k in keys],
        })
        if d["authorized"]:
            card["history"] = _env_history(st, d["id"], keys, now, tz)
        out.append(card)
    return {"sensors": out, "tz_minutes": tz, "now": iso(now),
            "stale": {"factor": s.env_stale_factor, "min_s": s.env_stale_min_s, "default_s": s.env_stale_default_s}}


def _env_history(st: Store, device_id: int, keys: list[str], now: dt.datetime, tz: int) -> dict[str, Any]:
    day0 = (now + dt.timedelta(minutes=tz)).date() - dt.timedelta(days=29)
    since = dt.datetime.combine(day0, dt.time(), UTC) - dt.timedelta(minutes=tz)     # local midnight 30 days ago
    shift = f"{tz:+d} minutes"
    out: dict[str, Any] = {}
    for k in keys:
        kind = registry.field_info(k)["kind"]
        last24 = st.q("SELECT at, value FROM telemetry WHERE device_id=? AND field=? AND at>=? ORDER BY at",
                      (device_id, k, iso(now - dt.timedelta(hours=24))))
        if len(last24) > 1500:
            step = len(last24) / 1500
            last24 = [last24[int(i * step)] for i in range(1500)]
        days = st.q("SELECT date(at, ?) AS day, MIN(value) AS min, MAX(value) AS max, AVG(value) AS avg, COUNT(*) AS n "
                    "FROM telemetry WHERE device_id=? AND field=? AND at>=? GROUP BY day ORDER BY day",
                    (shift, device_id, k, iso(since)))
        for x in days:
            x["avg"] = round(x["avg"], 3)
        if kind == "counter":       # a running total: the day's increase = the sum of its rises (a reset adds nothing)
            inc: dict[str, float] = {}
            prev = None
            for x in st.q("SELECT date(at, ?) AS day, value FROM telemetry WHERE device_id=? AND field=? AND at>=? "
                          "ORDER BY at", (shift, device_id, k, iso(since))):
                if prev is not None and x["value"] > prev:
                    inc[x["day"]] = inc.get(x["day"], 0.0) + x["value"] - prev
                prev = x["value"]
            for x in days:
                x["increase"] = round(inc.get(x["day"], 0.0), 3)
        out[k] = {"last24h": [[x["at"], x["value"]] for x in last24], "daily": days, "counter": kind == "counter"}
    return out


# ------------------------------------------------------------------ discoveries and receivers
def discoveries(st: Store, q: dict[str, list[str]]) -> dict[str, Any]:
    where, args = ["1=1"], []
    state = _one(q, "state")
    if state in ("new", "ack", "dismissed"):
        where.append("state=?")
        args.append(state)
    elif state != "all":
        where.append("state!='dismissed'")
    for col in ("kind", "severity", "category"):
        if _one(q, col):
            where.append(f"{col}=?")
            args.append(_one(q, col))
    limit = _int(q, "limit", 100, 1, PAGE_MAX)
    before = _int(q, "before", 0, 0, 2**62)
    if before:
        where.append("id<?")
        args.append(before)
    w = " AND ".join(where)
    return {"discoveries": st.q(f"SELECT * FROM discoveries WHERE {w} ORDER BY id DESC LIMIT ?", [*args, limit]),
            "counts": st.q("SELECT state, severity, COUNT(*) AS n FROM discoveries GROUP BY state, severity")}


def receivers(st: Store, now: dt.datetime) -> dict[str, Any]:
    out = []
    for r in st.q("SELECT * FROM receivers ORDER BY name"):
        r = dict(r)
        r["plan"] = json.loads(r.get("plan") or "[]")
        r["rate_per_hour"] = st.one("SELECT COUNT(*) AS n FROM packets WHERE receiver=? AND at>=?",
                                    (r["name"], iso(now - dt.timedelta(hours=1))))["n"]
        r["packets_24h"] = st.one("SELECT COALESCE(SUM(packets),0) AS n FROM hourly WHERE receiver=? AND hour>=?",
                                  (r["name"], hour_key(now - dt.timedelta(hours=24))))["n"]
        r["noise_by_freq"] = st.q("SELECT freq_mhz, SUM(level_sum)/SUM(n) AS level FROM noise WHERE receiver=? AND t>=? "
                                  "GROUP BY freq_mhz ORDER BY freq_mhz",
                                  (r["name"], (now - dt.timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M')))
        if not r.get("last_decode"):
            r["last_decode"] = (st.one("SELECT MAX(at) AS t FROM packets WHERE receiver=?", (r["name"],)) or {}).get("t")
        r["checks"] = health.checks(st, r, now)
        r["health"] = health.summary(r["checks"], r)
        r["problems"] = [c["label"] for c in r["checks"] if c["state"] in ("warn", "bad")]
        out.append(r)
    ret = {k: getattr(st.s, k) for k in ("packets_days_other", "packets_days_owned", "telemetry_days", "hourly_days",
                                         "ephemeral_hours", "forget_days_other", "discoveries_days")}
    hs = {k: getattr(st.s, k) for k in ("baseline_days", "quiet_factor", "noise_rise_db", "noise_fall_db",
                                        "noise_overload_db", "samples_stale_s", "status_stale_s")}
    ret["climate_days"] = st.s.climate_days
    return {"receivers": out, "store": st.size(), "retention": ret, "health_settings": hs}


def unit_convert(field: str, value: float, units: str) -> tuple[float, str]:
    """For tests and exports: rtl_433's unit -> the user's system (metric | imperial)."""
    info = registry.field_info(field)
    u = info["unit"]
    if units == "imperial":
        if u == "°C":
            return round(normalize.c_to_f(value), 2), "°F"
        if u == "kPa":
            return round(normalize.kpa_to_psi(value), 2), "PSI"
        if u == "km/h":
            return round(normalize.kmh_to_mph(value), 2), "mph"
        if u == "mm":
            return round(normalize.mm_to_in(value), 3), "in"
    if units == "metric":
        if u == "°F":
            return round((value - 32) * 5 / 9, 2), "°C"
        if u == "PSI":
            return round(value / 0.1450377377, 1), "kPa"
        if u == "mph":
            return round(value / 0.6213711922, 2), "km/h"
        if u == "in":
            return round(value * 25.4, 1), "mm"
    return value, u
