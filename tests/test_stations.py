"""Field Stations F1: enrollment, the node agent (run for real on localhost), health, quiet-during-a-session alerts
and product sync. Off stations are normal; only a station that goes quiet while holding a session alerts."""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import ipaddress
import json
import os
import pathlib
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any

import pytest

from aobs.db import init_db, make_engine
from aobs.stations import api as sapi
from aobs.stations.service import NodeClient, StationError, Stations
from test_rflayout import env, http, planner, rf  # noqa: F401

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "aobs"
BRAIN_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFybhqTxsDwr7z7RwLvcruFb36yV1iXs92ldj1LO9Ckp brain@monkeybrain->stations"
PEERS = [{"hostname": "comet-1", "dns": "comet-1.example-tailnet.ts.net", "os": "linux", "ips": ["100.100.100.4", "fd7a::1"], "online": True},
         {"hostname": "macbook2026", "dns": "macbook2026.example-tailnet.ts.net", "os": "macOS", "ips": ["100.100.100.5"], "online": True},
         {"hostname": "kphone", "dns": "kphone.example-tailnet.ts.net", "os": "iOS", "ips": ["100.1.1.1"], "online": True}]
T0 = dt.datetime(2026, 12, 1, 15, 0, tzinfo=dt.timezone.utc)


def load_agent():
    spec = importlib.util.spec_from_file_location("starlab_node_agent", SRC / "node" / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    return mod


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> dt.datetime:
        return self.t


class FakeNode:
    def __init__(self) -> None:
        self.up, self.health = True, {"hold": {"active": False}, "outbox": {"files": 0}, "sdrs": []}
        self.files: dict[str, bytes] = {}
        self.confirmed: list[dict[str, Any]] = []
        self.damage = False

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if not self.up:
            raise urllib.error.URLError("timed out")
        if path == "/v1/health":
            return {**self.health, "outbox": {"files": len(self.files)}}
        if path == "/v1/products":
            return {"products": [{"path": k, "bytes": len(v), "sha256": hashlib.sha256(v).hexdigest()} for k, v in self.files.items()]}
        if path == "/v1/products/confirm":
            self.confirmed += body["files"]
            for f in body["files"]:
                self.files.pop(f["path"], None)
            return {"deleted": [f["path"] for f in body["files"]]}
        raise AssertionError(path)

    def download(self, rel: str, dest: pathlib.Path) -> None:
        dest.write_bytes(self.files[rel] + (b"x" if self.damage else b""))


@pytest.fixture
def st(tmp_path: pathlib.Path):
    engine = make_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}")
    init_db(engine)
    cfg = {"brain_key": BRAIN_KEY, "brain_from": "100.100.100.2"}
    notes: list[tuple[str, str, dict[str, Any]]] = []
    node = FakeNode()
    clock = Clock()
    s = Stations(engine, tmp_path / "secrets", tmp_path / "data", lambda: cfg, lambda k, t, d: notes.append((k, t, d)),
                 clock=clock, peers=lambda: PEERS, client=lambda ip, tok: node)
    s.cfg, s.notes, s.fake, s.clk = cfg, notes, node, clock  # type: ignore[attr-defined]
    return s


def enroll(s: Stations, host: str = "comet-1") -> tuple[str, dict[str, Any]]:
    res = s.add(host, "", "owner")
    code = res["code"]
    got = s.enroll(code)
    s.enrolled({"code": code, "user": "starlab-agent", "sudo": True, "os": "Linux 6.12", "host_keys": ["ssh-ed25519 " + "A" * 68],
                "tailscale_ip": PEERS[0]["ips"][0], "notes": []})
    return res["station"]["id"], got


# ---- enrollment
def test_add_looks_the_machine_up_on_the_tailnet(st: Stations) -> None:
    with pytest.raises(StationError, match="isn't on the tailnet"):
        st.add("nowhere", "", "owner")
    with pytest.raises(StationError, match="runs iOS"):
        st.add("kphone", "", "owner")
    with pytest.raises(StationError, match="Tailscale name"):
        st.add("bad host; rm -rf /", "", "owner")
    a = st.add("comet-1.example-tailnet.ts.net", "Comet (H-line)", "owner")
    assert a["station"]["kind"] == "linux" and a["station"]["state"] == "pending" and a["station"]["tailscale_ip"] == "100.100.100.4"
    assert a["station"]["id"] == "comet-1" and a["station"]["name"] == "Comet (H-line)"
    assert st.add("macbook2026", "", "owner")["station"]["kind"] == "mac"
    with pytest.raises(StationError, match="already a station"):
        st.add("comet-1", "", "owner")
    st.cfg["brain_key"] = ""                                               # type: ignore[attr-defined]
    with pytest.raises(StationError, match="brain's station key"):
        st.add("other", "", "owner")


