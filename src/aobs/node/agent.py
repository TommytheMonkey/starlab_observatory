#!/usr/bin/env python3
"""starlab-node: the small service on a field station (a Pi or a Mac with receivers of its own). Field Stations F1.

One file, standard library only, Python 3.9+, so a station needs nothing but python3. Starlab serves this file at
/node/agent.py; `install` sets the station up, `run` is the service.

What it does
- Listens only on the station's Tailscale address (100.64.0.0/10), port 8765, and answers only requests from a
  Tailscale address that carry the station's token (Authorization: Bearer, kept at mode 600 on both sides).
- GET  /v1/health    every 30 s from Starlab: CPU temperature, load, disk, clock sync, SDRs present, battery (Mac),
                     whether a session holds the machine awake, products waiting
- GET  /v1/sdrs      SDRs on USB (RTL-SDR, Airspy, Airspy HF+, SDRplay, HackRF, PlutoSDR) and a PlutoSDR on the network
- POST /v1/hold      {"seconds": N, "reason": ""}: keep the machine awake (Mac: caffeinate, also with the lid closed
                     on power); DELETE /v1/hold ends it
- GET  /v1/products  files waiting in the outbox (sessions/<session-id>/...), with size and sha256
- GET  /v1/products/file?path=...   one file
- POST /v1/products/confirm  {"files": [{"path", "sha256"}]}: Starlab has them; delete those whose hash matches.
  Products stay on the station until then.

Install (run by the one command Starlab shows; never asks for or stores a password)
- Linux (a dedicated radio machine, as root): system user starlab-node runs the service (systemd); the brain's
  account starlab-agent gets sudo, logged like on observatory (sudo I/O logs + an auditd rule) and the brain's
  key, usable only from monkeybrain's Tailscale address.
- macOS (a personal machine, no root): a launchd agent under the user; the brain's key in the user's
  authorized_keys (same from= restriction), no sudo for the brain. Admin steps are printed for the owner.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import http.server
import ipaddress
import json
import os
import pathlib
import platform
import pwd
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

VERSION = "1"
PORT = 8765
TAILNET = ipaddress.ip_network("100.64.0.0/10")
IS_MAC = sys.platform == "darwin"
# (vendor, product or None for any) -> kind
USB_SDRS = {("0bda", "2838"): "RTL-SDR", ("0bda", "2832"): "RTL-SDR", ("1d50", "60a1"): "Airspy R2/Mini",
            ("03eb", "800c"): "Airspy HF+", ("1df7", None): "SDRplay", ("1d50", "6089"): "HackRF One",
            ("0456", "b673"): "PlutoSDR", ("0456", "b674"): "PlutoSDR (DFU)"}
PLUTO_ADDRS = ("192.168.2.1", "pluto.local")
OUTBOX_PART = re.compile(r"^sessions/[A-Za-z0-9_.-]{1,64}(/[A-Za-z0-9 _.+-]{1,128}){1,6}$")


# ---------------------------------------------------------------------------------------------------- checks
def _run(argv: list[str], timeout: float = 10) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def tailscale_bin() -> str | None:
    for p in (shutil.which("tailscale"), "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
              "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale"):
        if p and os.path.exists(p):
            return p
    return None


def tailscale_ip() -> str | None:
    ts = tailscale_bin()
    out = _run([ts, "ip", "-4"]) if ts else ""
    for line in out.split():
        try:
            if ipaddress.ip_address(line) in TAILNET:
                return line
        except ValueError:
            continue
    return None


def usb_sdrs() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if IS_MAC:
        try:
            tree = json.loads(_run(["system_profiler", "SPUSBDataType", "-json"], 30) or "{}")
        except ValueError:
            tree = {}

        def walk(items: list[dict[str, Any]]) -> None:
            for it in items or []:
                v = str(it.get("vendor_id", "")).split()[0].lower().replace("0x", "")
                p = str(it.get("product_id", "")).lower().replace("0x", "")
                kind = USB_SDRS.get((v, p)) or USB_SDRS.get((v, None))
                if kind:
                    found.append({"kind": kind, "usb_id": f"{v}:{p}", "product": it.get("_name"),
                                  "serial": it.get("serial_num"), "where": it.get("location_id")})
                walk(it.get("_items") or [])
        walk(tree.get("SPUSBDataType") or [])
        return found
    base = pathlib.Path("/sys/bus/usb/devices")
    for d in sorted(base.glob("*")) if base.exists() else []:
        try:
            v, p = (d / "idVendor").read_text().strip(), (d / "idProduct").read_text().strip()
        except OSError:
            continue
        kind = USB_SDRS.get((v, p)) or USB_SDRS.get((v, None))
        if not kind:
            continue
        rd = lambda n: (d / n).read_text().strip() if (d / n).exists() else None  # noqa: E731
        found.append({"kind": kind, "usb_id": f"{v}:{p}", "product": rd("product"), "serial": rd("serial"),
                      "where": d.name})
    return found


def network_pluto() -> dict[str, Any] | None:
    for host in PLUTO_ADDRS:
        try:
            with socket.create_connection((host, 30431), timeout=0.7):      # iiod
                return {"kind": "PlutoSDR", "connection": "network", "where": host}
        except OSError:
            continue
    return None


def sdrs() -> list[dict[str, Any]]:
    out = usb_sdrs()
    net = network_pluto()
    if net and not any(s["kind"].startswith("PlutoSDR") for s in out):
        out.append(net)
    return out


def cpu_temp() -> float | None:
    for z in sorted(pathlib.Path("/sys/class/thermal").glob("thermal_zone*/temp")) if not IS_MAC else []:
        try:
            return round(int(z.read_text()) / 1000, 1)
        except (OSError, ValueError):
            continue
    return None                                         # macOS: needs root (powermetrics); not asked for


def clock() -> dict[str, Any]:
    if IS_MAC:
        m = re.search(r"([+-]\d+\.\d+) \+/-", _run(["sntp", "-t", "2", "time.apple.com"], 6))
        return {"synced": abs(float(m.group(1))) < 0.5 if m else None, "offset_s": float(m.group(1)) if m else None}
    v = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"]).strip()
    return {"synced": {"yes": True, "no": False}.get(v)}


def battery() -> dict[str, Any] | None:
    if not IS_MAC:
        return None
    out = _run(["pmset", "-g", "batt"])
    if not out:
        return None
    m = re.search(r"(\d+)%", out)
    return {"on_battery": "Battery Power" in out, "percent": int(m.group(1)) if m else None}


# ---------------------------------------------------------------------------------------------------- the node
class Node:
    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.token = pathlib.Path(cfg["token_file"]).read_text().strip()
        self.outbox = pathlib.Path(cfg["outbox"])
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.hold_proc: subprocess.Popen[bytes] | None = None
        self.hold_until = 0.0
        self.hold_reason = ""
        self.started = time.time()
        self.lock = threading.Lock()

    def health(self) -> dict[str, Any]:
        du = shutil.disk_usage(str(self.outbox))
        files = [p for p in self.outbox.rglob("*") if p.is_file() and not p.name.endswith(".part")]
        hold = self.hold_until > time.time()
        bat = battery()
        out = {"station_id": self.cfg["station_id"], "version": VERSION, "hostname": socket.gethostname(),
               "os": f"{platform.system()} {platform.release()}", "machine": platform.machine(),
               "time": time.time(), "uptime_s": round(time.time() - self.started),
               "cpu_temp_c": cpu_temp(), "load": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
               "disk": {"path": str(self.outbox), "free_bytes": du.free, "total_bytes": du.total},
               "clock": clock(), "sdrs": sdrs(), "battery": bat,
               "hold": {"active": hold, "until": self.hold_until if hold else None, "reason": self.hold_reason if hold else ""},
               "outbox": {"files": len(files), "bytes": sum(p.stat().st_size for p in files)},
               "sample_drops": None}             # per session, from the decoders (F3)
        if hold and bat and bat.get("on_battery"):
            out["warnings"] = ["on battery during a session: plug the Mac in (it may sleep or run flat)"]
        return out

    def hold(self, seconds: float, reason: str) -> dict[str, Any]:
        seconds = max(60.0, min(float(seconds), 24 * 3600.0))
        with self.lock:
            self._end_hold()
            self.hold_until, self.hold_reason = time.time() + seconds, reason[:200]
            if IS_MAC:          # -d display, -i idle, -m disk, -s system (on AC, also with the lid closed), -u user
                self.hold_proc = subprocess.Popen(["caffeinate", "-dimsu", "-t", str(int(seconds))])
        return {"held_until": self.hold_until, "caffeinate": IS_MAC}

    def _end_hold(self) -> None:
        if self.hold_proc and self.hold_proc.poll() is None:
            self.hold_proc.terminate()
        self.hold_proc, self.hold_until, self.hold_reason = None, 0.0, ""

    def end_hold(self) -> dict[str, Any]:
        with self.lock:
            self._end_hold()
        return {"held": False}

    def _path(self, rel: str) -> pathlib.Path:
        if not OUTBOX_PART.match(rel or "") or ".." in rel.split("/"):
            raise ValueError("bad path")
        p = (self.outbox / rel).resolve()
        if self.outbox.resolve() not in p.parents:
            raise ValueError("bad path")
        return p

    def products(self) -> list[dict[str, Any]]:
        out = []
        for p in sorted(self.outbox.rglob("*")):
            if not p.is_file() or p.name.endswith(".part"):
                continue
            rel = p.relative_to(self.outbox).as_posix()
            if not OUTBOX_PART.match(rel):
                continue
            st = p.stat()
            if time.time() - st.st_mtime < 5:            # still being written
                continue
            out.append({"path": rel, "bytes": st.st_size, "mtime": st.st_mtime, "sha256": sha256(p)})
        return out[:2000]

    def confirm(self, files: list[dict[str, Any]]) -> dict[str, Any]:
        done, kept = [], []
        for f in files:
            try:
                p = self._path(str(f.get("path")))
            except ValueError:
                kept.append(f.get("path"))
                continue
            if p.is_file() and hmac.compare_digest(sha256(p), str(f.get("sha256") or "")):
                p.unlink()
                done.append(f["path"])
            else:
                kept.append(f.get("path"))
        for d in sorted((x for x in self.outbox.rglob("*") if x.is_dir()), key=lambda x: -len(x.parts)):
            try:
                d.rmdir()                                  # empty session folders
            except OSError:
                pass
        return {"deleted": done, "kept": kept}


def sha256(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make_handler(node: Node) -> type[http.server.BaseHTTPRequestHandler]:
    class H(http.server.BaseHTTPRequestHandler):
        server_version = "starlab-node/" + VERSION

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write("%s %s\n" % (self.client_address[0], fmt % args))

        def _ok(self) -> bool:
            try:
                if ipaddress.ip_address(self.client_address[0]) not in TAILNET:
                    self._json({"error": "tailnet only"}, 403)
                    return False
            except ValueError:
                self._json({"error": "tailnet only"}, 403)
                return False
            got = self.headers.get("Authorization", "")
            if not (got.startswith("Bearer ") and hmac.compare_digest(got[7:].encode(), node.token.encode())):
                self._json({"error": "unauthorized"}, 401)
                return False
            return True

        def _json(self, body: Any, code: int = 200) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1 << 20:
                raise ValueError("body too large")
            v = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(v, dict):
                raise ValueError("expected a JSON object")
            return v

        def do_GET(self) -> None:  # noqa: N802
            if not self._ok():
                return
            u = urllib.parse.urlparse(self.path)
            if u.path == "/v1/health":
                return self._json(node.health())
            if u.path == "/v1/sdrs":
                return self._json({"sdrs": sdrs()})
            if u.path == "/v1/products":
                return self._json({"products": node.products()})
            if u.path == "/v1/products/file":
                try:
                    p = node._path((urllib.parse.parse_qs(u.query).get("path") or [""])[0])
                except ValueError:
                    return self._json({"error": "bad path"}, 400)
                if not p.is_file():
                    return self._json({"error": "no such file"}, 404)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(p.stat().st_size))
                self.end_headers()
                with open(p, "rb") as f:
                    shutil.copyfileobj(f, self.wfile, 1 << 20)
                return None
            return self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:  # noqa: N802
            if not self._ok():
                return
            try:
                b = self._body()
                if self.path == "/v1/hold":
                    return self._json(node.hold(float(b.get("seconds") or 3600), str(b.get("reason") or "")))
                if self.path == "/v1/products/confirm":
                    return self._json(node.confirm(list(b.get("files") or [])))
            except (ValueError, TypeError) as exc:
                return self._json({"error": str(exc)}, 400)
            return self._json({"error": "not found"}, 404)

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._ok():
                return
            if self.path == "/v1/hold":
                return self._json(node.end_hold())
            return self._json({"error": "not found"}, 404)
    return H


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def run(cfg_path: str) -> None:
    cfg = json.loads(pathlib.Path(cfg_path).read_text())
    node = Node(cfg)
    while True:                       # never 0.0.0.0: wait for the Tailscale address
        ip = cfg.get("listen_ip") or tailscale_ip()
        if ip:
            break
        sys.stderr.write("no Tailscale address yet; waiting\n")
        time.sleep(10)
    srv = Server((ip, int(cfg.get("port") or PORT)), make_handler(node))
    sys.stderr.write(f"starlab-node {VERSION} for station {cfg['station_id']} on {ip}:{srv.server_address[1]}\n")
    srv.serve_forever()


# ---------------------------------------------------------------------------------------------------- install
def _get_json(url: str) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read())


def _post_json(url: str, body: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def _write(path: pathlib.Path, text: str, mode: int, owner: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(str(tmp), mode)
    if owner:
        shutil.chown(str(tmp), owner, owner)
    os.replace(str(tmp), str(path))


def key_line(key: str, from_ip: str) -> str:
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]{60,80}( [\w@.>-]{0,80})?", key.strip()):
        raise SystemExit("the brain's key from Starlab doesn't look like an ed25519 public key")
    ipaddress.ip_address(from_ip)
    return (f'from="{from_ip}",no-agent-forwarding,no-port-forwarding,no-X11-forwarding,no-user-rc '
            f"{key.strip()}\n")


def add_authorized_key(path: pathlib.Path, line: str, owner: str | None) -> None:
    key = line.split()[-2] if len(line.split()) >= 3 else line
    old = path.read_text() if path.exists() else ""
    keep = [ln for ln in old.splitlines() if key not in ln]
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if owner:
        shutil.chown(str(path.parent), owner, owner)
    _write(path, "\n".join(keep + [line.rstrip("\n")]) + "\n", 0o600, owner)


def host_keys() -> list[str]:
    out = []
    for p in sorted(pathlib.Path("/etc/ssh").glob("ssh_host_*_key.pub")):
        try:
            t, k = p.read_text().split()[:2]
            out.append(f"{t} {k}")
        except (OSError, ValueError):
            continue
    return out


def audit_rule(uid: int, notes: list[str], rules_dir: str = "/etc/audit/rules.d") -> bool:
    """An auditd rule for the brain's account, only where auditd is installed. Enrollment never installs packages
    (a session may be recording), so without auditd this writes and runs nothing and leaves a note."""
    if not (shutil.which("auditctl") and shutil.which("augenrules") and os.path.isdir(rules_dir)):
        notes.append("auditd isn't installed, so the brain's commands aren't audited yet (sudo keeps I/O logs). When "
                     "no session is running: sudo apt install auditd, then run this install command again.")
        return False
    arch = "b64" if platform.machine() in ("aarch64", "arm64", "x86_64") else "b32"
    _write(pathlib.Path(rules_dir) / "starlab-agent.rules",
           f"-a always,exit -F arch={arch} -S execve -F auid={uid} -k starlab-agent\n", 0o640)
    try:
        r = subprocess.run(["augenrules", "--load"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        notes.append(f"the audit rule is written but couldn't be loaded ({exc}); it loads at the next boot")
        return False
    if r.returncode != 0:
        notes.append(f"the audit rule is written but augenrules said: {(r.stderr or r.stdout).strip()[:200]}")
    return r.returncode == 0


def install(starlab: str, code: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", code):
        raise SystemExit("that enrollment code doesn't look right; copy the whole command from Starlab again")
    starlab = starlab.rstrip("/")
    me = pwd.getpwuid(os.getuid()).pw_name
    if not IS_MAC and os.geteuid() != 0:
        raise SystemExit("run it with sudo on a Linux station")
    if IS_MAC and os.geteuid() == 0:
        raise SystemExit("on a Mac, run it as yourself, without sudo")
    enr = _get_json(f"{starlab}/node/enroll?code={urllib.parse.quote(code)}")
    sid, token, brain_key, brain_from = enr["station_id"], enr["token"], enr["brain_key"], enr["brain_from"]
    agent_src = urllib.request.urlopen(f"{starlab}/node/agent.py", timeout=30).read().decode()
    notes: list[str] = []
    if IS_MAC:
        home = pathlib.Path.home()
        base = home / "Library" / "Application Support" / "starlab-node"
        _write(base / "starlab_node.py", agent_src, 0o755)
        _write(base / "token", token + "\n", 0o600)
        cfg = {"station_id": sid, "token_file": str(base / "token"), "outbox": str(base / "outbox"), "port": PORT}
        _write(base / "node.json", json.dumps(cfg, indent=2), 0o644)
        plist = home / "Library" / "LaunchAgents" / "net.starlab.node.plist"
        _write(plist, f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>net.starlab.node</string>
  <key>ProgramArguments</key><array><string>{sys.executable}</string><string>{base / 'starlab_node.py'}</string>
    <string>run</string><string>--config</string><string>{base / 'node.json'}</string></array>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>{base / 'node.log'}</string>
</dict></plist>
""", 0o644)
        uid = os.getuid()
        subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist)], capture_output=True)
        subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)], check=True)
        add_authorized_key(home / ".ssh" / "authorized_keys", key_line(brain_key, brain_from), None)
        user, sudo = me, False
        try:
            with socket.create_connection(("127.0.0.1", 22), timeout=1):
                pass
        except OSError:
            notes.append("Remote Login is off, so the brain can't open a shell here. To allow it: System Settings > "
                         "General > Sharing > Remote Login, for your user only (an admin step only you can do).")
        notes.append("The brain has no sudo on this Mac. Anything that needs admin rights will be shown to you "
                     "as a command to run yourself.")
    else:
        if subprocess.run(["id", "starlab-node"], capture_output=True).returncode != 0:
            subprocess.run(["useradd", "--system", "--home-dir", "/var/lib/starlab-node", "--create-home",
                            "--shell", "/usr/sbin/nologin", "starlab-node"], check=True)
        for g in ("plugdev", "dialout"):
            if subprocess.run(["getent", "group", g], capture_output=True).returncode == 0:
                subprocess.run(["usermod", "-aG", g, "starlab-node"], check=True)
        _write(pathlib.Path("/opt/starlab-node/starlab_node.py"), agent_src, 0o755)
        _write(pathlib.Path("/etc/starlab-node/token"), token + "\n", 0o600, "starlab-node")
        cfg = {"station_id": sid, "token_file": "/etc/starlab-node/token", "outbox": "/var/lib/starlab-node/outbox",
               "port": PORT}
        _write(pathlib.Path("/etc/starlab-node/node.json"), json.dumps(cfg, indent=2), 0o644)
        pathlib.Path("/var/lib/starlab-node/outbox").mkdir(parents=True, exist_ok=True)
        shutil.chown("/var/lib/starlab-node/outbox", "starlab-node", "starlab-node")
        _write(pathlib.Path("/etc/systemd/system/starlab-node.service"), f"""[Unit]
Description=Starlab field station node agent
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
User=starlab-node
ExecStart={sys.executable} /opt/starlab-node/starlab_node.py run --config /etc/starlab-node/node.json
Restart=always
RestartSec=10
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/var/lib/starlab-node
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
""", 0o644)
        # the brain's account: sudo, every command logged (sudo I/O logs) and audited (auditd), key from monkeybrain only
        if subprocess.run(["id", "starlab-agent"], capture_output=True).returncode != 0:
            subprocess.run(["useradd", "--system", "--home-dir", "/var/lib/starlab-agent", "--create-home",
                            "--shell", "/bin/bash", "starlab-agent"], check=True)
        sudoers = ("starlab-agent ALL=(ALL) NOPASSWD: ALL\n"
                   "Defaults:starlab-agent log_output, log_input, iolog_dir=/var/log/sudo-io/%{user}\n")
        tmp = pathlib.Path("/etc/sudoers.d/.50-starlab-agent.new")
        _write(tmp, sudoers, 0o440)
        if not shutil.which("visudo"):
            tmp.unlink()
            raise SystemExit("this machine has no sudo (visudo not found): sudo apt install sudo, then run it again")
        if subprocess.run(["visudo", "-cf", str(tmp)], capture_output=True).returncode != 0:
            tmp.unlink()
            raise SystemExit("visudo rejected the sudoers rule; nothing was changed in sudoers")
        os.replace(str(tmp), "/etc/sudoers.d/50-starlab-agent")
        if "sudo-rs" in _run(["sudo", "-V"]):
            notes.append("This machine uses sudo-rs, which can't keep I/O logs; only auditd (if installed) records "
                         "the brain's commands.")
        audit_rule(pwd.getpwnam("starlab-agent").pw_uid, notes)
        add_authorized_key(pathlib.Path("/var/lib/starlab-agent/.ssh/authorized_keys"),
                           key_line(brain_key, brain_from), "starlab-agent")
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "enable", "--now", "starlab-node.service"], check=True)
        subprocess.run(["systemctl", "restart", "starlab-node.service"], check=True)
        user, sudo = "starlab-agent", True
    done = _post_json(f"{starlab}/node/enrolled", {
        "code": code, "user": user, "sudo": sudo, "os": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(), "python": platform.python_version(), "host_keys": host_keys(),
        "tailscale_ip": tailscale_ip(), "version": VERSION, "notes": notes})
    print(f"Station {sid} installed. Starlab says: {done.get('message', 'ok')}")
    for n in notes:
        print("  - " + n)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="starlab-node")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--config", required=True)
    i = sub.add_parser("install")
    i.add_argument("--starlab", required=True)
    i.add_argument("--code", required=True)
    sub.add_parser("version")
    a = p.parse_args(argv)
    if a.cmd == "run":
        run(a.config)
    elif a.cmd == "install":
        try:
            install(a.starlab, a.code)
        except (OSError, subprocess.CalledProcessError, KeyError, ValueError) as exc:
            raise SystemExit(f"The install stopped: {exc}\nNothing on this machine's SDRs or other services was touched. "
                             "Fix that, then make a new install command in Starlab and run it again; it picks up "
                             "where it left off.") from None
    else:
        print(VERSION)


if __name__ == "__main__":
    main()
