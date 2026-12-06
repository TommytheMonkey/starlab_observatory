"""What an rtl_433 decode is: device categories, the protocol library, field definitions and the classifier.

Two different questions, kept apart on purpose:

- **Protocol** (certain): rtl_433 says which decoder matched (`model`). That is a fact about the signal.
- **Product** (uncertain): a decoder's model name is not the product. Many products share one protocol (an
  "Acurite-606TX" decode can be a Technoline TX960; "Schrader" TPMS sensors sit in many car brands; "SCMplus" is
  any Itron ERT endpoint and says nothing about the utility). So `classify()` returns the protocol, a category and
  *candidate* products, and `manufacturer` only when the protocol is single-vendor, marked as "protocol" evidence.
  Nothing here is ever a confirmed physical device; the user can confirm one by naming it.

The library has two layers:

- `PROTOCOLS`: entries written for the protocols most often heard here (observed on OBS-R09 or common in the US),
  with what they are, what sends them and what their fields mean. `source: "curated"`.
- `rtl433_decoders.json`: every decoder of the rtl_433 installed on observatory (`rtl_433 -R help`, 25.12), number
  and description, the authoritative list. A model with no curated entry is linked to the decoder whose
  description shares its words, marked `source: "inferred"` and shown as uncertain.

Add a protocol by adding a `Protocol(...)` to PROTOCOLS; categories by adding to CATEGORIES and a rule in `_rules`.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import pathlib
import re
from typing import Any

DATA = pathlib.Path(__file__).resolve().parent / "data"

CATEGORIES: dict[str, str] = {
    "weather": "Weather station",
    "thermo": "Temperature / humidity sensor",
    "utility": "Utility meter",
    "automotive": "Automotive / TPMS",
    "appliance": "Household appliance",
    "remote": "Remote control",
    "security": "Security / alarm sensor",
    "environment": "Environmental sensor",
    "agriculture": "Irrigation / agricultural sensor",
    "industrial": "Industrial telemetry",
    "iot": "LoRa / IoT",
    "unknown": "Unknown RF device",
}


@dataclasses.dataclass(frozen=True)
class Field:
    label: str
    unit: str = ""          # the unit rtl_433 reports it in (kept as is in storage)
    kind: str = "number"    # number | flag | text | counter
    meaning: str = ""


# Common rtl_433 field names (rtl_433 docs/DATA_FORMAT.md conventions: the unit is part of the key).
FIELDS: dict[str, Field] = {
    "temperature_C": Field("Temperature", "°C", meaning="air or probe temperature"),
    "temperature_F": Field("Temperature", "°F", meaning="air or probe temperature"),
    "temperature_1_C": Field("Temperature 1", "°C"), "temperature_2_C": Field("Temperature 2", "°C"),
    "humidity": Field("Humidity", "%", meaning="relative humidity"),
    "dew_point_C": Field("Dew point", "°C"), "dew_point_F": Field("Dew point", "°F"),
    "soil_moisture": Field("Soil moisture", "%"),
    "moisture": Field("Moisture", "%", meaning="soil or material moisture"),
    "pressure_kPa": Field("Pressure", "kPa", meaning="tyre pressure (TPMS) or barometric, by device"),
    "pressure_PSI": Field("Pressure", "PSI"), "pressure_bar": Field("Pressure", "bar"),
    "pressure_hPa": Field("Barometric pressure", "hPa"),
    "wind_avg_km_h": Field("Wind (average)", "km/h"), "wind_max_km_h": Field("Wind gust", "km/h"),
    "wind_avg_m_s": Field("Wind (average)", "m/s"), "wind_max_m_s": Field("Wind gust", "m/s"),
    "wind_avg_mi_h": Field("Wind (average)", "mph"), "wind_max_mi_h": Field("Wind gust", "mph"),
    "wind_dir_deg": Field("Wind direction", "°"),
    "rain_mm": Field("Rain (total)", "mm", "counter", "rain gauge total since the sensor reset"),
    "rain_in": Field("Rain (total)", "in", "counter", "rain gauge total since the sensor reset"),
    "rain_rate_mm_h": Field("Rain rate", "mm/h"), "rain_rate_in_h": Field("Rain rate", "in/h"),
    "light_lux": Field("Light", "lux"), "uv": Field("UV index"), "uvi": Field("UV index"),
    "battery_ok": Field("Battery OK", "", "flag", "1 = good, 0 = low (as the sensor reports it)"),
    "battery_V": Field("Battery", "V"), "battery_mV": Field("Battery", "mV"),
    "consumption": Field("Consumption (meter total)", "meter units", "counter",
                         "the meter's cumulative register; the unit (kWh, ft³, gal …) depends on the utility"),
    "consumption_data": Field("Consumption (meter total)", "meter units", "counter",
                              "the meter's cumulative register; the unit depends on the utility"),
    "power_W": Field("Power", "W"), "energy_kWh": Field("Energy", "kWh", "counter"),
    "current_A": Field("Current", "A"), "voltage_V": Field("Voltage", "V"),
    "tamper": Field("Tamper", "", "flag", "tamper flags as the meter or sensor sets them"),
    "physical_tamper": Field("Physical tamper", "", "flag"), "encoder_tamper": Field("Encoder tamper", "", "flag"),
    "leak": Field("Leak", "", "flag"), "alarm": Field("Alarm", "", "flag"),
    "status": Field("Status", "", "text", "protocol-specific status bits"),
    "flags": Field("Flags", "", "text", "protocol-specific flag bits"),
    "button": Field("Button", "", "text"), "button_code": Field("Button code", "", "text"),
    "cmd": Field("Command", "", "text"), "counter": Field("Counter", "", "counter", "rolling / sequence counter"),
    "channel": Field("Channel", "", "text", "the sensor's channel switch (often 1-3 or A-C)"),
    "id": Field("ID", "", "text", "the identifier the protocol carries; many sensors pick a new one at battery change"),
    "pm2_5_ug_m3": Field("PM2.5", "µg/m³"), "pm10_ug_m3": Field("PM10", "µg/m³"),
    "co2_ppm": Field("CO₂", "ppm"), "strike_count": Field("Lightning strikes", "", "counter"),
    "storm_dist_km": Field("Storm distance", "km"), "depth_cm": Field("Depth", "cm"),
    "rssi": Field("RSSI", "dBFS", meaning="received level, dB below the receiver's full scale; not a distance"),
    "snr": Field("SNR", "dB"), "noise": Field("Noise", "dBFS"),
    "freq": Field("Frequency", "MHz"), "freq1": Field("Frequency (FSK mark)", "MHz"),
    "freq2": Field("Frequency (FSK space)", "MHz"), "mod": Field("Modulation", "", "text"),
    "mic": Field("Integrity check", "", "text", "how rtl_433 verified the packet: CRC, CHECKSUM, PARITY …"),
}

# Environmental measurements (the Telemetry tab's sensor cards), by rtl_433's key conventions, so a sensor gets a card
# from whatever it decodes rather than from its model. Order = display order; the first one present is the headline.
# Tyre pressure (pressure_kPa/PSI/bar) is not here: it describes a vehicle, not the environment.
ENV_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"temperature(_\d+)?_[CF]", "temperature"), (r"humidity(_\d+)?", "humidity"), (r"dew_point_[CF]", "temperature"),
    (r"(soil_)?moisture(_\d+)?", "moisture"), (r"rain_(mm|in)", "rain"), (r"rain_rate_(mm|in)_h", "rain"),
    (r"wind_(avg|max|speed)_(km_h|m_s|mi_h)", "wind"), (r"wind_dir_deg", "wind"), (r"pressure_hPa", "pressure"),
    (r"light_lux", "light"), (r"uvi?", "light"), (r"pm(2_5|10)_ug_m3", "air"), (r"co2_ppm", "air"),
    (r"strike_count", "lightning"), (r"storm_dist_km", "lightning"), (r"depth_cm", "depth"),
)
_ENV_RE = [(re.compile(rx), kind) for rx, kind in ENV_PATTERNS]


def env_kind(key: str) -> str | None:
    """The environmental measurement a telemetry key is (temperature, humidity, rain …), or None."""
    for rx, kind in _ENV_RE:
        if rx.fullmatch(key):
            return kind
    return None


def env_fields(tel: dict[str, Any]) -> list[str]:
    """The environmental keys of a decode with a numeric value, in display order."""
    keys = [k for k in tel if isinstance(tel[k], (int, float)) and not isinstance(tel[k], bool) and env_kind(k)]
    order = {rx.pattern: i for i, (rx, _) in enumerate(_ENV_RE)}
    return sorted(keys, key=lambda k: (next(order[rx.pattern] for rx, _ in _ENV_RE if rx.fullmatch(k)), k))


# Fields that are metadata of the reception, not telemetry.
RECEPTION_KEYS = frozenset({"time", "model", "id", "channel", "mic", "mod", "freq", "freq1", "freq2", "rssi", "snr",
                            "noise", "protocol", "subtype", "type"})


@dataclasses.dataclass(frozen=True)
class Protocol:
    match: str                      # regex on rtl_433's model name (full match, case-insensitive)
    name: str
    category: str
    description: str
    products: tuple[str, ...] = ()  # known products using it: candidates, never a confirmed identification
    manufacturer: str = ""          # only for single-vendor protocols
    frequency: str = ""
    modulation: str = ""
    fields: tuple[str, ...] = ()    # typical decoded fields (keys of FIELDS or protocol-specific notes below)
    notes: dict[str, str] = dataclasses.field(default_factory=dict)  # protocol-specific field meanings
    decoder: tuple[int, ...] = ()   # rtl_433 -R numbers
    identity: str = "id"            # what the id means: "id" stable-ish, "channel" only, "none"
    reference: str = ""


RTL433_SRC = "https://github.com/merbanan/rtl_433/blob/master/src/devices/"
PROTOCOLS: tuple[Protocol, ...] = (
    Protocol(r"Acurite-606TX", "Acurite 606TX", "thermo",
             "One-way outdoor temperature sensor sending about every 30-60 s. The id is random and changes when the "
             "batteries are changed.", ("Acurite 00606TX", "Technoline TX960"), "", "433.92 MHz", "OOK PWM",
             ("temperature_C", "battery_ok", "button"), {"button": "the sensor's test button"}, (55,),
             reference=RTL433_SRC + "acurite.c"),
    Protocol(r"Acurite-(Tower|5n1|3n1|Atlas|515|6045M|899|Rain899|01185M|986|609TXC|592TXR).*", "Acurite sensors",
             "weather", "Acurite's family of tower sensors, weather stations (5-in-1, Atlas), rain gauges, lightning "
             "and fridge/freezer sensors, mostly every 16-36 s.",
             ("Acurite 592TXR", "Acurite 5-in-1 / 3-in-1 / Atlas", "Acurite 899 rain", "Acurite 6045M lightning",
              "Acurite 515 fridge/freezer"), "Acurite (Chaney Instrument)", "433.92 MHz", "OOK PWM",
             ("temperature_C", "humidity", "wind_avg_km_h", "wind_dir_deg", "rain_in", "battery_ok"), {}, (40, 41, 11),
             reference=RTL433_SRC + "acurite.c"),
    Protocol(r"LaCrosse-TX141.*", "LaCrosse TX141", "thermo",
             "LaCrosse thermo-hygro sensors (TX141-Bv2/Bv3, TX141TH, TX145) sold with many LaCrosse and TFA displays.",
             ("LaCrosse TX141TH-Bv2", "LaCrosse TX145wsdth", "TFA / ORIA OEM"), "", "433.92 MHz", "OOK PWM",
             ("temperature_C", "humidity", "battery_ok", "test"), {}, (73,), reference=RTL433_SRC + "lacrosse_tx141x.c"),
    Protocol(r"LaCrosse-.*", "LaCrosse sensors", "thermo",
             "Other LaCrosse Technology sensors (TX29/TX35 IT+, LTV View series, WS rain/wind).",
             ("LaCrosse IT+ sensors", "LaCrosse View LTV-*"), "", "433.92 / 915 MHz", "OOK / FSK",
             ("temperature_C", "humidity", "battery_ok")),
    Protocol(r"Fineoffset-.*|FineOffset-.*|Ecowitt-.*|Ambientweather-WH31E|Ambientweather-WH31L", "Fine Offset / Ecowitt",
             "weather", "Fine Offset makes the sensors sold as Ecowitt, Ambient Weather, Froggit, Misol and many "
             "others: weather stations (WH24/WS80/WS90), thermo-hygro (WH31/WN32), soil (WH51), air quality "
             "(WH41/45/46), rain (WH40), lightning (WH57).",
             ("Ecowitt GW/HP stations", "Ambient Weather WS-2902", "Froggit", "Misol"), "Fine Offset Electronics",
             "433.92 / 868 / 915 MHz", "FSK PCM",
             ("temperature_C", "humidity", "wind_avg_m_s", "rain_mm", "light_lux", "uv", "battery_ok"), {},
             (18, 32, 78, 113, 142, 213, 244, 287), reference=RTL433_SRC + "fineoffset.c"),
    Protocol(r"Ambientweather-F007TH|Ambient-?Weather.*", "Ambient Weather F007TH family", "thermo",
             "Thermo-hygro sensors for Ambient Weather consoles (F007TH, TX-8300) and TFA/SwitchDoc OEM versions.",
             ("Ambient Weather F007TH", "TFA 30.3208.02", "SwitchDoc F016TH"), "", "433.92 MHz", "OOK Manchester",
             ("temperature_F", "humidity", "battery_ok", "channel"), {}, (20, 112)),
    Protocol(r"Nexus-T(H)?", "Nexus", "thermo",
             "A generic protocol used by many cheap thermo-hygro sensors (Nexus, FreeTec, Solight, TFA, Unitec).",
             ("Nexus", "FreeTec NC-7345", "Solight TE82S", "TFA 30.3209"), "", "433.92 MHz", "OOK PPM",
             ("temperature_C", "humidity", "battery_ok", "channel"), {}, (19,), "channel"),
    Protocol(r"Oregon-.*", "Oregon Scientific", "weather", "Oregon Scientific v2/v3 weather sensors.",
             ("Oregon Scientific THGR122N", "WGR800", "PCR800"), "Oregon Scientific", "433.92 MHz", "OOK Manchester",
             ("temperature_C", "humidity", "wind_avg_m_s", "rain_mm", "battery_ok"), {}, (12,)),
    Protocol(r"Bresser-.*", "Bresser", "weather", "Bresser weather centres (5-in-1, 6-in-1, 7-in-1) and sensors.",
             ("Bresser 7-in-1", "Froggit WH6000", "Ventus C8488A"), "Bresser", "868 / 915 MHz", "FSK",
             ("temperature_C", "humidity", "wind_avg_m_s", "rain_mm", "battery_ok"), {}, (172,)),
    Protocol(r"Govee-.*", "Govee water leak / contact", "security",
             "Govee H5054 leak detectors and B5023 door contacts.", ("Govee H5054", "Govee B5023"), "Govee",
             "433.92 MHz", "OOK", ("event", "leak", "battery_ok"), {}, (192, 231)),
    Protocol(r"ThermoPro-.*", "ThermoPro", "thermo", "ThermoPro thermometers (outdoor and BBQ/meat probes).",
             ("ThermoPro TX-2/TX-7B", "TP-series meat probes"), "ThermoPro", "433.92 MHz", "OOK",
             ("temperature_C", "humidity", "battery_ok")),
    # utility meters
    Protocol(r"SCMplus", "Itron SCM+ (Standard Consumption Message Plus)", "utility",
             "Itron ERT endpoints on electricity, gas and water meters send their cumulative register in the clear, "
             "hopping across 902-928 MHz, typically every few seconds to a minute so drive-by and fixed-network "
             "readers can collect it. SCM+ is the newer, 16-byte version with the endpoint type and a CRC.",
             ("Itron 100G / 100W / 500G ERT", "Itron C1SR / CENTRON electric meters"), "Itron (ERT)",
             "902-928 MHz (hopping)", "OOK Manchester",
             ("id", "protocol_id", "endpoint_type", "endpoint_id", "consumption", "tamper", "crc"),
             {"protocol_id": "0x1E for SCM+", "endpoint_type": "kind of endpoint (electric, gas, water: code per Itron)",
              "endpoint_id": "the ERT's serial number (printed on the meter)",
              "consumption": "cumulative register as the endpoint counts it; scale and unit are the utility's",
              "tamper": "tamper bits: set by the meter for physical or magnetic tamper, reverse flow or similar; "
                        "meaning differs by endpoint type"}, (154,), reference=RTL433_SRC + "scmplus.c"),
    Protocol(r"ERT-SCM", "Itron ERT SCM (Standard Consumption Message)", "utility",
             "The original 12-byte Itron ERT message: endpoint id, type, tamper bits and cumulative consumption, "
             "hopping across 902-928 MHz.", ("Itron 40G / 100G ERT", "many US electric and gas meters"), "Itron (ERT)",
             "902-928 MHz (hopping)", "OOK Manchester",
             ("id", "physical_tamper", "ert_type", "encoder_tamper", "consumption_data"),
             {"ert_type": "endpoint type (4/5/7/8 electric, 2/9/12 gas, 11/13 water, roughly)",
              "physical_tamper": "2 tamper bits", "encoder_tamper": "2 encoder tamper bits",
              "consumption_data": "cumulative register; scale and unit are the utility's"},
             (149,), reference=RTL433_SRC + "ert_scm.c"),
    Protocol(r"(Net)?IDM", "Itron ERT IDM (Interval Data Message)", "utility",
             "Itron's interval message: the register plus 47 recent consumption intervals (and for net meters, "
             "generation). Much more detailed than SCM.", ("Itron electric meters with IDM",), "Itron (ERT)",
             "902-928 MHz (hopping)", "OOK Manchester", ("ERTSerialNumber", "ConsumptionIntervalCount",
                                                         "LastConsumptionCount", "DifferentialConsumptionIntervals"),
             {}, (160, 161), "id", RTL433_SRC + "ert_idm.c"),
    Protocol(r"Neptune-R900", "Neptune R900", "utility", "Neptune R900 water meter radios.",
             ("Neptune R900 MIU",), "Neptune Technology Group", "902-928 MHz (hopping)", "FSK",
             ("id", "consumption", "leak", "backflow"), {}, (228,)),
    Protocol(r"Badger-.*|Orion.*", "Badger Meter ORION", "utility", "Badger ORION water meter endpoints.",
             ("Badger ORION",), "Badger Meter", "904-925 MHz", "FSK", ("id", "volume_gal"), {}, (223, 282, 290)),
    # TPMS
    Protocol(r"Abarth-124Spider", "Abarth 124 Spider TPMS", "automotive",
             "Tyre pressure sensor protocol named after the car rtl_433's author first decoded it from; the same "
             "sensors (Schrader/Sensata family) are fitted to other cars, so it does not mean an Abarth was here.",
             ("Abarth 124 Spider", "Fiat 124 Spider", "Mazda MX-5 (ND)", "other Schrader-family fitments"), "",
             "315 / 433.92 MHz", "FSK Manchester", ("pressure_kPa", "temperature_C", "status", "flags"),
             {"status": "sensor status / wake reason", "flags": "sensor flag bits"}, (156,), "id",
             RTL433_SRC + "tpms_abarth124.c"),
    Protocol(r"Schrader.*|Ford|Toyota|PMV-107J|Hyundai-VDO|Kia|Renault.*|Citroen|Elantra2012|BMW.*|Porsche|"
             r"GM-Aftermarket|Steelmate|Jansite.*|Nissan|AVE|EezTire|TyreGuard400|Truck", "TPMS",
             "automotive", "Tyre pressure monitoring sensors. Each wheel's sensor sends pressure and temperature "
             "every minute or so while driving and rarely when parked. The protocol name is the car family it was "
             "first decoded from, not proof of the car.", ("OEM and aftermarket TPMS sensors",), "",
             "315 MHz (US) / 433.92 MHz", "FSK / OOK Manchester", ("pressure_kPa", "temperature_C", "battery_ok"), {},
             (59, 60, 82, 88, 89, 90, 95, 110, 140, 168, 186, 203, 208, 212, 226, 241, 252, 257, 275)),
    # household / remotes / security
    Protocol(r"UniFan-24V", "Universal 24 V fan controller", "appliance",
             "Remote for reversible 24 V DC ceiling fans (the 'universal' handsets shipped with many fans).",
             ("unbranded 24 V DC ceiling fan remotes",), "", "433.92 MHz", "OOK",
             ("button", "button_code", "counter"), {"button_code": "raw button value", "counter": "rolling counter"},
             (286,)),
    Protocol(r"Regency-Remote|Regency.*", "Regency ceiling fan remote", "appliance", "Regency fan remotes.", (), "",
             "303.9 MHz", "OOK", ("button",), {}, (211,)),
    Protocol(r"Honeywell-ActivLink|Honeywell-Doorbell.*", "Honeywell ActivLink", "appliance",
             "Honeywell wireless doorbells and chimes.", ("Honeywell RCWL series",), "Honeywell (Resideo)",
             "916.8 MHz", "FSK", ("button", "alert"), {}, (115, 116)),
    Protocol(r"Honeywell-Security|Honeywell.*|2Gig.*", "Honeywell 5800 / 2Gig security", "security",
             "Door/window, motion and smoke sensors of Honeywell 5800 and 2Gig alarm systems.",
             ("Honeywell 5816", "2Gig DW10/DW11"), "", "345 MHz", "OOK Manchester",
             ("event", "state", "alarm", "tamper", "battery_ok"), {}, (70,)),
    Protocol(r"Interlogix-Security|GE-.*", "Interlogix / GE security", "security",
             "Interlogix (GE, UTC) alarm sensors.", (), "", "319.5 MHz", "OOK", ("subtype", "battery_ok"), {}, (100,)),
    Protocol(r"DSC-Security.*", "DSC security contact", "security", "DSC wireless alarm sensors.", (), "DSC",
             "433.92 MHz", "OOK", ("closed", "tamper", "battery_ok"), {}, (23, 148)),
    Protocol(r"SimpliSafe.*", "SimpliSafe", "security", "SimpliSafe alarm sensors and keypads.", (), "SimpliSafe",
             "433.92 MHz", "OOK", ("extradata",), {}, (102, 209)),
    Protocol(r"Secplus.*|Security\+.*", "Chamberlain Security+", "remote",
             "Chamberlain / LiftMaster garage door remotes (rolling code).", (), "Chamberlain", "315 / 390 MHz", "OOK",
             ("id", "rolling"), {}, (164, 178), "id"),
    Protocol(r"Microchip-HCS200.*|KeeLoq.*", "KeeLoq remote", "remote",
             "Rolling-code remotes on Microchip HCS200/300 (gates, garages, car alarms). The encrypted part is never "
             "decoded or used.", (), "", "315 / 433.92 MHz", "OOK / FSK", ("id", "button"), {}, (131, 218)),
    Protocol(r"Generic-Remote|EV1527.*|Silvercrest|HT680.*|Smoke-GS558|Waveman.*|X10-.*|Linear-Megacode",
             "Fixed-code remote", "remote", "Simple fixed-code remotes and switches (EV1527, PT2262 and friends): "
             "the same code every press, so one code may be several identical remotes.", (), "",
             "315 / 433.92 MHz", "OOK PWM", ("id", "cmd", "button"), {}, (1, 4, 30, 46, 199), "id"),
    Protocol(r"Car-?Key.*|Ford-CarKey|Honda.*", "Car key fob", "automotive", "Car key fob (rolling code).", (), "",
             "315 / 433.92 MHz", "FSK / OOK", ("id", "code"), {}, (64, 93), "id"),
    # environment / agriculture / industrial
    Protocol(r"Springfield-Soil|RainPoint.*|Homelead.*|XT300|Opus-XT300", "Soil moisture sensor", "agriculture",
             "Garden and irrigation soil-moisture/temperature probes.", ("RainPoint", "Springfield", "Opus XT300"),
             "", "433.92 MHz", "OOK", ("moisture", "temperature_C", "battery_ok"), {}, (53, 121, 195, 276, 280)),
    Protocol(r"Cavius.*", "Cavius detector", "security", "Cavius smoke, heat and water detectors.", (), "Cavius",
             "868 MHz", "FSK", ("alarm", "battery_ok"), {}, (179,)),
    Protocol(r"TS-FT002|Tank.*", "Tank level sensor", "industrial", "Ultrasonic tank liquid-level meters.", (), "",
             "433.92 MHz", "OOK", ("depth_cm", "temperature_C"), {}, (125,)),
    Protocol(r"LandisGyr.*|Landis.*", "Landis+Gyr Gridstream", "utility", "Landis+Gyr Gridstream power meters.", (),
             "Landis+Gyr", "902-928 MHz", "FSK", ("id",), {}, (271, 272, 273)),
    Protocol(r"Wireless-MBus.*", "Wireless M-Bus", "utility", "European utility meters (EN 13757-4).", (), "",
             "868 MHz", "FSK", ("id", "M"), {}, ()),
)

# rtl_433's field names that give a category on their own (used when no protocol entry matches).
_FIELD_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("consumption", "consumption_data", "ERTSerialNumber", "volume_gal", "energy_kWh"), "utility"),
    (("wind_avg_km_h", "wind_avg_m_s", "wind_avg_mi_h", "rain_mm", "rain_in", "uv", "uvi", "light_lux"), "weather"),
    (("moisture",), "agriculture"),
    (("pm2_5_ug_m3", "co2_ppm", "strike_count"), "environment"),
    (("temperature_C", "temperature_F", "humidity"), "thermo"),
    (("button", "cmd", "button_code"), "remote"),
)
_NAME_RULES: tuple[tuple[str, str], ...] = (
    (r"tpms|tire|tyre", "automotive"), (r"car.?key|keyfob", "automotive"),
    (r"meter|ert|mbus|scm|idm", "utility"),
    (r"weather|rain|wind|ws\d|wh\d", "weather"), (r"soil|moisture|irrig", "agriculture"),
    (r"fan|doorbell|chime|fridge|freezer|pool|bbq|meat|grill|thermostat|curtain|blind|shutter|light", "appliance"),
    (r"remote|switch|button|garage|gate", "remote"),
    (r"security|alarm|smoke|leak|motion|pir|door|window|contact", "security"),
    (r"lora|meshtastic|lorawan", "iot"),
    (r"therm|temp|hygro|humid", "thermo"),
)


def category_label(key: str) -> str:
    return CATEGORIES.get(key, CATEGORIES["unknown"])


@functools.lru_cache(maxsize=1)
def decoders() -> dict[str, Any]:
    try:
        return json.loads((DATA / "rtl433_decoders.json").read_text())
    except (OSError, ValueError):
        return {"source": "unavailable", "decoders": []}


@functools.lru_cache(maxsize=512)
def protocol_for(model: str) -> Protocol | None:
    for p in PROTOCOLS:
        if re.fullmatch(p.match, model or "", flags=re.IGNORECASE):
            return p
    return None


_WORD = re.compile(r"[a-z]+|\d+")


def _words(s: str) -> set[str]:
    return {w for w in _WORD.findall(s.lower()) if len(w) > 1 and w not in {"tx", "sensor", "the", "and", "for"}}


@functools.lru_cache(maxsize=512)
def decoder_guess(model: str) -> dict[str, Any] | None:
    """rtl_433's decoder whose description shares the most words with the model name (inferred, uncertain)."""
    want = _words(re.sub(r"([a-z])([A-Z])", r"\1 \2", model or ""))
    if not want:
        return None
    best, score = None, 0.0
    for d in decoders()["decoders"]:
        have = _words(d["name"])
        common = want & have
        s = len(common) / len(want) if common else 0.0
        if s > score:
            best, score = d, s
    return {**best, "match": round(score, 2)} if best and score >= 0.5 else None