def test_the_code_works_once_and_expires(st: Stations, tmp_path: pathlib.Path) -> None:
    code = st.add("comet-1", "", "owner")["code"]
    assert len(code) >= 30
    with st.engine.connect() as conn:                                     # only a hash is stored
        assert code not in json.dumps([dict(r) for r in conn.execute(__import__("sqlalchemy").text("SELECT * FROM stations")).mappings()], default=str)
    got = st.enroll(code)
    assert got["station_id"] == "comet-1" and got["brain_key"] == BRAIN_KEY and got["brain_from"] == "100.100.100.2"
    tok = tmp_path / "secrets" / "stations" / "comet-1.token"
    assert tok.read_text().strip() == got["token"] and oct(tok.stat().st_mode & 0o777) == "0o600"
    assert oct((tmp_path / "secrets" / "stations").stat().st_mode & 0o777) == "0o700"
    with pytest.raises(StationError, match="already used"):
        st.enroll(code)
    st.enrolled({"code": code, "user": "starlab-agent", "sudo": True, "host_keys": ["bogus key", "ssh-ed25519 " + "B" * 68]})
    s = st.public(st.get("comet-1"))
    assert s["state"] == "enrolled" and s["host_keys"] == ["ssh-ed25519 " + "B" * 68] and s["sudo"] is True
    with pytest.raises(StationError):
        st.enrolled({"code": code})                                        # burned
    code2 = st.new_code("comet-1", "owner")["code"]
    st.clk.t += dt.timedelta(minutes=31)                                    # type: ignore[attr-defined]
    with pytest.raises(StationError, match="expired"):
        st.enroll(code2)


def test_a_mac_never_gets_sudo_for_the_brain(st: Stations) -> None:
    code = st.add("macbook2026", "", "owner")["code"]
    st.enroll(code)
    st.enrolled({"code": code, "user": "tommy", "sudo": True})
    assert st.public(st.get("macbook2026"))["sudo"] is False


def test_install_command(st: Stations) -> None:
    assert sapi.command("https://observatory.example-tailnet.ts.net", "abc_DEF-123", "linux") == (
        "curl -fsSL https://observatory.example-tailnet.ts.net/node/install.sh | sudo sh -s -- https://observatory.example-tailnet.ts.net abc_DEF-123")
    assert "| sh -s --" in sapi.command("https://o", "c", "mac") and "sudo" not in sapi.command("https://o", "c", "mac")
    subprocess.run(["sh", "-n"], input=sapi.INSTALL_SH, text=True, check=True)


# ---- health, quiet, products
def test_offline_is_normal_but_quiet_during_a_session_alerts_once(st: Stations) -> None:
    sid, _ = enroll(st)
    assert st.round() == {sid: "ok"} and st.public(st.get(sid))["online"]
    st.fake.up = False                                                     # type: ignore[attr-defined]
    st.clk.t += dt.timedelta(minutes=10)                                    # type: ignore[attr-defined]
    st.round()
    assert st.notes == [] and not st.public(st.get(sid))["online"]          # type: ignore[attr-defined]
    st.fake.up = True                                                      # type: ignore[attr-defined]
    st.fake.health["hold"] = {"active": True, "reason": "GOES session"}     # type: ignore[attr-defined]
    st.round()
    st.fake.up = False                                                     # type: ignore[attr-defined]
    st.clk.t += dt.timedelta(seconds=60)                                    # type: ignore[attr-defined]
    st.round()
    assert st.notes == []                                                  # type: ignore[attr-defined]  # not yet 90 s
    st.clk.t += dt.timedelta(seconds=60)                                    # type: ignore[attr-defined]
    st.round()
    st.round()
    assert [(k, d["quiet"]) for k, _, d in st.notes] == [("station", True)]  # type: ignore[attr-defined]
    assert "went quiet during a session" in st.notes[0][1]                   # type: ignore[attr-defined]
    st.fake.up = True                                                      # type: ignore[attr-defined]
    st.round()
    assert [(k, d["quiet"]) for k, _, d in st.notes] == [("station", True), ("station", False)]  # type: ignore[attr-defined]


