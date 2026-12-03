"""deploy/bluewatch/btmon_check.py: an HCI trace passes only if the adapter just listened (passive scan, no
inquiry, no connection, no scan response)."""
from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "bluewatch" / "btmon_check.py"
spec = importlib.util.spec_from_file_location("btmon_check", SCRIPT)
btmon_check = importlib.util.module_from_spec(spec)
sys.modules["btmon_check"] = btmon_check
spec.loader.exec_module(btmon_check)

PASSIVE_EXT = """\
Bluetooth monitor ver 5.85
= Note: Linux version 7.0.0-44-generic (x86_64)                       0.512301
@ MGMT Open: bluetoothd (privileged) version 1.23              {0x0001} 0.512402
< HCI Command: LE Set Extended Scan Parameters (0x08|0x0041) plen 8   #12 [hci0] 2026-12-02 15:40:01.112233
        Own address type: Public (0x00)
        Filter policy: Accept all advertisement (0x00)
        PHYs: 0x01
        Entry 0: LE 1M
          Type: Passive (0x00)
          Interval: 60.000 msec (0x0060)
          Window: 30.000 msec (0x0030)
> HCI Event: Command Complete (0x0e) plen 4                           #13 [hci0] 2026-12-02 15:40:01.113000
      LE Set Extended Scan Parameters (0x08|0x0041) ncmd 1
        Status: Success (0x00)
< HCI Command: LE Set Extended Scan Enable (0x08|0x0042) plen 6       #14 [hci0] 2026-12-02 15:40:01.114000
        Extended scan: Enabled (0x01)
        Filter duplicates: Disabled (0x00)
        Duration: 0 msec (0x0000)
        Period: 0.00 sec (0x0000)
> HCI Event: LE Meta Event (0x3e) plen 42                             #15 [hci0] 2026-12-02 15:40:01.200000
      LE Extended Advertising Report (0x0d)
        Num reports: 1
        Entry 0
          Event type: 0x0013
            Props: 0x0013
              Connectable
              Scannable
              Use legacy advertising PDUs
            Data status: Complete
          Legacy PDU Type: ADV_IND (0x0013)
          Address type: Random (0x01)
          Address: 5A:11:22:33:44:55 (Resolvable)
          RSSI: -71 dBm (0xb9)
"""

ACTIVE_LEGACY = """\
< HCI Command: LE Set Scan Parameters (0x08|0x000b) plen 7            #20 [hci0] 2026-12-02 15:41:00.000000
        Type: Active (0x01)
        Interval: 11.250 msec (0x0012)
        Window: 11.250 msec (0x0012)
        Own address type: Public (0x00)
        Filter policy: Accept all advertisement (0x00)
< HCI Command: LE Set Scan Enable (0x08|0x000c) plen 2                #21 [hci0] 2026-12-02 15:41:00.001000
        Scanning: Enabled (0x01)
        Filter duplicates: Enabled (0x01)
"""

ACTIVE_EXT = PASSIVE_EXT.replace("Type: Passive (0x00)", "Type: Active (0x01)")

INQUIRY = """\
< HCI Command: Inquiry (0x01|0x0001) plen 5                           #30 [hci0] 2026-12-02 15:42:00.000000
        Access code: 0x9e8b33 (General Inquiry)
        Length: 10.24s (0x08)
        Num responses: 0
"""

LE_CONNECT = """\
< HCI Command: LE Extended Create Connection (0x08|0x0043) plen 26    #40 [hci0] 2026-12-02 15:43:00.000000
        Filter policy: Accept list is not used (0x00)
        Own address type: Public (0x00)
        Peer address type: Random (0x01)
        Peer address: 5A:11:22:33:44:55 (Resolvable)
        Initiating PHYs: 0x01
"""

REMOTE_NAME = """\
< HCI Command: Remote Name Request (0x01|0x0019) plen 10              #50 [hci0] 2026-12-02 15:44:00.000000
        Address: 5F:EE:70:43:4E:70 (OUI 5F-EE-70)
        Page scan repetition mode: R2 (0x02)
        Page scan mode: Mandatory (0x00)
        Clock offset: 0x0000
"""

SCAN_RSP_REPORT = """\
> HCI Event: LE Meta Event (0x3e) plen 40                             #60 [hci0] 2026-12-02 15:45:00.000000
      LE Extended Advertising Report (0x0d)
        Num reports: 1
        Entry 0
          Event type: 0x001b
            Props: 0x001b
              Connectable
              Scannable
              Scan response
              Use legacy advertising PDUs
            Data status: Complete
          Legacy PDU Type: SCAN_RSP to an ADV_IND (0x001b)
          Address type: Random (0x01)
          Address: 5A:11:22:33:44:55 (Resolvable)
"""


def run(text: str) -> dict:
    return btmon_check.check(text.splitlines(True))


