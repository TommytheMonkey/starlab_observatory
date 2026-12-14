"""Starlab's edits to the pinned ShadowBroker backend (run at image build: python3 patch_backend.py /app).

Each edit must match exactly once, or the build fails: a new upstream digest that moved these lines waits for a
person to look, instead of silently shipping without the edit.

1. Fetch defaults (services/fetchers/_store.py active_layers): the backend polls whatever is on here until a browser
   posts its own set, and the World Watch gate never lets a browser post. Only the World layers stay on.
2. Trains (services/fetchers/trains.py fetch_trains) have no layer and no setting upstream; off unless
   STARLAB_TRAINS_ENABLED=true.
3. OpenSky (services/fetchers/flights.py get_token) posts empty client credentials to its auth server every cycle
   when no account is set; with no client id it now makes no call.
4. Tor lookup (services/tor_hidden_service.py _find_tor_binary) also runs any "tor.exe" found under the data dir;
   with Tor purged from the image it now always returns None, so no route, setting or agent can start Tor.
5. The carrier tracker (main.py start_carrier_tracker(), GDELT news queries every 30 min) has no layer; off unless
   STARLAB_CARRIERS_ENABLED=true.
6. The agent shell (main.py's routers.agent_shell: the UI's "Open Shell" terminal, a PTY running a shell inside the
   backend over the /api/agent-shell/ws WebSocket) is replaced by an empty router, as upstream's own mesh-only mode
   does; the Dockerfile then deletes its modules, so no setting or token can bring it back.
"""
from __future__ import annotations

import pathlib
import re
import sys

# The layers World Watch fetches. Everything else in active_layers is set False.
WORLD_LAYERS = frozenset({
    "flights", "private", "jets", "military", "tracked",   # aircraft (adsb.lol etc.)
    "gps_jamming",                                         # derived from ADS-B NIC/NAC
    "satellites",                                          # CelesTrak, at most daily
    "earthquakes", "weather_alerts", "volcanoes",          # USGS, NWS, Smithsonian
    "kiwisdr",                                             # receiver list, daily
})

TRAINS_OLD = '''def fetch_trains():
    """Fetch trains from all configured sources and merge without duplicates."""
'''
TRAINS_NEW = '''def fetch_trains():
    """Fetch trains from all configured sources and merge without duplicates."""
    import os as _starlab_os
    if _starlab_os.environ.get("STARLAB_TRAINS_ENABLED", "").strip().lower() != "true":
        return  # Starlab: trains off (no upstream toggle)
'''

OPENSKY_OLD = """    def get_token(self):
        if self.token and time.time() < self.expires_at - 60:
            return self.token
"""
OPENSKY_NEW = """    def get_token(self):
        if not self.client_id:
            return None  # Starlab: no OpenSky account, no call
        if self.token and time.time() < self.expires_at - 60:
            return self.token
"""
TORFIND_OLD = """def _find_tor_binary() -> str | None:
    \"\"\"Locate the tor binary on the system, including our bundled install.\"\"\"
"""
TORFIND_NEW = """def _find_tor_binary() -> str | None:
    \"\"\"Locate the tor binary on the system, including our bundled install.\"\"\"
    return None  # Starlab: no Tor in World Watch, ever
"""
CARRIER_OLD = """        # in _scheduler_loop, so we do NOT call it again in the preload thread.
        start_carrier_tracker()
"""
CARRIER_NEW = """        # in _scheduler_loop, so we do NOT call it again in the preload thread.
        if os.environ.get("STARLAB_CARRIERS_ENABLED", "").strip().lower() == "true":  # Starlab: off by default
            start_carrier_tracker()
"""
AGENTSHELL_OLD = """    agent_shell_router = _load_optional_router("routers.agent_shell")
"""
AGENTSHELL_NEW = """    agent_shell_router = APIRouter()  # Starlab: no PTY shell ("Open Shell" terminal), ever
"""


def replace_once(path: pathlib.Path, old: str, new: str) -> None:
    text = path.read_text()
    if text.count(old) != 1:
        raise SystemExit(f"{path}: expected text found {text.count(old)} times, not once")
    path.write_text(text.replace(old, new))


def patch_layers(text: str) -> str:
    start = text.index("active_layers: dict[str, bool] = {\n")
    end = text.index("\n}\n", start)
    if text.count("active_layers: dict[str, bool] = {\n") != 1:
        raise SystemExit("active_layers block is not unique")
    block = text[start:end]
    keys = re.findall(r'^    "([a-z0-9_]+)": (?:True|False),$', block, re.M)
    if len(keys) != block.count("\n") or not keys:
        raise SystemExit("active_layers block has an unexpected shape")
    missing = WORLD_LAYERS - set(keys)
    if missing:
        raise SystemExit(f"World layers missing upstream: {sorted(missing)}")
    new = "active_layers: dict[str, bool] = {\n" + "\n".join(
        f'    "{k}": {k in WORLD_LAYERS},' for k in keys)
    return text[:start] + new + text[end:]


def main(root: str) -> None:
    app = pathlib.Path(root)
    store = app / "services/fetchers/_store.py"
    store.write_text(patch_layers(store.read_text()))
    replace_once(app / "services/fetchers/trains.py", TRAINS_OLD, TRAINS_NEW)
    replace_once(app / "services/fetchers/flights.py", OPENSKY_OLD, OPENSKY_NEW)
    replace_once(app / "services/tor_hidden_service.py", TORFIND_OLD, TORFIND_NEW)
    replace_once(app / "main.py", CARRIER_OLD, CARRIER_NEW)
    replace_once(app / "main.py", AGENTSHELL_OLD, AGENTSHELL_NEW)
    print("patched: layers, trains, opensky, tor lookup, carrier tracker, agent shell")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/app")
