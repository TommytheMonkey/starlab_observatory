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
                                        ("/watches/stratolink/flights", "STRATOLINK"), ("/piratewatch", "Pirate Watch")])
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
    assert len(hrefs) == 11 and "/observe/scheduler/calendar" in hrefs and not any("home" in h for h in hrefs)
    routes = set(re.findall(r'^    "([a-z]+/[a-z]+)": \{', page, re.M))
    for h in hrefs:
        key = "/".join(h.strip("/").split("/")[:2])
        assert key.startswith("watches/") or key in routes, h
    # placeholders until those features exist
    for key in ("observe/archive", "hardware/stations"):
        assert re.search(rf'"{key}": \{{[^\n]*soon:', page), key
    assert re.search(r'key: "observe/archive".*soon: true', js) and not re.search(r'key: "system/logs".*soon: true', js)


def test_old_hash_links_still_handled() -> None:
    page = (SRC / "scheduling" / "rf_ui.html").read_text()
    assert "#recording=([A-Za-z0-9_-]{1,64})" in page and '/observe/recordings/library?rec=' in page
    assert 'location.hash === "#stranded"' in page
