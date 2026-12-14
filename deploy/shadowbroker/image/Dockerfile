# Starlab's World Watch backend: the pinned upstream image with Tor and the Wormhole child removed, the fetch defaults set to the World
# layer set (CCTV, Telegram, news and the rest off), trains gated, no agent shell, and a startup guard in front of the entrypoint.
# Built by deploy/shadowbroker/setup-world.sh; never pulled from anywhere but the pinned digest.
FROM ghcr.io/bigbodycobain/shadowbroker-backend@sha256:375f100b9ea3a665911b01ff89696ce9ca4e734162bccd51c924cd18c007fe4c
LABEL org.starlab.world.base="ghcr.io/bigbodycobain/shadowbroker-backend@sha256:375f100b9ea3a665911b01ff89696ce9ca4e734162bccd51c924cd18c007fe4c"
USER root
# No Tor at all: no onion service, no Reticulum-over-Tor, and nothing (setting, admin route, agent command) can start it.
RUN dpkg --purge tor tor-geoipdb torsocks 2>/dev/null || dpkg --purge tor tor-geoipdb 2>/dev/null || dpkg --purge tor; \
    rm -f /usr/bin/tor /usr/sbin/tor /usr/bin/tor-* /usr/sbin/tor-* /usr/bin/torify; \
    if command -v tor || find / -xdev \( -name tor -o -name 'tor.real' \) -type f -perm -u+x 2>/dev/null | grep -q .; then \
      echo "tor is still in the image" >&2; exit 1; fi
# No Wormhole child (the same app in mesh-only mode on 127.0.0.1:8787): without its script, upstream's own
# _installed() check makes every start path return "Wormhole runtime is not installed." (wormhole_supervisor.py).
RUN rm -f /app/wormhole_server.py
COPY patch_backend.py starlab-guard.sh /opt/starlab/
# No agent shell: patch_backend.py empties its router, then its modules go, and the build fails if any route is left.
RUN python3 /opt/starlab/patch_backend.py /app && rm -rf /app/__pycache__ \
    && rm -f /app/routers/agent_shell.py /app/services/agent_shell_settings.py /app/services/agent_shell_ws_token.py \
    && if grep -rqE '"/api/agent-shell|routers\.agent_shell"' /app/main.py /app/routers; then \
         echo "the agent shell is still in the image" >&2; exit 1; fi \
    && chmod 0555 /opt/starlab/starlab-guard.sh \
    && chown -R root:root /app && chmod -R go-w /app \
    && mkdir -p /app/data && chown 1001:65534 /app/data
USER backenduser
ENTRYPOINT ["/opt/starlab/starlab-guard.sh", "/app/docker-entrypoint.sh"]
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-keep-alive", "120"]
