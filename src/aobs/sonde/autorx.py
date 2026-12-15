"""radiosonde_auto_rx under Sonde Watch: its station.cfg (written fresh for every start) and its command line.

auto_rx runs as the watch's child, never on its own: it opens the receiver only while the watch holds the broker
lease. Its own web page listens on 127.0.0.1 only. Decodes come to the watch as auto_rx's "payload summary" UDP
packets, sent to 127.0.0.1 only. Nothing goes to SondeHub unless upload is on (with Tommy's callsign): then each decode,
the callsign, the antenna text and auto_rx's version. The station's position goes there only with share_position as
well (off: auto_rx is given no listener position to send). APRS, email and the rotator stay off.
"""
from __future__ import annotations

import configparser
import io
import pathlib
from typing import Any

from .config import Settings

CONTACT = "none@none.com"     # auto_rx's placeholder: SondeHub asks for an email only to reach the uploader


def station_cfg(s: Settings, live: dict[str, Any]) -> str:
    """station.cfg from the template shipped with auto_rx (so every option it expects is there), with ours set."""
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str                                  # type: ignore[assignment,method-assign]
    cp.read(pathlib.Path(s.autorx_dir) / "station.cfg.example")
    for sec in [x for x in cp.sections() if x.startswith("sdr_") and x != "sdr_1"]:
        cp.remove_section(sec)
    upload = bool(live.get("upload") and live.get("callsign"))
    rtl_dir = pathlib.Path(s.rtl_power).parent
    want = {
        "sdr": {"sdr_type": "RTLSDR", "sdr_quantity": "1"},
        "sdr_1": {"device_idx": s.receiver, "ppm": str(int(s.ppm)), "gain": f"{float(s.gain):g}",
                  "bias": "True" if s.bias_tee else "False"},      # every rtl_fm / rtl_power auto_rx starts gets -T
        "search_params": {"min_freq": f"{float(s.min_freq_mhz):.3f}", "max_freq": f"{float(s.max_freq_mhz):.3f}"},
        "location": {"station_lat": f"{float(s.lat):.5f}", "station_lon": f"{float(s.lon):.5f}",
                     "station_alt": f"{float(s.alt_m):.0f}", "gpsd_enabled": "False"},
        "habitat": {"uploader_callsign": live.get("callsign") or "N0CALL",
                    "upload_listener_position": "True" if upload and live.get("share_position") else "False",
                    "uploader_antenna": s.antenna.encode("ascii", "replace").decode().replace("?", "-")},
        "sondehub": {"sondehub_enabled": "True" if upload else "False", "sondehub_contact_email": CONTACT},
        "aprs": {"aprs_enabled": "False", "station_beacon_enabled": "False"},
        "oziplotter": {"payload_summary_enabled": "True", "payload_summary_host": "127.0.0.1",
                       "payload_summary_port": str(s.summary_port)},
        "email": {"email_enabled": "False"},
        "rotator": {"rotator_enabled": "False"},
        "logging": {"per_sonde_log": "True", "save_system_log": "False", "enable_debug_logging": "False"},
        "web": {"web_host": "127.0.0.1", "web_port": str(s.autorx_web_port), "web_control": "False"},
        "advanced": {"sdr_power_path": s.rtl_power, "sdr_fm_path": str(rtl_dir / "rtl_fm")},
    }
    for sec, kv in want.items():
        if not cp.has_section(sec):
            cp.add_section(sec)
        for k, v in kv.items():
            cp.set(sec, k, v)
    out = io.StringIO()
    out.write("# Written by Sonde Watch (aobs.sonde) for each start; edits here are lost.\n")
    cp.write(out)
    return out.getvalue()


def argv(s: Settings, cfg_path: pathlib.Path) -> list[str]:
    return [s.autorx_python, "auto_rx.py", "-c", str(cfg_path), "-l", str(s.path("autorx-log")) + "/", "-t", "0"]


def _f(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def frame_of(pkt: dict[str, Any]) -> tuple[str, dict[str, Any], str | None, str | None] | None:
    """A payload summary -> (serial, frame, type, subtype), or None if it isn't a usable position report.
    auto_rx marks missing sensors with -1 (humidity, pressure, batt) and -273 (temperature)."""
    if not isinstance(pkt, dict) or pkt.get("type") != "PAYLOAD_SUMMARY":
        return None
    serial = str(pkt.get("callsign") or "").strip()[:32]
    lat, lon, alt = _f(pkt.get("latitude")), _f(pkt.get("longitude")), _f(pkt.get("altitude"))
    if not serial or lat is None or lon is None or (lat == 0 and lon == 0):
        return None
    t = str(pkt.get("datetime") or "")
    if not t:
        return None
    t = t.replace("+00:00", "Z")
    if not t.endswith("Z"):
        t += "Z"
    t = t[:19] + "Z" if len(t) > 20 else t
    freq = _f(pkt.get("f_centre"))
    freq_mhz = round(freq / 1e6, 4) if freq else _f(str(pkt.get("freq") or "").split()[0] if pkt.get("freq") else None)
    temp, hum, pres = _f(pkt.get("temp")), _f(pkt.get("humidity")), _f(pkt.get("pressure"))
    batt = _f(pkt.get("batt"))
    sats = _f(pkt.get("sats"))
    frame = {"t": t, "frame": int(_f(pkt.get("frame")) or 0), "lat": lat, "lon": lon, "alt": alt,
             "vel_v": _f(pkt.get("vel_v")), "vel_h": _f(pkt.get("vel_h")), "heading": _f(pkt.get("heading")),
             "temp": temp if temp is not None and temp > -270 else None,
             "humidity": hum if hum is not None and hum >= 0 else None,
             "pressure": pres if pres is not None and pres >= 0 else None,
             "snr": _f(pkt.get("snr")), "freq_mhz": freq_mhz, "batt": batt if batt is not None and batt >= 0 else None,
             "sats": int(sats) if sats is not None and sats >= 0 else None}
    kind = str(pkt.get("model") or "")[:24] or None
    sub = str(pkt.get("subtype") or "")[:24] or None
    return serial, frame, kind, sub
