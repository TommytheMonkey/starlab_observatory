"""System › Logs on Starlab's side: only starlab*.service units, levels from Starlab's JSON lines, cursors, and the
page wiring."""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from aobs.coordination.broker import BrokerError
from aobs.web import logs_api as la
from test_rflayout import env, http, planner, rf  # noqa: F401

CUR = "s=61577789bb2f45d0ac02c32025a5ff1c;i=29a8dc;b=b85f6cd3a1e44860b1b2cc3805160925;m=5f282d4e9;t=66181627380af;x=49769042db089013"
LINES = [
    {"__CURSOR": CUR, "__REALTIME_TIMESTAMP": "1796058190676143", "PRIORITY": "6", "_SYSTEMD_UNIT": "starlab.service",
     "MESSAGE": json.dumps({"ts": "x", "level": "WARNING", "logger": "aobs.rules", "msg": "orbital elements refreshed", "failed": [25544]})},
    {"__CURSOR": CUR, "__REALTIME_TIMESTAMP": "1796058191000000", "PRIORITY": "6", "_SYSTEMD_UNIT": "starlab-pirate-watch.service",
     "MESSAGE": "plain text line"},
    {"__CURSOR": CUR, "__REALTIME_TIMESTAMP": "1796058192000000", "PRIORITY": "6", "_SYSTEMD_UNIT": "starlab-pirate-watch.service",
     "MESSAGE": "2026-11-30 12:14:09,954 WARNING aobs.piratewatch: OBS-R05 is not on USB"},
]


def fake(calls: list[list[str]], out: str | None = None):
    def run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[0] == "systemctl":
            return subprocess.CompletedProcess(cmd, 0, "starlab.service enabled enabled\nstarlab-pirate-watch.service enabled enabled\n"
                                                       "ssh.service enabled enabled\nstarlab;x.service enabled enabled\n", "")
        return subprocess.CompletedProcess(cmd, 0, out if out is not None else "\n".join(json.dumps(x) for x in LINES), "")
    return run


def test_units_are_starlab_only() -> None:
    assert la.units(run=fake([])) == ["starlab-pirate-watch.service", "starlab.service"]


def test_read_filters_and_never_passes_raw_input() -> None:
    calls: list[list[str]] = []
    allowed = ["starlab.service", "starlab-pirate-watch.service"]
    out = la.read(allowed, ["starlab.service", "ssh.service"], 4, None, None, "", None, 100, run=fake(calls))
    assert calls[0].count("-u") == 1 and "ssh.service" not in calls[0]
    e = out["entries"]
    assert [x["prio"] for x in e] == [4, 4]                # the fake journal ignores -u; both warnings pass
    assert la.entry(LINES[2])["prio"] == 4 and la.entry(LINES[1])["prio"] == 6 and e[0]["msg"].startswith("aobs.rules orbital elements refreshed failed=[25544]")
    out = la.read(allowed, [], 6, None, None, "PLAIN", None, 100, run=fake(calls))
    assert [x["msg"] for x in out["entries"]] == ["plain text line"]
    with pytest.raises(BrokerError):
        la.read(allowed, ["ssh.service"], 6, None, None, "", None, 10, run=fake([]))
    with pytest.raises(BrokerError):
        la.read(allowed, [], 6, None, None, "", "--output=export", 10, run=fake([]))
    la.read(allowed, [], 6, None, None, "", CUR, 10, run=fake(calls))
    assert calls[-1][-2:] == ["--after-cursor", CUR]


def test_times_become_utc_and_bad_ones_are_refused() -> None:
    assert la._when("2026-11-30T10:00:00Z") == "2026-11-30 10:00:00 UTC"
    with pytest.raises(BrokerError):
        la._when("yesterday; rm -rf /")


def test_logs_page_and_endpoints(http, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(la.subprocess, "run", fake([]))
    assert http("/v1/logs")[0] == 401                                       # needs the sign-in like the rest
    code, d, _ = http("/v1/logs/units", headers={"Authorization": "Bearer t"})
    assert code == 200 and d["units"] == ["starlab-pirate-watch.service", "starlab.service"] and d["brain_url"] is None
    code, d, _ = http("/v1/logs?level=warning", headers={"Authorization": "Bearer t"})
    assert code == 200 and len(d["entries"]) == 2
    code, js, headers = http("/ui/logs.js")
    assert code == 200 and "window.StarlabLogs" in js and "starlab-ask" in js
    page = http("/system/logs")[1]
    assert '<script src="/ui/logs.js"></script>' in page
