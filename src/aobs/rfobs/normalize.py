"""One rtl_433 JSON line -> an observation: identity, reception (frequency, modulation, levels) and telemetry.

Identity (`identity()`):
  - protocol + `id` (or ERTSerialNumber) [+ channel]  -> confidence "id": the protocol carries an identifier. Many
    sensors pick a new random id at a battery change, and short ids collide (two neighbours' sensors with the
    same 8-bit id), so it is a strong hint, not proof.
  - protocol + `channel` only                          -> "channel": every sensor of that protocol on that channel
    is one "device" here.
  - neither                                            -> "none": grouped per protocol as one unidentified bucket.

Telemetry keeps rtl_433's own keys and units (storage never converts; the page converts for display).
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any

from . import registry

MAX_TEXT = 64
MAX_FIELDS = 64


@dataclasses.dataclass
class Observation:
    key: str
    model: str
    native_id: str | None
    channel: str | None
    confidence: str                 # id | channel | none
    freq_mhz: float | None
    modulation: str | None
    rssi: float | None
    snr: float | None
    noise: float | None
    telemetry: dict[str, Any]       # numeric/text fields that describe the device's state (not reception)
    raw: dict[str, Any]             # the decode as rtl_433 printed it (cleaned: printable, bounded)
    category: str
    classification: dict[str, Any]
    battery_low: bool
    integrity: str | None


def printable(value: Any, limit: int = MAX_TEXT) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = "".join(ch for ch in str(value) if ch.isprintable()).strip()[:limit]
    return text or None


def level(v: Any, lo: float, hi: float, digits: int = 2) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or math.isinf(v):
        return None
    return round(float(v), digits) if lo <= v <= hi else None


def clean(data: dict[str, Any]) -> dict[str, Any]:
    """A decode as stored: at most MAX_FIELDS keys, printable keys and strings, finite numbers, one level of
    nested lists/dicts kept as bounded JSON-able values (IDM interval lists)."""
    out: dict[str, Any] = {}
    for k, v in list(data.items())[:MAX_FIELDS]:
        key = printable(k, 40)
        if not key:
            continue
        if isinstance(v, bool) or v is None:
            out[key] = v
        elif isinstance(v, (int, float)):
            if isinstance(v, float) and (v != v or math.isinf(v)):
                continue
            out[key] = v
        elif isinstance(v, str):
            out[key] = printable(v, 256) or ""
        elif isinstance(v, list):
            out[key] = [x for x in v[:64] if isinstance(x, (int, float, str)) and not isinstance(x, bool)]
        elif isinstance(v, dict):
            out[key] = {printable(a, 40): b for a, b in list(v.items())[:16]
                        if isinstance(b, (int, float, str)) and not isinstance(b, bool) and printable(a, 40)}
    return out


def frequency(data: dict[str, Any]) -> float | None:
    """MHz. FSK decodes give freq1/freq2 (mark/space): their mean is the carrier."""
    f = level(data.get("freq"), 1.0, 6000.0, 4)
    if f is not None:
        return round(f, 3)
    f1, f2 = level(data.get("freq1"), 1.0, 6000.0, 4), level(data.get("freq2"), 1.0, 6000.0, 4)
    if f1 is not None and f2 is not None:
        return round((f1 + f2) / 2, 3)
    return round(f1, 3) if f1 is not None else None


def identity(data: dict[str, Any]) -> tuple[str, str | None, str | None, str] | None:
    model = printable(data.get("model"))
    if not model:
        return None
    ident = data.get("id")
    if ident is None:
        ident = data.get("ERTSerialNumber")
    nid = printable(ident, 32)
    ch = printable(data.get("channel"), 16)
    if nid is not None:
        return f"{model}:{nid}" + (f":{ch}" if ch is not None else ""), nid, ch, "id"
    if ch is not None:
        return f"{model}:ch{ch}", None, ch, "channel"
    return f"{model}:?", None, None, "none"


def telemetry(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k not in registry.RECEPTION_KEYS}


def observe(data: dict[str, Any]) -> Observation | None:
    if not isinstance(data, dict):
        return None
    ident = identity(data)
    if ident is None:
        return None
    key, nid, ch, conf = ident
    raw = clean(data)
    model = printable(data.get("model")) or "?"
    cls = registry.classify(model, raw)
    tel = telemetry(raw)
    battery_low = raw.get("battery_ok") in (0, False) or (isinstance(raw.get("battery_low"), (int, bool))
                                                          and bool(raw.get("battery_low")))
    return Observation(key=key, model=model, native_id=nid, channel=ch, confidence=conf,
                       freq_mhz=frequency(data), modulation=printable(data.get("mod"), 16),
                       rssi=level(data.get("rssi"), -100.0, 0.0), snr=level(data.get("snr"), 0.0, 80.0),
                       noise=level(data.get("noise"), -100.0, 0.0), telemetry=tel, raw=raw,
                       category=cls["category"], classification=cls, battery_low=battery_low,
                       integrity=printable(data.get("mic"), 16))


def numeric_fields(tel: dict[str, Any]) -> dict[str, float]:
    """The telemetry worth a chart: finite numbers (flags as 0/1), not ids or codes."""
    out: dict[str, float] = {}
    for k, v in tel.items():
        if k in ("id", "channel", "counter", "button_code", "crc", "protocol_id", "endpoint_id", "endpoint_type",
                 "ert_type", "subtype", "sequence", "msg_type", "message_type"):
            continue
        if isinstance(v, bool):
            out[k] = 1.0 if v else 0.0
        elif isinstance(v, (int, float)) and v == v and not math.isinf(v):
            out[k] = float(v)
    return out


def band_for(freq_mhz: float | None, bands: list[dict[str, Any]]) -> str | None:
    if freq_mhz is None:
        return None
    for b in bands:
        if b["lo"] <= freq_mhz <= b["hi"]:
            return b["name"]
    return None


# Unit conversions for display (the page does the same in JS; kept here for tests and the CSV export).
def c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


def kpa_to_psi(kpa: float) -> float:
    return kpa * 0.1450377377


def kmh_to_mph(v: float) -> float:
    return v * 0.6213711922


def mm_to_in(v: float) -> float:
    return v / 25.4
