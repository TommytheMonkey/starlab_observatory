"""The page shell (sidebar + tabs, layout only): one address per tool and tab, the same pages behind them, the old
addresses still working, and the sidebar's links matching the routes the station page knows."""

from __future__ import annotations

import pathlib
import re

import pytest

from test_rflayout import env, http, planner, rf  # noqa: F401

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "aobs"
RF_PATHS = ["/hardware/antennas/signal-paths", "/hardware/antennas/history", "/observe/scheduler/calendar",
            "/observe/scheduler/new", "/observe/recordings/library", "/observe/archive", "/hardware/receivers/testing",
            "/hardware/stations", "/system/settings/storage", "/system/logs"]


@pytest.mark.parametrize("path", RF_PATHS + ["/rf"])
def test_every_station_address_serves_the_station_page(http, path: str) -> None:
    code, page, headers = http(path)
    assert code == 200 and "<title>Starlab Observatory</title>" in page and "Parts bin" in page
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert '<script src="/ui/shell.js"></script>' in page


@pytest.mark.parametrize("path,title", [("/watches/piratewatch/hits", "Pirate Watch"), ("/watches/sstv/images", "SSTV Watch"),
                                        ("/watches/stratolink/flights", "STRATOLINK"), ("/piratewatch", "Pirate Watch"),
                                        ("/watches/bluetooth/status", "Bluetooth Watch")])
def test_watch_addresses(http, path: str, title: str) -> None:
    code, page, _ = http(path)
    assert code == 200 and f"<h1>{title}</h1>" in page and '<script src="/ui/shell.js"></script>' in page


def test_shell_script_and_landing(http) -> None:
    code, js, headers = http("/ui/shell.js")
    assert code == 200 and headers["content-type"].startswith("text/javascript") and "window.StarlabShell" in js
    code, _, headers = http("/")
    assert code == 303 and headers["location"] in ("/hardware/antennas/signal-paths", "/setup")


def test_sidebar_links_match_the_routes() -> None:
    js = (SRC / "web" / "shell.js").read_text()
    page = (SRC / "scheduling" / "rf_ui.html").read_text()
    hrefs = re.findall(r'href: "(/[a-z/-]+)"', js)
    assert len(hrefs) == 17 and "/watches/sonde/live" in hrefs and "/observe/scheduler/calendar" in hrefs and "/watches/rf/overview" in hrefs and "/watches/world/status" in hrefs and "/watches/subghz/live" in hrefs and "/watches/aircraft/live" in hrefs and not any("home" in h for h in hrefs)
    routes = set(re.findall(r'^    "([a-z]+/[a-z]+)": \{', page, re.M))
    for h in hrefs:
        key = "/".join(h.strip("/").split("/")[:2])
        assert key.startswith("watches/") or key in routes, h
    # placeholders until those features exist (Stations is live since Field Stations F1)
    assert re.search(r'"observe/archive": \{[^\n]*soon:', page) and not re.search(r'"hardware/stations": \{[^\n]*soon:', page)
    assert re.search(r'key: "observe/archive".*soon: true', js) and not re.search(r'key: "system/logs".*soon: true', js)
    assert not re.search(r'key: "hardware/stations".*soon: true', js)


def test_old_hash_links_still_handled() -> None:
    page = (SRC / "scheduling" / "rf_ui.html").read_text()
    assert "#recording=([A-Za-z0-9_-]{1,64})" in page and '/observe/recordings/library?rec=' in page
    assert 'location.hash === "#stranded"' in page


GROUP_JS = """
global.window = {addEventListener() {}}; global.document = {addEventListener() {}, querySelector() { return null; }};
global.location = {pathname: "/"}; global.history = {replaceState() {}};
require(process.argv[1]);
process.stdout.write(window.StarlabShell.groupWarnings(JSON.parse(process.argv[2]), {prefix: "Scheduler:"}));
"""


def run_group(ws: list[str]) -> str:
    import json
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node not installed")
    return subprocess.run(["node", "-e", GROUP_JS, str(SRC / "web" / "shell.js"), json.dumps(ws)],
                          capture_output=True, text=True, check=True).stdout


def test_unplugged_receivers_are_not_warnings_and_the_rest_is_grouped() -> None:
    rx = [f"R{i:02d}" for i in range(2, 12)]
    ws = ["NOAA 19: no receiver can take this pass: " + "; ".join(f"{r} is not connected" for r in rx[:5]),
          "METEOR-M2 4: no receiver can take this pass: " + "; ".join(f"{r} is not connected" for r in rx[5:]),
          "NOAA 15: no receiver can take this pass: R02 is not connected; R12 is busy with X; R13 is busy",
          "Disk <low>", "Disk <low>"]
    out = run_group(ws)
    warn, quiet = out.split('<div class="muted sl-wg sl-quiet">')
    assert "<b>2 receivers busy:</b> R12, R13" in warn and "not on USB" not in warn and "unplugged" not in warn
    assert warn.count("Disk &lt;low&gt;") == 2 and "<low>" not in out          # summary + details, deduplicated, escaped
    assert "Details (2)" in warn and "NOAA 19" not in warn
    assert quiet.startswith("2 passes not booked because their receivers are unplugged (R02, R03, R04, R05, R06, R07, "
                            "R08, R09, …).") and "Details (2)" in quiet and 'class="banner' not in quiet


def test_only_unplugged_gives_just_the_quiet_line_and_nothing_gives_nothing() -> None:
    out = run_group(["NOAA 19: no receiver can take this pass: OBS-R06 is not connected"])
    assert 'class="banner' not in out and "1 pass not booked because its receiver is unplugged (OBS-R06)" in out
    assert run_group([]) == ""
