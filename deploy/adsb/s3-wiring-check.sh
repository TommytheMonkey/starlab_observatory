#!/usr/bin/env bash
# World Watch S3: prove the dongle Starlab calls OBS-R01 is the one wired to the ADS-B antenna, before readsb.
# Run as tommy (no sudo), after s3-retire-and-enroll-r01.sh:
#
#   /home/tommy/starlab-shadowbroker/deploy/adsb/s3-wiring-check.sh [--seconds 60]
#
# Takes a broker lease on OBS-R01 (so nothing booked can collide; refused if R01 is busy), runs rtl_adsb on it BY
# SERIAL at 1090 MHz for --seconds, then releases the lease. rtl_adsb only listens: no bias tee, no network, nothing
# sent anywhere. rtl_adsb prints noise as messages too (it checks no CRC), so only messages that pass Mode S parity
# count: 112-bit DF17/DF18 whose CRC-24 (generator 0xFFF409) over the first 88 bits equals their last 24 bits.
# Per 10 s it prints those valid messages and the aircraft (ICAO addresses) heard at least twice in the slot.
#   - Valid messages: R01 is on a 1090 MHz antenna with aircraft in view.
#   - Proof it's *this* coax: unplug it at R01's dongle for the slot the script announces (with a 5 s warning);
#     valid messages in that slot should drop to 0 and come back after.
# It also says when the radio itself fails, which a quiet slot alone can't tell apart from an unplugged antenna:
# rtl_adsb exiting (with librtlsdr's last words), the stream stalling (rtl_adsb prints noise lines continuously, so a
# second with none is a dead stream), and OBS-R01 vanishing from USB (its serial gone from sysfs).
set -euo pipefail
SECONDS_RUN=60
[ "${1:-}" = --seconds ] && SECONDS_RUN=${2:?}
[ "$(id -un)" = tommy ] || { echo "run it as tommy, without sudo"; exit 1; }
command -v rtl_adsb >/dev/null || { echo "rtl_adsb not found"; exit 1; }
exec /opt/starlab/venv/bin/python3 - "$SECONDS_RUN" <<'PY'
import collections, pathlib, subprocess, sys, threading, time
from aobs.piratewatch.lease import BrokerClient, LeaseError, LeaseKeeper, read_token

GEN = 0x1FFF409                                   # Mode S CRC-24 generator polynomial (x^24 + ... = 0xFFF409)


def crc24(data: bytes) -> int:
    """Remainder of data * x^24 divided by the Mode S generator: the parity a transmitter appends."""
    v, n = int.from_bytes(data, "big") << 24, len(data) * 8 + 24
    for i in range(n - 1, 23, -1):
        if v >> i & 1:
            v ^= GEN << (i - 24)
    return v & 0xFFFFFF


def valid_icao(line: str) -> str | None:
    """'*8d4840d6202cc371c32ce0576098;' -> '4840D6' if it is a DF17/18 squitter with good parity, else None."""
    if not (line.startswith("*") and line.endswith(";")) or len(line) != 30:
        return None
    try:
        msg = bytes.fromhex(line[1:-1])
    except ValueError:
        return None
    if msg[0] >> 3 not in (17, 18) or crc24(msg[:11]) != int.from_bytes(msg[11:], "big"):
        return None
    return msg[1:4].hex().upper()


assert valid_icao("*8D4840D6202CC371C32CE0576098;") == "4840D6"            # the textbook DF17 example
assert valid_icao("*8D4840D6202CC371C32CE0576099;") is None                # one parity bit wrong
def on_usb(serial: str) -> bool:
    for d in pathlib.Path("/sys/bus/usb/devices").glob("*"):
        try:
            if (d / "serial").read_text().strip() == serial:
                return True
        except OSError:
            continue
    return False


RX, run_s = "OBS-R01", int(sys.argv[1])
if not on_usb(RX):
    sys.exit(f"STOPPED: {RX} is not on USB (no device with that serial)")
client = BrokerClient("http://127.0.0.1:8751", read_token("/home/tommy/.config/observatory/broker.env"))
keeper = LeaseKeeper(client, RX, "adsb-wiring-check", None, ttl_s=run_s + 60, renew_every_s=20,
                     purpose="S3 wiring check: rtl_adsb on 1090 MHz")
try:
    lease = keeper.acquire()
except LeaseError as exc:
    sys.exit(f"STOPPED: no lease on {RX}: {exc} (is it lendable? run s3-retire-and-enroll-r01.sh first)")