def test_products_are_pulled_checked_and_only_then_deleted_on_the_station(st: Stations, tmp_path: pathlib.Path) -> None:
    sid, _ = enroll(st)
    st.fake.files = {"sessions/s1/goes-18/fd.png": b"image", "sessions/s1/log.txt": b"log"}  # type: ignore[attr-defined]
    st.fake.damage = True                                                  # type: ignore[attr-defined]
    st.round()
    assert st.fake.confirmed == [] and not (tmp_path / "data" / "sessions" / "s1" / "log.txt").exists()  # type: ignore[attr-defined]
    st.fake.damage = False                                                 # type: ignore[attr-defined]
    assert st.round()[sid] == "ok, 2 product(s) pulled"
    assert (tmp_path / "data" / "sessions" / "s1" / "goes-18" / "fd.png").read_bytes() == b"image"
    assert {f["path"] for f in st.fake.confirmed} == {"sessions/s1/goes-18/fd.png", "sessions/s1/log.txt"}  # type: ignore[attr-defined]
    assert not list((tmp_path / "data" / "sessions").rglob("*.part"))


def test_product_paths_from_a_station_cannot_escape(st: Stations, tmp_path: pathlib.Path) -> None:
    sid, _ = enroll(st)
    st.fake.files = {"sessions/../../etc/passwd": b"x", "../x": b"x", "sessions/s1/ok.txt": b"ok"}  # type: ignore[attr-defined]
    st.round()
    assert not (tmp_path / "etc").exists() and (tmp_path / "data" / "sessions" / "s1" / "ok.txt").exists()
    assert [f["path"] for f in st.fake.confirmed] == ["sessions/s1/ok.txt"]  # type: ignore[attr-defined]


# ---- the node agent itself, on localhost
@pytest.fixture
def node(tmp_path: pathlib.Path):
    ag = load_agent()
    ag.network_pluto = lambda: None                                        # no network probing in tests
    tok = tmp_path / "token"
    tok.write_text("node-token-123\n")
    cfg = {"station_id": "comet-1", "token_file": str(tok), "outbox": str(tmp_path / "outbox")}
    n = ag.Node(cfg)
    srv = ag.Server(("127.0.0.1", 0), ag.make_handler(n))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield ag, n, srv, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_the_node_answers_only_the_tailnet_with_the_token(node, monkeypatch) -> None:
    ag, n, srv, url = node
    with pytest.raises(urllib.error.HTTPError) as e:                       # 127.0.0.1 is not a Tailscale address
        urllib.request.urlopen(urllib.request.Request(url + "/v1/health", headers={"Authorization": "Bearer node-token-123"}))
    assert e.value.code == 403
    monkeypatch.setattr(ag, "TAILNET", ipaddress.ip_network("127.0.0.0/8"))
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(urllib.request.Request(url + "/v1/health", headers={"Authorization": "Bearer wrong"}))
    assert e.value.code == 401
    c = NodeClient("127.0.0.1", "node-token-123", port=srv.server_address[1])
    h = c.call("GET", "/v1/health")
    assert h["station_id"] == "comet-1" and h["disk"]["free_bytes"] > 0 and h["outbox"] == {"files": 0, "bytes": 0}
    assert isinstance(h["sdrs"], list) and h["hold"]["active"] is False


def test_node_products_hold_and_confirm(node, monkeypatch, tmp_path: pathlib.Path) -> None:
    ag, n, srv, url = node
    monkeypatch.setattr(ag, "TAILNET", ipaddress.ip_network("127.0.0.0/8"))
    monkeypatch.setattr(ag, "IS_MAC", False)
    f = tmp_path / "outbox" / "sessions" / "s1" / "img.png"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"pixels")
    old = time.time() - 60
    os.utime(f, (old, old))
    (tmp_path / "outbox" / "stray.txt").write_bytes(b"not in a session")
    c = NodeClient("127.0.0.1", "node-token-123", port=srv.server_address[1])
    prods = c.call("GET", "/v1/products")["products"]
    assert [p["path"] for p in prods] == ["sessions/s1/img.png"] and prods[0]["sha256"] == hashlib.sha256(b"pixels").hexdigest()
    dest = tmp_path / "got.png"
    c.download("sessions/s1/img.png", dest)
    assert dest.read_bytes() == b"pixels"
    with pytest.raises(urllib.error.HTTPError):
        c.download("sessions/../../token", tmp_path / "x")
    assert c.call("POST", "/v1/products/confirm", {"files": [{"path": "sessions/s1/img.png", "sha256": "0" * 64}]})["kept"]
    assert f.exists()                                                      # wrong hash: kept
    c.call("POST", "/v1/products/confirm", {"files": [{"path": "sessions/s1/img.png", "sha256": prods[0]["sha256"]}]})
    assert not f.exists() and not f.parent.exists()
    held = c.call("POST", "/v1/hold", {"seconds": 600, "reason": "GOES"})
    assert held["held_until"] > time.time() and c.call("GET", "/v1/health")["hold"]["reason"] == "GOES"
    c.call("DELETE", "/v1/hold")
    assert c.call("GET", "/v1/health")["hold"]["active"] is False