def test_passive_trace_passes():
    r = run(PASSIVE_EXT)
    assert r["verdict"] == "PASS"
    assert r["passive_scan_setups"] == 1 and r["scan_enables"] == 1 and r["advertising_reports"] == 1
    assert r["violations"] == []


@pytest.mark.parametrize("extra,what", [
    (ACTIVE_LEGACY, "LE Set Scan Parameters (Type: Active)"),
    (INQUIRY, "Inquiry"),
    (LE_CONNECT, "LE Extended Create Connection"),
    (REMOTE_NAME, "Remote Name Request"),
    (SCAN_RSP_REPORT, "scan response received (answer to an active SCAN_REQ)"),
])
def test_any_transmission_fails_even_next_to_a_passive_scan(extra, what):
    r = run(PASSIVE_EXT + extra)
    assert r["verdict"] == "FAIL"
    assert [v["what"] for v in r["violations"]] == [what]


def test_active_extended_scan_fails():
    r = run(ACTIVE_EXT)
    assert r["verdict"] == "FAIL" and r["passive_scan_setups"] == 0


def test_violation_names_target_and_time():
    v = run(LE_CONNECT)["violations"][0]
    assert v["target"] == "5A:11:22:33:44:55" and v["where"] == "#40 2026-12-02 15:43:00.000000"
    assert run(REMOTE_NAME)["violations"][0]["target"] == "5F:EE:70:43:4E:70"


def test_trace_without_passive_setup_is_inconclusive_not_pass():
    only_reports = PASSIVE_EXT.split("> HCI Event: LE Meta Event")[0].split("< HCI Command")[0]
    assert run(only_reports)["verdict"] == "INCONCLUSIVE"
    assert run("")["verdict"] == "INCONCLUSIVE"


def test_advertising_is_noted():
    adv = """\
< HCI Command: LE Set Extended Advertising Enable (0x08|0x0039) plen 6 #70 [hci0] 2026-12-02 15:46:00.000000
        Extended advertising: Enabled (0x01)
        Number of sets: 1
"""
    r = run(PASSIVE_EXT + adv)
    assert r["verdict"] == "PASS" and any("advertising" in n for n in r["notes"])


@pytest.mark.parametrize("text,code", [(PASSIVE_EXT, 0), (PASSIVE_EXT + INQUIRY, 1), ("", 2)])
def test_cli_exit_codes(tmp_path, text, code):
    f = tmp_path / "trace.txt"
    f.write_text(text)
    assert subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True).returncode == code


def test_summary_lines():
    assert btmon_check.summary(run(PASSIVE_EXT)).startswith("passive scan only (1 passive setups, 1 advertising")
    assert btmon_check.summary(run(PASSIVE_EXT + LE_CONNECT)) == \
        "LE Extended Create Connection #40 2026-12-02 15:43:00.000000 5A:11:22:33:44:55"
    assert "no passive scan" in btmon_check.summary(run(""))


# btmon -r writing to a file cuts long names to 80 columns (seen on observatory, 2026-12-03)
TRUNCATED_PASSIVE = PASSIVE_EXT.replace("LE Set Extended Scan Parameters (0x08|0x0041)", "LE Set Extended Sca.. (0x08|0x0041)") \
                               .replace("LE Set Extended Scan Enable (0x08|0x0042)", "LE Set Extended Sca.. (0x08|0x0042)")
TRUNCATED_CONNECT = LE_CONNECT.replace("LE Extended Create Connection (0x08|0x0043)", "LE Extended Create.. (0x08|0x0043)")
TRUNCATED_NAME = REMOTE_NAME.replace("Remote Name Request (0x01|0x0019)", "Remote Name Reque.. (0x01|0x0019)")


def test_truncated_names_are_matched_by_opcode():
    assert run(TRUNCATED_PASSIVE)["verdict"] == "PASS"
    r = run(TRUNCATED_PASSIVE + TRUNCATED_CONNECT + TRUNCATED_NAME)
    assert r["verdict"] == "FAIL"
    assert [v["what"] for v in r["violations"]] == ["LE Extended Create Connection", "Remote Name Request"]


def test_real_observatory_lines_parse():
    # verbatim from the 2026-12-03 check trace: advertising *disabled* at a bluetoothd restart is not a note
    real = """\
< HCI Command: LE Set Extended Adv.. (0x08|0x0039) plen 2  #51 [hci0] 64.443969
        Extended advertising: Disabled (0x00)
        Number of sets: Disable all sets (0x00)
< HCI Command: Write Scan Enable (0x03|0x001a) plen 1       #21 [hci0] 4.654021
        Scan enable: Page Scan (0x02)
"""
    r = run(real)
    assert r["verdict"] == "INCONCLUSIVE" and r["violations"] == [] and not any("advertising" in n for n in r["notes"])
    assert btmon_check.Block("<", "HCI Command: LE Set Extended Adv.. (0x08|0x0039) plen 2  #51 [hci0] 64.443969").opcode == (0x08, 0x39)