def classify(model: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Category, protocol and product evidence for one decode. Never claims a confirmed product."""
    p = protocol_for(model)
    if p:
        category, source = p.category, "curated"
    else:
        category, source = _infer_category(model, raw), "inferred"
    if str(raw.get("type", "")).upper() == "TPMS":
        category = "automotive"
    return {"category": category, "category_label": category_label(category),
            "protocol": p.name if p else model, "protocol_source": source,
            "manufacturer": p.manufacturer if p else "",
            "manufacturer_evidence": "protocol (single-vendor)" if p and p.manufacturer else "",
            "candidates": list(p.products) if p else []}


def _infer_category(model: str, raw: dict[str, Any]) -> str:
    for keys, cat in _FIELD_RULES:
        if any(k in raw for k in keys):
            return cat
    name = (model or "").lower()
    for pattern, cat in _NAME_RULES:
        if re.search(pattern, name):
            return cat
    return "unknown"


def field_info(key: str, model: str = "") -> dict[str, Any]:
    p = protocol_for(model)
    f = FIELDS.get(key)
    note = p.notes.get(key, "") if p else ""
    if f:
        return {"key": key, "label": f.label, "unit": f.unit, "kind": f.kind, "meaning": note or f.meaning,
                "known": True}
    return {"key": key, "label": key.replace("_", " "), "unit": _unit_from_key(key), "kind": "text",
            "meaning": note, "known": bool(note)}


def _unit_from_key(key: str) -> str:
    if env_kind(key) in ("humidity", "moisture"):
        return "%"
    for suffix, unit in (("_C", "°C"), ("_F", "°F"), ("_kPa", "kPa"), ("_hPa", "hPa"), ("_PSI", "PSI"),
                         ("_km_h", "km/h"), ("_m_s", "m/s"), ("_mi_h", "mph"), ("_mm", "mm"), ("_in", "in"),
                         ("_V", "V"), ("_mV", "mV"), ("_W", "W"), ("_kWh", "kWh"), ("_deg", "°"), ("_lux", "lux"),
                         ("_dB", "dB"), ("_gal", "gal"), ("_cm", "cm")):
        if key.endswith(suffix):
            return unit
    return ""


def describe(model: str) -> dict[str, Any]:
    """The protocol library entry for a model, curated or inferred, with its uncertainty said plainly."""
    p = protocol_for(model)
    guess = decoder_guess(model)
    table = {d["n"]: d for d in decoders()["decoders"]}
    if p:
        decs = [table[n] for n in p.decoder if n in table]
        return {"model": model, "name": p.name, "source": "curated", "category": p.category,
                "category_label": category_label(p.category), "description": p.description,
                "products": list(p.products), "manufacturer": p.manufacturer, "frequency": p.frequency,
                "modulation": p.modulation, "identity": p.identity,
                "fields": [field_info(k, model) for k in p.fields], "decoders": decs,
                "reference": p.reference or "rtl_433 -R help; https://github.com/merbanan/rtl_433",
                "uncertain": []}
    cat = _infer_category(model, {})
    return {"model": model, "name": model, "source": "inferred", "category": cat, "category_label": category_label(cat),
            "description": (f"Probably rtl_433's decoder [{guess['n']}] \"{guess['name']}\" (matched by name)."
                            if guess else "No library entry yet. rtl_433 decoded it, so a decoder exists; "
                                          "see rtl_433 -R help for the list."),
            "products": [], "manufacturer": "", "frequency": "", "modulation": "", "identity": "id",
            "fields": [], "decoders": [guess] if guess else [],
            "reference": "rtl_433 -R help; https://github.com/merbanan/rtl_433",
            "uncertain": ["description", "category", "decoder"]}
