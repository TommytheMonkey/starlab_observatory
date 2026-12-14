"""View-only login gate in front of World Watch's map (ShadowBroker's frontend), spec S2.

ShadowBroker has no accounts and its UI can't run under a sub-path or in an iframe, so it gets its own https port
like BlueWatch: Tailscale Serve publishes this gate's Unix socket (/run/starlab-world-gate/gate.sock, 0600, user
starlab) as https:8446, and the gate forwards to the frontend on 127.0.0.1:8758 only when both hold:

- **Tailnet identity:** Serve's Tailscale-User-Login is one of allowed_logins (/etc/starlab/world-gate.toml). Same
  rule and reason as the BlueWatch gate: only Serve can open the socket, so main() refuses TCP.
- **Sign-in:** Starlab's session cookie (aobs_rf), checked with Starlab's signing key.

And it is **view-only**:

- Only GET and HEAD are forwarded. Every other method is refused (405) here, so no layer change (POST /api/layers),
  no admin sign-in (POST /api/admin/session), no settings, keys, mesh, agent or transmit call can get through, even
  for a signed-in login. The frontend container has no ADMIN_KEY either (S1), so it couldn't make a session admin.
- Some GETs are refused too (BLOCKED_PREFIXES): the admin, settings, mesh/InfoNet/Wormhole, AI-agent, voice,
  recon/OSINT and tools groups, and the lookups that send what you click on (coordinates, routes) to third parties.
- WebSockets aren't proxied at all: the map needs none (its only one is upstream's "Open Shell" terminal, a PTY in
  the backend, which the derived image removes too). An upgrade request is refused with 403 before the sign-in check,
  signed in or not; a WebSocket handshake that uvicorn turns into a websocket scope finds no route and is closed (403).
- Stripped before the frontend sees a request: Starlab's cookie, Authorization, X-Admin-Key, X-SB-* (agent HMAC),
  X-Forwarded-* and the Tailscale identity headers. Set-Cookie from the frontend never reaches the browser.

    python -m aobs.worldwatch.gate [--listen unix:/run/starlab-world-gate/gate.sock]
        [--logins /etc/starlab/world-gate.toml] [--upstream http://127.0.0.1:8758] [--config /etc/starlab/starlab.toml]
"""

from __future__ import annotations

import argparse
import http.client
import logging
import urllib.parse
from typing import Any, Callable, Iterator

from starlette.applications import Starlette
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from ..bluetoothwatch.gate import LOGIN_HEADER, config_signer, load_logins, session_ok, strip_cookie
from ..web.access import bind_private

LOG = logging.getLogger("aobs.worldwatch.gate")
COOKIE = "aobs_rf"
DEFAULT_LISTEN = "unix:/run/starlab-world-gate/gate.sock"
DEFAULT_LOGINS = "/etc/starlab/world-gate.toml"
DEFAULT_UPSTREAM = "http://127.0.0.1:8758"
SAFE_METHODS = ("GET", "HEAD")
# Refused even for GET. Prefix matches on the path ("/api/mesh" covers "/api/mesh/..." and "/api/mesh").
BLOCKED_PREFIXES = (
    "/api/admin", "/api/settings", "/api/debug", "/api/refresh", "/api/privacy",        # operator / admin
    "/api/mesh", "/api/wormhole", "/api/infonet", "/api/oracle",                        # InfoNet, mesh, Wormhole
    "/api/ai", "/api/agent-shell", "/api/voice", "/api/analytics",                      # agents, LLM, risk analytics
    "/api/osint", "/api/tools", "/api/sigint", "/api/radio", "/api/ais",                # recon, scanners, transmit, feeds
    "/api/region-dossier", "/api/geocode", "/api/wikipedia", "/api/route",              # send what you click on
    "/api/sentinel2", "/api/sar", "/api/thermal", "/api/road-corridors",                # imagery lookups by location
    "/api/cctv", "/api/telegram", "/api/liveuamap", "/api/prediction-markets",          # feeds World Watch keeps off
)
DROP_REQUEST = {"cookie", "authorization", "x-admin-key", "host", "content-length", "connection", "keep-alive",
                "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade", "forwarded"}
DROP_REQUEST_PREFIXES = ("x-sb-", "x-forwarded-", "tailscale-", "x-real-ip")
DROP_RESPONSE = {"connection", "keep-alive", "proxy-authenticate", "te", "trailer", "transfer-encoding", "upgrade",
                 "content-length", "set-cookie"}
