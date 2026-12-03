"""Login gate in front of BlueWatch's own web UI (spec B2).

BlueWatch's UI doesn't work under a sub-path, and its own login is off, so it is never exposed directly. This gate
listens on a Unix socket (/run/starlab-bluewatch-gate/gate.sock, 0600, user starlab), Tailscale Serve publishes it as
https:8445, and it forwards to BlueWatch on 127.0.0.1:8755 only when both hold:

- **Tailnet identity** (the brain chat's rule): Serve's Tailscale-User-Login header is one of allowed_logins
  (/etc/starlab/bluewatch-gate.toml). Serve sets that header from the tailnet identity and drops any copy the client
  sent; tagged devices get none. It can be trusted only because nothing but Serve (tailscaled, root) can open the
  socket: on a TCP port any local process could forge it, so main() refuses to listen on TCP.
- **Sign-in:** Starlab's session cookie `aobs_rf` ("<until>.<sig>", sig = web.auth.sign(config, "session", until)).
  The cookie is host-only and cookies ignore the port, so the session from https://<host>/ also reaches :8445.
  Without it: 401 and a page that says how to sign in. The gate runs as the broker's user, which owns the key.
- **Writes** (anything but GET/HEAD/OPTIONS) also need Sec-Fetch-Site: same-origin, or an Origin equal to Host or
  Serve's X-Forwarded-Host (behind Serve's unix: proxy Host isn't the public name), or --origin. BlueWatch's page
  can't send Starlab's X-AOBS-RF header, so this is the cross-site guard here, next to the SameSite=Strict cookie.
- **Never forwarded:** /api/site/v1/ and /api/ears/v1/ (BlueWatch's machine-to-machine APIs) and /api/auth/
  (BlueWatch's own login; off, and its setup endpoint would let anyone set a password).
- **Stripped before BlueWatch sees the request:** Starlab's session cookie and any Authorization header.

    python -m aobs.bluetoothwatch.gate [--listen unix:/run/starlab-bluewatch-gate/gate.sock]
        [--logins /etc/starlab/bluewatch-gate.toml] [--upstream http://127.0.0.1:8755]
        [--config /etc/starlab/starlab.toml] [--origin https://host:8445]
"""

from __future__ import annotations

import argparse
import hmac
import http.client
import logging
import time
import urllib.parse
from typing import Any, Callable, Iterator

from starlette.applications import Starlette
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

LOG = logging.getLogger("aobs.bluetoothwatch.gate")
COOKIE = "aobs_rf"
DEFAULT_LISTEN = "unix:/run/starlab-bluewatch-gate/gate.sock"
DEFAULT_LOGINS = "/etc/starlab/bluewatch-gate.toml"
LOGIN_HEADER = "tailscale-user-login"
DEFAULT_UPSTREAM = "http://127.0.0.1:8755"
BLOCKED_PREFIXES = ("/api/site/v1/", "/api/ears/v1/", "/api/auth/")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
       "transfer-encoding", "upgrade", "host", "content-length"}
EXTRA_HEADERS = {"Content-Security-Policy": "frame-ancestors 'none'", "X-Content-Type-Options": "nosniff",
                 "Referrer-Policy": "no-referrer"}
SIGN_IN_PAGE = """<!doctype html><meta charset=utf-8><title>Bluetooth watch: sign in</title>
<body style="font:16px system-ui;max-width:36em;margin:4em auto;padding:0 1em">
<h1>Sign in to Starlab first</h1>
<p>The Bluetooth watch uses Starlab's sign-in. Open Starlab on this computer's address (without :8445) and sign in
with a link from <code>starlab web-link</code>, then reload this page.</p>"""
DOWN = "BlueWatch is not answering at {url} (systemctl status bluewatch)."


def session_ok(cookie: str | None, signer: Callable[[str, int], str], now: float | None = None) -> bool:
    exp_s, _, sig = (cookie or "").partition(".")
    if not exp_s.isdigit() or int(exp_s) <= (time.time() if now is None else now):
        return False
    return hmac.compare_digest(sig, signer("session", int(exp_s)))


def origin_ok(request: Request, pinned: str | None) -> bool:
    origin = request.headers.get("origin")
    site = request.headers.get("sec-fetch-site")
    if site and site != "same-origin":
        return False
    if pinned:
        return bool(origin) and origin.rstrip("/") == pinned.rstrip("/")
    if site == "same-origin":           # set by the browser itself; a page can't fake it
        return True
    if not origin or origin == "null":
        return False
    seen = urllib.parse.urlsplit(origin).netloc.lower()
    hosts = {h.strip().lower() for h in [request.headers.get("host", ""),
                                          *request.headers.get("x-forwarded-host", "").split(",")] if h.strip()}
    return seen in hosts


def load_logins(path: str) -> tuple[str, ...]:
    import tomllib
    with open(path, "rb") as f:
        raw = tomllib.load(f).get("allowed_logins", [])
    logins = tuple(str(x).strip() for x in raw if str(x).strip())
    if not logins:
        raise ValueError(f"{path}: allowed_logins is empty; nobody could use the Bluetooth watch UI")
    return logins