def test_node_never_binds_outside_the_tailnet_and_checks_the_brain_key() -> None:
    ag = load_agent()
    line = ag.key_line(BRAIN_KEY, "100.100.100.2")
    assert line.startswith('from="100.100.100.2",no-agent-forwarding,no-port-forwarding,no-X11-forwarding,no-user-rc ssh-ed25519 ')
    with pytest.raises(SystemExit):
        ag.key_line("ssh-rsa AAAA evil", "100.100.100.2")
    with pytest.raises(ValueError):
        ag.key_line(BRAIN_KEY, "0.0.0.0; rm")
    assert "0.0.0.0" not in (SRC / "node" / "agent.py").read_text().split("def run(")[1].split("def _get_json")[0].replace(
        "never 0.0.0.0", "")


def test_node_authorized_keys_replaces_its_own_line_only(tmp_path: pathlib.Path) -> None:
    ag = load_agent()
    ak = tmp_path / ".ssh" / "authorized_keys"
    ak.parent.mkdir()
    ak.write_text("ssh-ed25519 AAAAother tommy@laptop\n")
    for _ in range(2):
        ag.add_authorized_key(ak, ag.key_line(BRAIN_KEY, "100.100.100.2"), None)
    lines = ak.read_text().splitlines()
    assert lines[0] == "ssh-ed25519 AAAAother tommy@laptop" and len(lines) == 2 and oct(ak.stat().st_mode & 0o777) == "0o600"


def test_sdr_detection_from_sysfs(monkeypatch, tmp_path: pathlib.Path) -> None:
    ag = load_agent()
    monkeypatch.setattr(ag, "IS_MAC", False)
    import pathlib as pl
    root = tmp_path / "sys" / "bus" / "usb" / "devices"
    for name, v, p, ser in (("1-1.2", "0bda", "2838", "00000001"), ("1-1.3", "1d6b", "0002", None), ("1-1.4", "0456", "b673", "1044730a")):
        d = root / name
        d.mkdir(parents=True)
        (d / "idVendor").write_text(v)
        (d / "idProduct").write_text(p)
        if ser:
            (d / "serial").write_text(ser)
    real = pl.Path
    monkeypatch.setattr(ag.pathlib, "Path", lambda x="": real(str(tmp_path) + x) if str(x).startswith("/sys") else real(x))
    got = ag.usb_sdrs()
    assert [(s["kind"], s["serial"]) for s in got] == [("RTL-SDR", "00000001"), ("PlutoSDR", "1044730a")]


# ---- the HTTP routes
def test_http_enrollment_round_trip(http, env, monkeypatch) -> None:
    env.cfg.raw["stations"] = {"brain_key": BRAIN_KEY, "brain_from": "100.100.100.2", "poll": False,
                               "starlab_url": "https://observatory.example-tailnet.ts.net"}
    import aobs.stations.service as svc
    monkeypatch.setattr(svc, "tailnet_peers", lambda: PEERS)
    code, body, _ = http("/v1/stations", "POST", {"hostname": "comet-1"})
    assert code == 401                                                     # not signed in
    auth = {"Authorization": "Bearer t"}
    code, body, _ = http("/v1/stations", "POST", {"hostname": "comet-1"}, auth)
    assert code == 200 and body["command"].startswith("curl -fsSL https://observatory.example-tailnet.ts.net/node/install.sh | sudo sh -s -- ")
    c = body["command"].split()[-1]
    code, script, _ = http("/node/install.sh")
    assert code == 200 and "agent.py" in script
    code, agent, _ = http("/node/agent.py")
    assert code == 200 and "def install(" in agent
    code, got, headers = http(f"/node/enroll?code={c}")
    assert code == 200 and got["station_id"] == "comet-1" and headers["cache-control"] == "no-store"
    assert http(f"/node/enroll?code={c}")[0] == 410
    code, done, _ = http("/node/enrolled", "POST", {"code": c, "user": "starlab-agent", "sudo": True, "os": "Linux"})
    assert code == 200 and "enrolled" in done["message"]
    code, lst, _ = http("/v1/stations", "GET", None, auth)
    assert [s["state"] for s in lst["stations"]] == ["enrolled"] and "token" not in json.dumps(lst)
    code, rm, _ = http("/v1/stations/comet-1", "DELETE", None, auth)
    assert code == 200 and "userdel -r starlab-agent" in rm["on_the_station"]