EXTRA_HEADERS = {"X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'",
                 "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
SIGN_IN_PAGE = """<!doctype html><meta charset=utf-8><title>World Watch: sign in</title>
<body style="font:16px system-ui;max-width:36em;margin:4em auto;padding:0 1em">
<h1>Sign in to Starlab first</h1>
<p>World Watch uses Starlab's sign-in. Open Starlab on this computer's address (without :8446) and sign in with a
link from <code>starlab web-link</code>, then reload this page.</p>"""
DOWN = "World Watch's map is not answering at {url} (systemctl status starlab-shadowbroker)."


def unclear(raw_path: str) -> bool:
    """An /api path the blocklist might not read the way the frontend's router does: refused outright."""
    r = raw_path.lower()
    return r.startswith("/api") and (any(x in r for x in ("//", "/./", "/../", "\\", "%", ";")) or r.endswith(("/.", "/..")))


def blocked(path: str) -> bool:
    p = path.lower().rstrip("/") or "/"
    return any(p == b or p.startswith(b + "/") or p.startswith(b + "-") for b in BLOCKED_PREFIXES)


def forward_headers(raw: list[tuple[str, str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in raw:
        lk = k.lower()
        if lk in DROP_REQUEST or lk.startswith(DROP_REQUEST_PREFIXES):
            continue
        out[k] = v
    return out


def build_app(signer: Callable[[str, int], str], allowed_logins: tuple[str, ...] | list[str],
              upstream: str = DEFAULT_UPSTREAM, connect: Callable[..., Any] | None = None) -> Starlette:
    allowed = frozenset(x.strip() for x in allowed_logins if x.strip())
    if not allowed:
        raise ValueError("allowed_logins is empty")
    up = urllib.parse.urlsplit(upstream)
    if up.scheme != "http" or up.hostname not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError("the upstream must be World Watch's frontend on this computer over http (127.0.0.1)")
    host_header = f"{up.hostname}:{up.port or 80}"
    connect = connect or (lambda: http.client.HTTPConnection(up.hostname, up.port or 80, timeout=60))

    async def gate(request: Request) -> Response:
        path = request.url.path
        login = request.headers.get(LOGIN_HEADER, "").strip()
        if login not in allowed:
            LOG.warning("refused %s %s: tailnet login %r is not allowed", request.method, path, login or None)
            return JSONResponse({"error": "this tailnet login may not use World Watch"}, status_code=403,
                                headers=EXTRA_HEADERS)
        if request.headers.get("upgrade") or "upgrade" in request.headers.get("connection", "").lower():
            LOG.warning("refused an upgrade (%s) to %s", request.headers.get("upgrade") or "?", path)
            return JSONResponse({"error": "WebSockets are not available through Starlab (no shell, terminal or voice)",
                                 "view_only": True}, status_code=403, headers=EXTRA_HEADERS)
        if not session_ok(request.cookies.get(COOKIE), signer):
            if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
                return HTMLResponse(SIGN_IN_PAGE, status_code=401, headers=EXTRA_HEADERS)
            return JSONResponse({"error": "not signed in to Starlab"}, status_code=401, headers=EXTRA_HEADERS)
        if request.method not in SAFE_METHODS:
            return JSONResponse({"error": "World Watch is view-only through Starlab: only GET is allowed",
                                 "view_only": True}, status_code=405, headers={**EXTRA_HEADERS, "Allow": "GET, HEAD"})
        raw = request.scope.get("raw_path", path.encode()).decode("latin-1").split("?", 1)[0]
        if unclear(raw) or unclear(path) or blocked(path):
            return JSONResponse({"error": "not available through Starlab (World Watch is view-only)"}, status_code=404,
                                headers=EXTRA_HEADERS)
        headers = forward_headers(request.headers.items())
        if "cookie" in request.headers:
            rest = strip_cookie(request.headers["cookie"])
            if rest:
                headers["Cookie"] = rest
        headers["Host"] = host_header
        target = path + (f"?{request.url.query}" if request.url.query else "")

        def send() -> http.client.HTTPResponse:
            conn = connect()
            conn.request(request.method, target, headers=headers)
            return conn.getresponse()

        try:
            resp = await run_in_threadpool(send)
        except OSError as exc:
            LOG.info("World Watch frontend unreachable at %s: %s", upstream, exc)
            return JSONResponse({"error": DOWN.format(url=upstream), "watch_down": True}, status_code=503,
                                headers=EXTRA_HEADERS)
        out = [(k, v) for k, v in resp.getheaders() if k.lower() not in DROP_RESPONSE]
        have = {k.lower() for k, _ in out}
        out += [(k, v) for k, v in EXTRA_HEADERS.items() if k.lower() not in have]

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


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m aobs.worldwatch.gate", description=__doc__.split("\n\n")[0])
    ap.add_argument("--listen", default=DEFAULT_LISTEN, help="unix:/path only")
    ap.add_argument("--logins", default=DEFAULT_LOGINS, help="TOML file with allowed_logins = [...]")
    ap.add_argument("--upstream", default=DEFAULT_UPSTREAM)
    ap.add_argument("--config")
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
    app = build_app(config_signer(load_config(args.config)), logins, args.upstream)
    LOG.info("World Watch gate (view-only); allowed tailnet logins: %s", ", ".join(logins))
    sock = bind_private(args.listen[len("unix:"):])
    uvicorn.run(app, fd=sock.fileno(), log_level="warning", proxy_headers=False, server_header=False)


if __name__ == "__main__":
    main()