def strip_cookie(header: str) -> str:
    parts = [p.strip() for p in header.split(";") if p.strip()]
    return "; ".join(p for p in parts if p.split("=", 1)[0].strip() != COOKIE)


def build_app(signer: Callable[[str, int], str], allowed_logins: tuple[str, ...] | list[str],
              upstream: str = DEFAULT_UPSTREAM, origin: str | None = None,
              connect: Callable[..., Any] | None = None) -> Starlette:
    allowed = frozenset(x.strip() for x in allowed_logins if x.strip())
    if not allowed:
        raise ValueError("allowed_logins is empty")
    up = urllib.parse.urlsplit(upstream)
    if up.scheme != "http" or up.hostname not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError("the upstream must be BlueWatch on this computer over http (127.0.0.1)")
    connect = connect or (lambda: http.client.HTTPConnection(up.hostname, up.port or 80, timeout=30))

    async def gate(request: Request) -> Response:
        path = request.url.path
        login = request.headers.get(LOGIN_HEADER, "").strip()
        if login not in allowed:
            LOG.warning("refused %s %s: tailnet login %r is not allowed", request.method, path, login or None)
            return JSONResponse({"error": "this tailnet login may not use the Bluetooth watch"}, status_code=403,
                                headers=EXTRA_HEADERS)
        if not session_ok(request.cookies.get(COOKIE), signer):
            if "text/html" in request.headers.get("accept", ""):
                return HTMLResponse(SIGN_IN_PAGE, status_code=401, headers=EXTRA_HEADERS)
            return JSONResponse({"error": "not signed in to Starlab"}, status_code=401, headers=EXTRA_HEADERS)
        if any(path.startswith(p) or path == p.rstrip("/") for p in BLOCKED_PREFIXES):
            return JSONResponse({"error": "not available through Starlab"}, status_code=404, headers=EXTRA_HEADERS)
        if request.method not in SAFE_METHODS and not origin_ok(request, origin):
            return JSONResponse({"error": "cross-origin write refused"}, status_code=403, headers=EXTRA_HEADERS)

        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in HOP and k.lower() != "authorization" and not k.lower().startswith("tailscale-")}
        if "cookie" in headers:
            headers["cookie"] = strip_cookie(headers["cookie"])
            if not headers["cookie"]:
                del headers["cookie"]
        headers["X-Forwarded-For"] = request.client.host if request.client else ""
        body = await request.body()
        target = path + (f"?{request.url.query}" if request.url.query else "")

        def send() -> http.client.HTTPResponse:
            conn = connect()
            conn.request(request.method, target, body=body or None, headers=headers)
            return conn.getresponse()

        try:
            resp = await run_in_threadpool(send)
        except OSError as exc:
            LOG.info("BlueWatch unreachable at %s: %s", upstream, exc)
            return JSONResponse({"error": DOWN.format(url=upstream), "watch_down": True}, status_code=503,
                                headers=EXTRA_HEADERS)
        out = [(k, v) for k, v in resp.getheaders() if k.lower() not in HOP]
        out += [(k, v) for k, v in EXTRA_HEADERS.items() if k.lower() not in {h.lower() for h, _ in out}]

        def chunks() -> Iterator[bytes]:
            try:
                while True:
                    data = resp.read1(65536)
                    if not data:
                        return
                    yield data
            finally:
                resp.close()

        response = StreamingResponse(iterate_in_threadpool(chunks()), status_code=resp.status)
        response.raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in out]
        return response

    methods = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    return Starlette(routes=[Route("/{path:path}", gate, methods=methods)])


def config_signer(config: Any) -> Callable[[str, int], str]:
    from ..web.auth import sign
    return lambda purpose, exp: sign(config, purpose, exp)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m aobs.bluetoothwatch.gate", description=__doc__.split("\n\n")[0])
    ap.add_argument("--listen", default=DEFAULT_LISTEN, help="unix:/path only (see above)")
    ap.add_argument("--logins", default=DEFAULT_LOGINS, help="TOML file with allowed_logins = [...]")
    ap.add_argument("--upstream", default=DEFAULT_UPSTREAM)
    ap.add_argument("--config")
    ap.add_argument("--origin", help="the only Origin accepted for writes (default: the address the browser used)")
    args = ap.parse_args(argv)
    if not args.listen.startswith("unix:/"):
        ap.error("the gate listens on a Unix socket only (unix:/path): on a TCP port any local process could forge "
                 "Tailscale-User-Login")
    try:
        logins = load_logins(args.logins)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    import uvicorn
    from ..config import load_config
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app = build_app(config_signer(load_config(args.config)), logins, args.upstream, args.origin)
    LOG.info("allowed tailnet logins: %s", ", ".join(logins))
    sock = bind_private(args.listen[len("unix:"):])
    uvicorn.run(app, fd=sock.fileno(), log_level="warning", proxy_headers=False, server_header=False)


def bind_private(path: str) -> "socket.socket":
    """A listening Unix socket only this account (and root: tailscaled) can open. uvicorn's own uds= makes it 0666."""
    import os
    import socket
    if os.path.exists(path):
        os.unlink(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        sock.bind(path)
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    sock.listen(64)
    return sock


if __name__ == "__main__":
    main()
