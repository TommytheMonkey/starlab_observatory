# bluetoothd 5.85 aborts when an AdvertisementMonitor has 8 or more patterns

Short write-up of what we hit on observatory (2026-12-03), for sending upstream. Who to send it to:

- **BlueZ:** already fixed upstream. Commit `5cf94acaea71` ("adv_monitor: Fix buffer overflow caused by integer overflow", 2026-08-14) and `14347c86fb99` ("adv_monitor: Ignore additional patterns past what's supported", same day), first released in **BlueZ 5.88** (2026-11-05). 5.86 and 5.87 don't have them. Nothing to report there.
- **Ubuntu (Launchpad, package `bluez`):** the useful report. Ubuntu ships `5.85-4ubuntu0.4` without the fix. Ask for a backport of the two commits. Because any local account can trigger it (below), file it as a **security** bug (private) rather than a public one.
- **BlueWatch (PolarPatch/BlueWatch):** upstream scans *actively* by default, so it doesn't hit this as shipped. Worth a short issue or note for anyone adding passive scanning: keep each monitor at 7 patterns or fewer on BlueZ < 5.88, and at most 16 on 5.88+, where extra patterns are silently dropped.
- **bleak (optional):** a docs note on `BleakScanner(scanning_mode="passive", bluez={"or_patterns": ...})` would save the next person the same crash.

---

## Report text (for Ubuntu; trim for the others)

**Summary.** On Ubuntu with bluez 5.85-4ubuntu0.4 and bluetoothd started with `--experimental` (`-E`), registering an `org.bluez.AdvertisementMonitor1` with 8 or more or-patterns makes bluetoothd abort with `*** buffer overflow detected ***: terminated` (SIGABRT, core dump). systemd restarts it, and the same registration crashes it again. Fixed upstream in BlueZ 5.88 by 5cf94acaea71 and 14347c86fb99; please backport.

**Environment.** Ubuntu, kernel 7.0.0-44-generic, bluez 5.85-4ubuntu0.4, Intel AX211 (USB 8087:0033, btusb, MSFT extension). bluetoothd via a drop-in `ExecStart=/usr/libexec/bluetooth/bluetoothd -E`. `Adv Monitor Manager created with supported features:0x00000001, ... max number of supported monitors:32, max number of supported patterns:16`.

**Reproduce** (as an ordinary user; bleak 3.1.0):

```python
import asyncio
from bleak import BleakScanner
from bleak.args.bluez import OrPattern
from bleak.assigned_numbers import AdvertisementDataType as AD

async def main():
    pats = [OrPattern(0, AD.FLAGS, bytes([v])) for v in range(8)]   # 8+ patterns: see Cause
    s = BleakScanner(lambda d, a: None, scanning_mode="passive", bluez={"or_patterns": pats})
    await s.start(); await asyncio.sleep(5); await s.stop()
asyncio.run(main())
```

Journal:
```
bluetoothd[1125204]: Path /org/bleak/1125638/125132082236224 reserved for Adv Monitor app :1.563822
bluetoothd[1125204]: *** buffer overflow detected ***: terminated
systemd[1]: bluetooth.service: Main process exited, code=dumped, status=6/ABRT
```

**Cause.** `src/adv_monitor.c`, `merged_pattern_send_add_pattern()` and `merged_pattern_send_add_pattern_rssi()`:

```c
uint8_t pattern_count, cp_len;
pattern_count = queue_length(merged_pattern->patterns);
cp_len = sizeof(*cp) + pattern_count * sizeof(struct mgmt_adv_pattern);   /* 34 bytes a pattern */
cp = malloc0(cp_len);
for (e = queue_get_entries(merged_pattern->patterns); e; e = e->next)
        memcpy(&cp->patterns[cp->pattern_count++], pattern, sizeof(*pattern));
```

`cp_len` is a `uint8_t`. With 8 patterns, `1 + 8 * 34 = 273` wraps to 17, the buffer is allocated 17 bytes, and the copy loop writes 273. The RSSI variant (`8 + n * 34`) wraps at the same count. `_FORTIFY_SOURCE` catches the `memcpy` and aborts; without fortify it is a heap overwrite. `parse_patterns()` doesn't check the count against the kernel's `max_num_patterns` (16) either, and `pattern_count` is also a `uint8_t`.

What we actually ran: one monitor of 1280 patterns crashed bluetoothd on every registration (6 times in 11 minutes); 7 patterns per monitor ran cleanly (11 such monitors, 45-58 devices a minute, a 10-minute check with no errors). The 8-pattern threshold follows from the arithmetic; we didn't crash a working system just to confirm the exact count.

**Who can trigger it.** The stock D-Bus policy (`/usr/share/dbus-1/system.d/bluetooth.conf`, `<policy context="default"><allow send_destination="org.bluez"/>`) lets any local account call `AdvertisementMonitorManager1.RegisterMonitor`. We triggered it from a dedicated system account with no capabilities and no device access. So on any machine with `-E`, any local user can crash bluetoothd (dropping every connected Bluetooth device) repeatedly. `-E` is off by default, which limits exposure, but it is the documented way to get passive scanning, so it is common on scanner and IoT hosts.

**Workaround.** Keep each monitor at 7 patterns or fewer, and use several monitors if needed (the kernel allows 32). We did that; on this hardware 11 monitors of 7 patterns each run without errors.

**Fix.** BlueZ 5cf94acaea71 (lengths become `uint64_t`, refused above `UINT16_MAX`) and 14347c86fb99 (patterns past `max_num_patterns` are ignored), in BlueZ 5.88.