def test_stations_page_is_live_not_soon(http) -> None:
    code, page, _ = http("/hardware/stations")
    assert code == 200 and '<script src="/ui/stations.js"></script>' in page
    code, js, _ = http("/ui/stations.js")
    assert code == 200 and "StarlabStations" in js
    assert 'key: "hardware/stations", name: "Stations", href: "/hardware/stations", soon' not in (SRC / "web" / "shell.js").read_text()


def test_migration_9_adds_stations_and_keeps_everything_else(tmp_path: pathlib.Path) -> None:
    from sqlalchemy import inspect, text

    from aobs.db.migrate import current_version, migrate
    from aobs.db.schema import SCHEMA_VERSION
    e = make_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}")
    init_db(e)
    with e.begin() as conn:                                                 # wind back to schema 8
        conn.execute(text("DROP TABLE stations"))
        conn.execute(text("UPDATE schema_info SET value='8' WHERE key='schema_version'"))
    before = set(inspect(e).get_table_names())
    out = migrate(e)
    assert out["steps"] == ["9: field stations"] and current_version(e) == SCHEMA_VERSION == 9
    assert set(inspect(e).get_table_names()) == before | {"stations"}


def test_node_never_touches_sdrs_drivers_packages_or_udev() -> None:
    """Enrolling a station mid-session (e.g. comet-1 recording through sdrplay_apiService) must be safe: discovery is
    sysfs only, and the installer runs no package manager, no SDR tools and no udev, and restarts only its own unit."""
    import re as _re
    src = (SRC / "node" / "agent.py").read_text()
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#") and '"""' not in ln)
    assert not _re.search(r"apt-get|dpkg|pip |brew |udevadm|/etc/udev|rules\.d/[^s]|SoapySDR|soapy|sdrplay_api|rtl_test|"
                          r"libusb|ioctl|/dev/bus/usb", code, _re.I)
    cmds = _re.findall(r'(?:_run|subprocess\.(?:run|Popen))\(\[\s*"?([\w.-]+)', code)
    assert set(cmds) <= {"system_profiler", "sntp", "timedatectl", "pmset", "caffeinate", "launchctl", "id", "useradd",
                         "getent", "usermod", "visudo", "sudo", "augenrules", "systemctl", "ts"}, set(cmds)
    assert set(_re.findall(r'"systemctl", "(?:enable", "--now"|restart)", "([\w.-]+)"', code)) == {"starlab-node.service"}


def test_audit_rule_only_where_auditd_is_installed(monkeypatch, tmp_path: pathlib.Path) -> None:
    """comet-1, 2026-11-30: no auditd, and the installer crashed calling augenrules. Without auditd: nothing written,
    nothing run, a note. With it: the rule is written and loaded; a failing load is a note, not a crash."""
    ag = load_agent()
    ran: list[list[str]] = []
    monkeypatch.setattr(ag.subprocess, "run", lambda argv, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    monkeypatch.setattr(ag.shutil, "which", lambda name: None)
    notes: list[str] = []
    assert ag.audit_rule(998, notes, str(tmp_path / "rules.d")) is False
    assert ran == [] and not (tmp_path / "rules.d").exists() and "auditd isn't installed" in notes[0]
    (tmp_path / "rules.d").mkdir()
    monkeypatch.setattr(ag.shutil, "which", lambda name: f"/usr/sbin/{name}")
    assert ag.audit_rule(998, notes, str(tmp_path / "rules.d")) is True
    assert ran == [["augenrules", "--load"]] and "-F auid=998 -k starlab-agent" in (tmp_path / "rules.d" / "starlab-agent.rules").read_text()

    def boom(argv: list[str], **k: Any) -> Any:
        raise FileNotFoundError(argv[0])
    monkeypatch.setattr(ag.subprocess, "run", boom)
    notes.clear()
    assert ag.audit_rule(998, notes, str(tmp_path / "rules.d")) is False and "couldn't be loaded" in notes[0]
