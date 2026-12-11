"""R05's USB recovery: power-cycle its own hub port, and only that one (Tommy, 2026-12-11: 3-8.4 port 2, uhubctl -e,
never port 4; the pirate watch's way, which the SSTV watch never had).

The port is pinned in the settings (usb_port = "3-8.4.2"), not looked up: when R05 drops off USB there is no serial to
find. Before every cycle, all of these must hold, or nothing is switched:
  - the hub at usb_port's parent is present and is a power-switchable hub (hub_switchable, the RTS5411), the port is
    not in hub_unswitchable_ports (0bda:5411:4, R07), and uhubctl lists the hub as per-port switchable (ppps);
  - whatever is plugged into usb_port is R05 (its serial), or nothing is (R05 dropped off);
  - R05 is not booked within hub_cycle_margin_s and the cycles in the last hour are under usb_cycles_per_hour.
uhubctl -e -l <hub> -p <port> -a cycle: the exact USB2 port only, never its USB3 peer.
"""
from __future__ import annotations

import pathlib
import time
from typing import Any, Callable

from ..hardware import usbports


class UsbRecovery:
    def __init__(self, s: Any, sysfs: pathlib.Path | None = None, uhubctl: usbports.Uhubctl | None = None,
                 monotonic: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.s, self.sysfs = s, sysfs
        self.policy = usbports.HubPolicy.from_settings(s.hub_switchable, s.hub_unswitchable_ports)
        self.uhubctl = uhubctl or usbports.Uhubctl(s.uhubctl)
        self.mono, self.sleep = monotonic, sleep
        self.cycles: list[float] = []

    def present(self) -> bool:
        return usbports.serial_at(self.s.usb_port, self.sysfs) == self.s.receiver

    def location(self) -> usbports.PortLocation:
        """usb_port as a PortLocation (from sysfs), whether or not anything is plugged in."""
        hub, port = self.s.hub
        devs = {d.path: d for d in usbports.scan(self.sysfs)}
        h = devs.get(hub)
        here = devs.get(self.s.usb_port)
        return usbports.PortLocation(serial=self.s.receiver, status="connected", path=self.s.usb_port,
                                     usb_id=here.usb_id if here else None, product=here.product if here else None,
                                     hub=hub, port=port, hub_id=h.usb_id if h else None,
                                     hub_product=h.product if h else None, root_hub=False,
                                     devnum=here.devnum if here else 0)

    def check(self, booked_within: Callable[[float], bool]) -> tuple[bool, str]:
        hub, port = self.s.hub
        devs = {d.path: d for d in usbports.scan(self.sysfs)}
        if hub not in devs:
            return False, f"hub {hub} is not on USB"
        here = devs.get(self.s.usb_port)
        if here is not None and here.serial != self.s.receiver:
            return False, f"{self.s.usb_port} holds {here.serial or here.usb_id}, not {self.s.receiver}: not cycling it"
        dup = [d.path for d in devs.values() if d.serial == self.s.receiver and d.path != self.s.usb_port]
        if dup:
            return False, f"{self.s.receiver} is on {', '.join(dup)}, not {self.s.usb_port}: check the settings"
        if booked_within(self.s.hub_cycle_margin_s):
            return False, f"{self.s.receiver} is booked within {self.s.hub_cycle_margin_s:.0f} s"
        now = self.mono()
        self.cycles = [c for c in self.cycles if now - c < 3600]
        if len(self.cycles) >= self.s.usb_cycles_per_hour:
            return False, f"already {len(self.cycles)} power cycles in the last hour: leaving it for Tommy"
        loc = self.location()
        ok, why = self.policy.static_check(loc)
        if not ok:
            return ok, why
        try:
            listing = self.uhubctl.listing(hub)
        except usbports.UhubctlError as exc:
            return False, f"uhubctl listing unavailable ({exc})"
        return self.policy.check(loc, listing)

    def recover(self, booked_within: Callable[[float], bool]) -> dict[str, Any]:
        """Cycle usb_port if allowed, then wait for R05 to come back. {ok, cycled, why, back}"""
        ok, why = self.check(booked_within)
        if not ok:
            return {"ok": False, "cycled": False, "why": why, "back": self.present()}
        hub, port = self.s.hub
        before = self.location().devnum
        try:
            self.uhubctl.cycle(hub, port, self.s.hub_cycle_delay_s)
        except usbports.UhubctlError as exc:
            return {"ok": False, "cycled": False, "why": str(exc), "back": self.present()}
        self.cycles.append(self.mono())
        waited = 0.0
        while waited < self.s.usb_reenumerate_s:
            self.sleep(1.0)
            waited += 1.0
            if self.present():
                return {"ok": True, "cycled": True, "why": f"power-cycled {hub} port {port}", "back": True,
                        "devnum": [before, self.location().devnum], "waited_s": waited}
        return {"ok": False, "cycled": True, "why": f"power-cycled {hub} port {port}; {self.s.receiver} did not come "
                f"back within {self.s.usb_reenumerate_s:.0f} s", "back": False}
