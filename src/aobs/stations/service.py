"""Field stations (Field Stations F1): enrollment, talking to each station's starlab-node, health every 30 s and
pulling products into <data_root>/sessions/<session-id>/.

Enrollment
- Tommy types a Tailscale hostname. Starlab finds it in `tailscale status` (so it must be on the tailnet) and shows
  its OS. Linux machines are dedicated radio machines (the brain gets sudo there); macOS machines are personal (no
  sudo for the brain). Anything else is refused.
- Starlab makes a single-use enrollment code (30 min; only its hash is stored) and shows one command. On the
  station, the installer trades the code for the node token and the brain's key (GET /node/enroll), installs
  starlab-node and reports back (POST /node/enrolled: its user, OS, SSH host keys). No password is ever asked for or
  stored. The token is kept at mode 600 on both sides (secrets/stations/<id>.token here).

Health and products
- Every 30 s Starlab asks each enrolled station for /v1/health. A station that doesn't answer is just offline (field
  machines are off a lot, like unplugged receivers): no alert, unless it was holding a session open, when one
  `station` feed row says it went quiet and one more says it's back. The brain forwards those to ntfy.
- Products (sessions/<session-id>/...) are pulled, checked by size and sha256, and confirmed; the node deletes them
  only after the confirmation, so nothing is lost if a transfer breaks.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import pathlib
import re
import secrets
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from sqlalchemy import Engine, delete, insert, select, update

from ..db.schema import stations
from ..inventory.hosts import HOSTNAME_RE

LOG = logging.getLogger(__name__)
NODE_PORT = 8765
CODE_TTL = dt.timedelta(minutes=30)
QUIET_AFTER = dt.timedelta(seconds=90)
SYNC_BYTES_PER_ROUND = 2 * 1024**3
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
KEY_RE = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/=]{60,80}( [\w@.>-]{0,80})?$")


class StationError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def _h(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def tailnet_peers(run: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
    r = run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=15)
    try:
        st = json.loads(r.stdout or "{}")
    except ValueError:
        st = {}
    peers = list((st.get("Peer") or {}).values())
    if st.get("Self"):
        peers.append(st["Self"])
    return [{"hostname": p.get("HostName") or "", "dns": (p.get("DNSName") or "").rstrip("."), "os": p.get("OS") or "",
             "ips": p.get("TailscaleIPs") or [], "online": bool(p.get("Online"))} for p in peers]


class NodeClient:
    def __init__(self, ip: str, token: str, port: int = NODE_PORT, timeout: float = 8):
        self.base, self.token, self.timeout = f"http://{ip}:{port}", token, timeout

    def _req(self, method: str, path: str, body: dict[str, Any] | None = None) -> urllib.request.Request:
        return urllib.request.Request(self.base + path, method=method,
                                      data=None if body is None else json.dumps(body).encode(),
                                      headers={"Authorization": f"Bearer {self.token}",
                                               "Content-Type": "application/json"})

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        with urllib.request.urlopen(self._req(method, path, body), timeout=self.timeout) as r:
            return json.loads(r.read())

    def download(self, rel: str, dest: pathlib.Path) -> None:
        q = urllib.parse.urlencode({"path": rel})
        with urllib.request.urlopen(self._req("GET", f"/v1/products/file?{q}"), timeout=120) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)


class Stations:
    def __init__(self, engine: Engine, secrets_dir: pathlib.Path, data_root: pathlib.Path,
                 config: Callable[[], dict[str, Any]], notify: Callable[[str, str, dict[str, Any]], None],
                 clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc),
                 peers: Callable[[], list[dict[str, Any]]] | None = None,
                 client: Callable[[str, str], NodeClient] = NodeClient):
        self.engine, self.secrets, self.data_root = engine, secrets_dir / "stations", data_root
        self.config, self.notify, self.clock, self.peers, self.client = config, notify, clock, peers, client
        self._lock = threading.Lock()

    # ---- records
    def _rows(self) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(select(stations).order_by(stations.c.name)).mappings()]

    def get(self, sid: str) -> dict[str, Any]:
        with self.engine.connect() as conn:
            r = conn.execute(select(stations).where(stations.c.id == sid)).mappings().first()
        if r is None:
            raise StationError(f"no station {sid}", 404)
        return dict(r)

    def public(self, r: dict[str, Any]) -> dict[str, Any]:
        node = r.get("node") or {}
        h = r.get("last_health") or {}
        seen = r.get("last_seen")
        online = bool(seen and self.clock() - seen < QUIET_AFTER)
        return {"id": r["id"], "name": r["name"], "hostname": r["hostname"], "tailscale_ip": r["tailscale_ip"],
                "os": r["os"], "kind": r["kind"], "state": r["state"], "online": online,
                "last_seen": seen.isoformat() if seen else None, "user": node.get("user"), "sudo": node.get("sudo"),
                "notes": node.get("notes") or [], "host_keys": node.get("host_keys") or [],
                "health": h if online else ({"last": h} if h else None),
                "code_expires": r["enroll_expires"].isoformat() if r.get("enroll_expires") and r["state"] != "enrolled" else None}

    def listing(self) -> list[dict[str, Any]]:
        return [self.public(r) for r in self._rows()]

    def _token_file(self, sid: str) -> pathlib.Path:
        return self.secrets / f"{sid}.token"

    def _token(self, sid: str) -> str:
        return self._token_file(sid).read_text().strip()

    # ---- enrollment
    def _brain(self) -> tuple[str, str]:
        c = self.config()
        key, frm = str(c.get("brain_key") or "").strip(), str(c.get("brain_from") or "").strip()
        if not KEY_RE.match(key) or not frm:
            raise StationError("Starlab doesn't know the brain's station key yet: [stations] brain_key and "
                               "brain_from in starlab.toml (the brain's setup writes them)", 409)
        return key, frm

    def add(self, hostname: str, name: str, actor: str) -> dict[str, Any]:
        hostname = (hostname or "").strip().lower().rstrip(".")
        if not HOSTNAME_RE.match(hostname):
            raise StationError("type the machine's Tailscale name, like comet-1")
        self._brain()
        short = hostname.split(".")[0]
        peer = next((p for p in (self.peers or tailnet_peers)() if p["hostname"].lower() == short or p["dns"].lower().split(".")[0] == short
                     or p["dns"].lower() == hostname), None)
        if peer is None:
            raise StationError(f"{hostname} isn't on the tailnet (tailscale status doesn't list it)", 404)
        osname = peer["os"].lower()
        kind = "mac" if osname in ("macos", "darwin") else "linux" if osname == "linux" else None
        if kind is None:
            raise StationError(f"{hostname} runs {peer['os'] or 'an unknown OS'}; stations are Linux machines or Macs")
        ip = next((i for i in peer["ips"] if "." in i), None)
        sid = re.sub(r"[^a-z0-9-]", "-", short)[:32].strip("-")
        if not ID_RE.match(sid):
            raise StationError("can't make an ID from that name")
        now = self.clock()
        with self.engine.begin() as conn:
            if conn.execute(select(stations.c.id).where((stations.c.id == sid) | (stations.c.hostname == hostname))).first():
                raise StationError(f"{hostname} is already a station", 409)
            conn.execute(insert(stations).values(
                id=sid, name=(name or short)[:120], hostname=hostname, tailscale_ip=ip, os=peer["os"], kind=kind,
                state="pending", node={}, alerted_quiet=False, updated_by=actor, created_at=now, updated_at=now))
        return self.new_code(sid, actor, online=peer["online"])

    def new_code(self, sid: str, actor: str, online: bool | None = None) -> dict[str, Any]:
        r = self.get(sid)
        code = secrets.token_urlsafe(24)
        with self.engine.begin() as conn:
            conn.execute(update(stations).where(stations.c.id == sid).values(
                enroll_code_hash=_h(code), enroll_expires=self.clock() + CODE_TTL,
                state="pending" if r["state"] != "enrolled" else "enrolled", updated_by=actor, updated_at=self.clock()))
        return {"station": self.public(self.get(sid)), "code": code, "online": online}

    def _by_code(self, code: str, states: tuple[str, ...]) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", code or ""):
            raise StationError("bad enrollment code", 400)
        with self.engine.connect() as conn:
            r = conn.execute(select(stations).where(stations.c.enroll_code_hash == _h(code))).mappings().first()
        if r is None or r["state"] not in states:
            raise StationError("this enrollment code was already used or replaced; make a new one in Starlab", 410)
        if r["enroll_expires"] is None or self.clock() > r["enroll_expires"]:
            raise StationError("this enrollment code expired; make a new one in Starlab", 410)
        return dict(r)

    def enroll(self, code: str) -> dict[str, Any]:
        """The installer trades its code for the token and the brain's key (once)."""
        with self._lock:
            r = self._by_code(code, ("pending", "enrolled"))
            key, frm = self._brain()
            token = secrets.token_urlsafe(32)
            self.secrets.mkdir(parents=True, exist_ok=True)
            os.chmod(self.secrets, 0o700)
            f = self._token_file(r["id"])
            fd = os.open(str(f) + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(token + "\n")
            os.replace(str(f) + ".tmp", f)
            with self.engine.begin() as conn:
                conn.execute(update(stations).where(stations.c.id == r["id"]).values(
                    state="installing", updated_at=self.clock()))
        return {"station_id": r["id"], "token": token, "brain_key": key, "brain_from": frm}

    def enrolled(self, body: dict[str, Any]) -> dict[str, Any]:
        r = self._by_code(str(body.get("code") or ""), ("installing",))
        keys = [k for k in body.get("host_keys") or [] if re.fullmatch(r"ssh-[a-z0-9-]+ [A-Za-z0-9+/=]{40,800}|ecdsa-sha2-nistp\d+ [A-Za-z0-9+/=]{40,800}", str(k))]
        node = {"user": str(body.get("user") or "")[:32], "sudo": bool(body.get("sudo")) and r["kind"] == "linux",
                "os": str(body.get("os") or "")[:120], "machine": str(body.get("machine") or "")[:32],
                "python": str(body.get("python") or "")[:16], "version": str(body.get("version") or "")[:16],
                "host_keys": keys[:6], "notes": [str(n)[:400] for n in (body.get("notes") or [])[:6]]}
        ip = str(body.get("tailscale_ip") or "") or r["tailscale_ip"]
        with self.engine.begin() as conn:
            conn.execute(update(stations).where(stations.c.id == r["id"]).values(
                state="enrolled", node=node, os=node["os"] or r["os"], tailscale_ip=ip, enroll_code_hash=None,
                enroll_expires=None, updated_at=self.clock()))
        return {"message": f"{r['name']} is enrolled; it shows on Hardware > Stations within 30 s"}

    def remove(self, sid: str, actor: str) -> dict[str, Any]:
        r = self.get(sid)
        with self.engine.begin() as conn:
            conn.execute(delete(stations).where(stations.c.id == sid))
        self._token_file(sid).unlink(missing_ok=True)
        undo = ("sudo systemctl disable --now starlab-node; sudo rm -rf /opt/starlab-node /etc/starlab-node "
                "/etc/sudoers.d/50-starlab-agent /etc/audit/rules.d/starlab-agent.rules; sudo userdel -r starlab-agent"
                if r["kind"] == "linux" else
                "launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/net.starlab.node.plist; "
                "rm -rf ~/Library/LaunchAgents/net.starlab.node.plist ~/Library/Application\\ Support/starlab-node; "
                "and remove the brain@monkeybrain line from ~/.ssh/authorized_keys")
        return {"removed": sid, "on_the_station": undo}

    # ---- health and products
    def node(self, r: dict[str, Any]) -> NodeClient:
        return self.client(r["tailscale_ip"], self._token(r["id"]))

    def round(self) -> dict[str, Any]:
        """One pass over the enrolled stations: health, quiet/back during a session, products."""
        out: dict[str, Any] = {}
        for r in self._rows():
            if r["state"] not in ("enrolled", "installing") or not r["tailscale_ip"]:
                continue
            try:
                n = self.node(r)
                h = n.call("GET", "/v1/health")
            except (OSError, urllib.error.URLError, ValueError) as exc:
                out[r["id"]] = f"no answer ({exc.__class__.__name__})"
                self._quiet(r)
                continue
            now = self.clock()
            with self.engine.begin() as conn:
                conn.execute(update(stations).where(stations.c.id == r["id"]).values(
                    last_health=h, last_seen=now, alerted_quiet=False,
                    state="enrolled" if r["state"] == "installing" else r["state"]))
            if r["alerted_quiet"]:
                self.notify("station", f"Field station {r['name']} is answering again.",
                            {"station_id": r["id"], "quiet": False, "during_session": True})
            out[r["id"]] = "ok"
            if (h.get("outbox") or {}).get("files"):
                try:
                    out[r["id"]] = f"ok, {self.sync(r, n)} product(s) pulled"
                except (OSError, urllib.error.URLError, ValueError) as exc:
                    LOG.warning("station %s: product sync stopped: %s", r["id"], exc)
        return out

    def _quiet(self, r: dict[str, Any]) -> None:
        held = ((r.get("last_health") or {}).get("hold") or {}).get("active")
        seen = r.get("last_seen")
        if not held or r["alerted_quiet"] or seen is None or self.clock() - seen < QUIET_AFTER:
            return                         # offline outside a session is normal: field machines are off a lot
        with self.engine.begin() as conn:
            conn.execute(update(stations).where(stations.c.id == r["id"]).values(alerted_quiet=True))
        self.notify("station", f"Field station {r['name']} went quiet during a session (last heard "
                               f"{seen.astimezone().strftime('%-I:%M %p')}).",
                    {"station_id": r["id"], "quiet": True, "during_session": True})

    def sync(self, r: dict[str, Any], n: NodeClient) -> int:
        got, budget, confirm = 0, SYNC_BYTES_PER_ROUND, []
        root = (self.data_root / "sessions").resolve()
        for p in n.call("GET", "/v1/products").get("products") or []:
            rel = str(p.get("path") or "")
            if not re.fullmatch(r"sessions/[A-Za-z0-9_.-]{1,64}(/[A-Za-z0-9 _.+-]{1,128}){1,6}", rel) or ".." in rel.split("/"):
                continue
            size = int(p.get("bytes") or 0)
            if size > budget:
                break
            dest = (self.data_root / rel).resolve()
            if root not in dest.parents:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() and _sha(dest) == p.get("sha256"):
                confirm.append({"path": rel, "sha256": p["sha256"]})
                continue
            if dest.exists():                             # a different file with that name: keep both
                dest = dest.with_name(f"{dest.stem}.{r['id']}{dest.suffix}")
            part = dest.with_name(dest.name + ".part")
            n.download(rel, part)
            if part.stat().st_size != size or _sha(part) != p.get("sha256"):
                part.unlink(missing_ok=True)
                LOG.warning("station %s: %s arrived damaged; it stays on the station and is tried again", r["id"], rel)
                continue
            os.replace(part, dest)
            budget -= size
            got += 1
            confirm.append({"path": rel, "sha256": p["sha256"]})
        if confirm:
            n.call("POST", "/v1/products/confirm", {"files": confirm})
        return got

    def start(self, every_s: float = 30) -> threading.Thread:
        stop = threading.Event()

        def loop() -> None:
            while not stop.wait(every_s):
                try:
                    self.round()
                except Exception:  # noqa: BLE001 - the poller must survive anything one station does
                    LOG.exception("stations round failed")
        t = threading.Thread(target=loop, name="stations", daemon=True)
        t.stop = stop  # type: ignore[attr-defined]
        t.start()
        return t


def _sha(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
