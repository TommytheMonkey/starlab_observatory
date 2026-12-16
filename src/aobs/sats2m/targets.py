"""The 2m Sats targets: which catalog downlinks each pass records, how the watch decides a pass is worth it, and what it
does with the recording afterwards. Frequencies come from predict.CATALOG; nothing here tunes a radio.

  post: None   Starlab's own processing only (the downlink's pipeline: "sstv" / "aprs", plus FM audio with Doppler)
        "gr_satellites"   the watch also runs gr-satellites on the Doppler-corrected IQ (AO-73 FUNcube telemetry)
  sunlit_only: book only passes the satellite spends mostly in sunlight (AO-7 runs on its solar panels alone)
  amsat: the AMSAT status names (status.amsat.org) whose reports count for the target
  satnogs_hz: the transmitter in SatNOGS DB whose status counts (closest downlink within 10 kHz)
  gate: what else a pass needs before it is booked (2026-12-16, from the R05 "no signal" investigation)
        "events"    only inside an announced window from the page (ISS: ARISS contacts, SSTV events; voice on 145.800
                    is otherwise off), unless events_only is turned off for it
        "evidence"  SatNOGS Network heard it on our downlink in the last 48 h (NO-44: silent for days at a time)
        "evidence_or_window"  either of the two (SONATE-2: its digipeater runs only during announced activations)
  mode_unknown: nothing heard and nobody on SatNOGS heard the 2 m downlink either: say "mode unknown", not "off"
        (AO-7 switches between mode A on 10 m and mode B on 2 m by itself)
"""
from __future__ import annotations

import dataclasses
from typing import Any

from ..satellites import predict


@dataclasses.dataclass(frozen=True)
class Target:
    key: str
    norad: int
    downlinks: tuple[str, ...]            # catalog downlink ids recorded together (one capture)
    priority: int                         # overlapping passes: the higher one is booked
    min_max_elevation_deg: float = 15.0
    sunlit_only: bool = False
    post: str | None = None
    amsat: tuple[str, ...] = ()
    gr_satellites_name: str | None = None
    gate: str = ""
    mode_unknown: bool = False
    windows: tuple[tuple[str, str, str], ...] = ()    # (start, end, note) ISO UTC, from the page
    events_only: bool = True                          # gate "events": book only inside a window

    @property
    def name(self) -> str:
        return str(predict.CATALOG[self.norad]["name"])

    def dls(self) -> list[dict[str, Any]]:
        out = []
        for did in self.downlinks:
            d = predict.downlink(self.norad, did)
            if d is None:
                raise ValueError(f"{self.name} has no downlink {did!r} in the catalog")
            out.append(d)
        return sorted(out, key=lambda d: d["hz"])

    @property
    def downlink_key(self) -> str:
        """The form's `downlink`: a catalog group key (ids joined with '+', lowest frequency first)."""
        return predict.group_key(self.dls())

    @property
    def primary_hz(self) -> int:
        return int(self.dls()[0]["hz"])


# Tommy's list (2026-12-10/11): RS44S dropped (re-entered; its SSTV was UHF), AO-91 dropped (mostly dead; monthly
# re-check), ISS APRS on 2 m dropped (it is on 437.825). The SONATE-2 SSTV downlink is added in the page's settings
# when a window is announced.
TARGETS: tuple[Target, ...] = (
    Target("iss", 25544, ("voice-145",), 100, 15.0, amsat=("ISS_[FM]", "ISS_[SSTV]"), gate="events"),
    Target("ao73", 39444, ("bpsk-145",), 80, 15.0, post="gr_satellites", amsat=("AO-73_[U/v]",),
           gr_satellites_name="AO-73"),
    Target("sonate2", 59112, ("aprs-145",), 70, 15.0, amsat=("SONATE-2_[VHF_Digi]", "SONATE-2_[SSTV]"),
           gate="evidence_or_window"),
    Target("no44", 26931, ("aprs-145",), 60, 15.0, amsat=("NO-44_[VHF_Digi]",), gate="evidence"),
    Target("ao7", 7530, ("modeb-145",), 50, 15.0, sunlit_only=True, amsat=("AO-7_[U/v]",), mode_unknown=True),
)
BY_KEY = {t.key: t for t in TARGETS}
# extra downlinks the page may add to a target (the catalog's other 2 m downlinks of that satellite)
OPTIONAL_DOWNLINKS = {"sonate2": ("sstv-145",), "ao7": ("beacon-145",)}
# targets whose passes can be tied to announced windows on the page
WINDOW_TARGETS = tuple(t.key for t in TARGETS if t.gate in ("events", "evidence_or_window"))


def with_live(t: Target, live: dict[str, Any]) -> Target:
    """The target as the page's settings change it: min elevation and extra downlinks."""
    over = (live.get("targets") or {}).get(t.key) or {}
    dls = tuple(dict.fromkeys(t.downlinks + tuple(d for d in over.get("extra_downlinks") or []
                                                  if d in OPTIONAL_DOWNLINKS.get(t.key, ()))))
    wins = tuple((str(w["start"]), str(w["end"]), str(w.get("note") or "")) for w in over.get("windows") or [])
    return dataclasses.replace(t, downlinks=dls,
                               min_max_elevation_deg=float(over.get("min_max_elevation_deg", t.min_max_elevation_deg)),
                               windows=wins, events_only=bool(over.get("events_only", t.events_only)))


def enabled(t: Target, live: dict[str, Any]) -> bool:
    return bool(((live.get("targets") or {}).get(t.key) or {}).get("enabled", True))