print(f"lease on {RX} until {lease['expires_at'][11:19]}Z; listening {run_s} s on 1090 MHz")
raw: collections.Counter[int] = collections.Counter()               # every line rtl_adsb prints, per slot
good: collections.Counter[int] = collections.Counter()              # parity-valid DF17/18, per slot
per_slot: dict[int, collections.Counter[str]] = collections.defaultdict(collections.Counter)
total: collections.Counter[str] = collections.Counter()
last_line = [time.monotonic()]                                      # when rtl_adsb last printed anything
problems: list[str] = []
active: set[str] = set()                                            # problems going on now (printed once)
stderr_tail: collections.deque[str] = collections.deque(maxlen=8)
t0 = time.monotonic()
proc = subprocess.Popen(["rtl_adsb", "-d", RX], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def read() -> None:
    for line in proc.stdout:
        last_line[0] = time.monotonic()
        slot = int((time.monotonic() - t0) // 10)
        line = line.strip()
        if line.startswith("*"):
            raw[slot] += 1
        icao = valid_icao(line)
        if icao:
            good[slot] += 1
            per_slot[slot][icao] += 1
            total[icao] += 1


def read_err() -> None:
    for line in proc.stderr:
        stderr_tail.append(line.strip())


threading.Thread(target=read, daemon=True).start()
threading.Thread(target=read_err, daemon=True).start()


def health(slot: int) -> str:
    """'' when the radio is fine; else what broke. Each problem is printed once, when it starts (a stall again only
    after the stream came back), and remembered for the verdict."""
    quiet = time.monotonic() - last_line[0]
    if proc.poll() is not None:
        kind, why = "exited", f"rtl_adsb exited (code {proc.returncode})"
    elif not on_usb(RX):
        kind, why = "vanished", f"{RX} vanished from USB"
    elif quiet > 1.5:
        kind, why = "stalled", "stream stalled: nothing from rtl_adsb"
    else:
        active.discard("stalled")                                    # the stream is back
        return ""
    if kind not in active:
        active.add(kind)
        tail = [l for l in stderr_tail if l and not l.startswith(("Found ", "  ", "Using device", "Detached",
                                                                   "Found Rafael", "Exact sample", "Tuner gain"))]
        msg = (f"RADIO PROBLEM at {time.monotonic() - t0 - (quiet if kind == 'stalled' else 0):.0f} s: {why}"
               + (f" ({'; '.join(tail[-3:])})" if tail else ""))
        problems.append(msg)
        print(">>> " + msg, flush=True)
    return why
unplug = 2 if run_s >= 40 else None
twice = lambda c: sum(1 for n in c.values() if n >= 2)
print("   slot     valid  aircraft(>=2)   raw lines")
try:
    for slot in range(run_s // 10):
        end = t0 + (slot + 1) * 10
        if unplug is not None and slot == unplug - 1:
            time.sleep(max(0.0, end - 5 - time.monotonic()))
            print(">>> get ready: UNPLUG the coax at R01's dongle in 5 s <<<", flush=True)
        if slot == unplug:
            print(">>> UNPLUG NOW (keep it out until told) <<<", flush=True)
        if unplug is not None and slot == unplug + 1:
            print(">>> PLUG IT BACK IN NOW <<<", flush=True)
        bad = ""
        while time.monotonic() < end:                                # watch the radio every half second
            time.sleep(min(0.5, max(0.0, end - time.monotonic())))
            bad = health(slot) or bad
            if proc.poll() is not None:
                break
        if proc.poll() is not None:
            print(f"  {slot * 10:3d}-{slot * 10 + 10:3d} s  stopped: {bad}", flush=True)
            break
        print(f"  {slot * 10:3d}-{slot * 10 + 10:3d} s  {good[slot]:5d}  {twice(per_slot[slot]):9d}      {raw[slot]:6d}"
              + ("   <- unplugged" if slot == unplug else "") + (f"   <- {bad}" if bad else ""), flush=True)
finally:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    err = "\n".join(stderr_tail)
    keeper.release()
    print(f"lease on {RX} released")
if problems:
    print("the radio failed during the run, so quiet slots say nothing about the antenna:")
    for m in problems:
        print("  " + m)
if proc.returncode not in (0, -15, None) and not raw:
    sys.exit(f"rtl_adsb failed on {RX}: {err.strip()[-400:]}")
ok = sum(good.values())
print(f"total: {ok} valid of {sum(raw.values())} raw messages; {twice(total)} aircraft heard at least twice "
      f"({len(total)} addresses in all) in {run_s} s")
if ok == 0:
    sys.exit("NO valid messages: R01 is not on a working 1090 MHz antenna (or nothing in range). Stop before readsb.")
if unplug is not None:
    b, u, a = good[unplug - 1], good[unplug], good[unplug + 2]
    verdict = ("inconclusive: the radio failed during the test (above)" if problems
               else "the coax you unplugged feeds OBS-R01" if u == 0 and min(b, a) >= 3
               else "inconclusive: valid messages kept coming while unplugged (strong aircraft reach the bare SMA: "
                    "the antenna adds little) or too few around it")
    print(f"unplug test (valid messages per 10 s): before {b}, unplugged {u}, after {a}  -> {verdict}")
PY
