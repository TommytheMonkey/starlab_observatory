"""World Watch (ShadowBroker) S1 deploy: pins, the derived image's edits and startup guard, the locked-down compose
file, the unit's preflight, and the setup/check scripts. The live checks are deploy/shadowbroker/check-world.sh."""
from __future__ import annotations

import copy
import importlib.util
import os
import pathlib
import re
import subprocess

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
SB = ROOT / "deploy/shadowbroker"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


preflight = load("world_preflight", SB / "world_preflight.py")
patcher = load("patch_backend", SB / "image/patch_backend.py")
PINS = preflight.read_pins(str(SB / "PINS"))
COMPOSE = yaml.safe_load((SB / "compose.yml").read_text())
UNIT = (ROOT / "deploy/systemd/starlab-shadowbroker.service").read_text()
SETUP = (SB / "setup-world.sh").read_text()
CHECK = (SB / "check-world.sh").read_text()
GUARD = SB / "image/starlab-guard.sh"
DOCKERFILE = (SB / "image/Dockerfile").read_text()


# ------------------------------------------------------------ pins
def test_everything_uses_the_pinned_digests():
    digest = re.compile(r"@sha256:[0-9a-f]{64}$")
    assert digest.search(PINS["BACKEND"]) and digest.search(PINS["FRONTEND"])
    assert f"FROM {PINS['BACKEND']}\n" in DOCKERFILE
    assert f'org.starlab.world.base="{PINS["BACKEND"]}"' in DOCKERFILE
    assert COMPOSE["services"]["frontend"]["image"] == PINS["FRONTEND"]
    assert COMPOSE["services"]["backend"]["image"] == PINS["LOCAL_BACKEND"]
    assert PINS["VERSION"] in PINS["LOCAL_BACKEND"] and PINS["BACKEND"].split(":")[-1][:8] in PINS["LOCAL_BACKEND"]
    for text in (DOCKERFILE, (SB / "compose.yml").read_text()):
        assert ":latest" not in text


# ------------------------------------------------------------ derived image
def test_image_removes_tor_and_wormhole_and_puts_the_guard_first():
    assert "dpkg --purge tor" in DOCKERFILE and "tor is still in the image" in DOCKERFILE
    assert "rm -f /app/wormhole_server.py" in DOCKERFILE
    assert 'ENTRYPOINT ["/opt/starlab/starlab-guard.sh", "/app/docker-entrypoint.sh"]' in DOCKERFILE
    assert "chown -R root:root /app" in DOCKERFILE and DOCKERFILE.rstrip().splitlines()[-3] == "USER backenduser"


def test_image_has_no_agent_shell():
    """Upstream's "Open Shell" terminal is a PTY shell in the backend over a WebSocket: gone from the image, not only
    blocked at the gate, and the build fails if a route survives."""
    assert "rm -f /app/routers/agent_shell.py /app/services/agent_shell_settings.py" in DOCKERFILE
    assert "the agent shell is still in the image" in DOCKERFILE
    assert DOCKERFILE.index("patch_backend.py /app") < DOCKERFILE.index("rm -f /app/routers/agent_shell.py")
    assert 'agent_shell_router = APIRouter()  # Starlab' in patcher.AGENTSHELL_NEW
    assert "_load_optional_router" not in patcher.AGENTSHELL_NEW


LAYERS = '''x = 1
active_layers: dict[str, bool] = {
    "flights": True,
    "cctv": True,
    "telegram_osint": True,
    "satellites": False,
    "military": True,
    "private": True,
    "jets": True,
    "tracked": True,
    "gps_jamming": True,
    "earthquakes": True,
    "weather_alerts": True,
    "volcanoes": True,
    "kiwisdr": True,
    "global_incidents": True,
}
'''


def test_layer_patch_keeps_only_the_world_layers():
    out = patcher.patch_layers(LAYERS)
    on = set(re.findall(r'"(\w+)": True', out))
    assert on == patcher.WORLD_LAYERS
    assert '"cctv": False' in out and '"telegram_osint": False' in out and '"global_incidents": False' in out
    assert out.startswith("x = 1\n") and out.endswith("}\n")


def test_layer_patch_refuses_a_changed_upstream_block():
    with pytest.raises(SystemExit):
        patcher.patch_layers(LAYERS.replace('    "kiwisdr": True,\n', ""))          # a World layer gone
    with pytest.raises(SystemExit):
        patcher.patch_layers(LAYERS.replace('    "cctv": True,\n', '    "cctv": os.environ.get("X") == "1",\n'))


def test_text_patches_must_match_exactly_once(tmp_path):
    f = tmp_path / "x.py"
    f.write_text("a\nb\n")
    with pytest.raises(SystemExit):
        patcher.replace_once(f, "zzz\n", "y\n")
    f.write_text("a\na\n")
    with pytest.raises(SystemExit):
        patcher.replace_once(f, "a\n", "y\n")


def test_patcher_on_an_upstream_shaped_tree(tmp_path):
    app = tmp_path / "app"
    (app / "services/fetchers").mkdir(parents=True)
    (app / "services/fetchers/_store.py").write_text(LAYERS)
    (app / "services/fetchers/trains.py").write_text("import x\n\n" + patcher.TRAINS_OLD + "    return 1\n")
    (app / "services/fetchers/flights.py").write_text("class C:\n" + patcher.OPENSKY_OLD + "        return 2\n")
    (app / "services/tor_hidden_service.py").write_text(patcher.TORFIND_OLD + "    return '/usr/bin/tor'\n")
    (app / "main.py").write_text("import os\n\ndef f():\n" + patcher.CARRIER_OLD + "else:\n" + patcher.AGENTSHELL_OLD)
    patcher.main(str(app))
    assert "STARLAB_TRAINS_ENABLED" in (app / "services/fetchers/trains.py").read_text()
    assert "if not self.client_id:\n            return None" in (app / "services/fetchers/flights.py").read_text()
    assert "return None  # Starlab: no Tor" in (app / "services/tor_hidden_service.py").read_text()
    assert 'STARLAB_CARRIERS_ENABLED", "").strip().lower() == "true"' in (app / "main.py").read_text()
    main_py = (app / "main.py").read_text()
    assert "agent_shell_router = APIRouter()  # Starlab" in main_py and 'routers.agent_shell"' not in main_py
    with pytest.raises(SystemExit):                       # applying twice finds nothing to patch: refuses
        patcher.main(str(app))


# ------------------------------------------------------------ startup guard
GOOD = {"SHADOWBROKER_LAN_MODE": "1", "SHADOWBROKER_UNTRUSTED_LOOPBACK": "true", "MESH_NODE_MODE": "perimeter",
        "MESH_RNS_ENABLED": "false", "MESH_INFONET_FLEET_JOIN": "false", "OPENCLAW_ACCESS_TIER": "restricted",
        "ADMIN_KEY": "k" * 40}


def guard(env):
    clean = {"PATH": "/usr/bin:/bin"} | env
    return subprocess.run(["sh", str(GUARD), "true"], env=clean, capture_output=True, text=True)


def test_guard_starts_with_the_lockdown_settings():
    assert guard(GOOD).returncode == 0


@pytest.mark.parametrize("key,value", [
    ("SHADOWBROKER_LAN_MODE", None), ("SHADOWBROKER_LAN_MODE", "0"), ("SHADOWBROKER_LAN_MODE", "true"),
    ("SHADOWBROKER_UNTRUSTED_LOOPBACK", None), ("SHADOWBROKER_UNTRUSTED_LOOPBACK", "1"),
    ("MESH_NODE_MODE", "participant"), ("MESH_RNS_ENABLED", None), ("MESH_INFONET_FLEET_JOIN", "true"),
    ("OPENCLAW_ACCESS_TIER", "full"), ("ADMIN_KEY", "short"),
])
def test_guard_refuses_without_each_setting(key, value):
    env = dict(GOOD)
    if value is None:
        env.pop(key)
    else:
        env[key] = value
    r = guard(env)
    assert r.returncode == 78 and "refusing to start" in r.stderr and key in r.stderr


# ------------------------------------------------------------ compose
def as_config():
    """compose.yml shaped like `docker compose config --format json` output, with .env values filled in."""
    cfg = copy.deepcopy(COMPOSE)
    for name, svc in cfg["services"].items():
        env = svc["environment"]
        for k, v in env.items():
            if isinstance(v, str) and v.startswith("${"):
                env[k] = {"ADMIN_KEY": "a" * 48}.get(k, "x" * 48)
        ports = []
        for p in svc.get("ports", []):
            host_ip, published, target = p.split(":")
            ports.append({"host_ip": host_ip, "published": published, "target": int(target)})
        svc["ports"] = ports
        svc["volumes"] = [{"source": v.split(":")[0], "target": v.split(":")[1]} for v in svc.get("volumes", [])]
    return cfg


def test_compose_passes_the_preflight():
    assert preflight.check_config(as_config(), PINS) == []


def test_compose_is_loopback_only_and_hardened():
    for name, svc in COMPOSE["services"].items():
        assert all(p.startswith("127.0.0.1:") for p in svc["ports"]), name
        assert svc["read_only"] is True and svc["cap_drop"] == ["ALL"], name
        assert svc["restart"] == "no" and svc["mem_limit"] and svc["pids_limit"], name
        assert svc["logging"]["options"]["max-size"] == "10m", name
    b = COMPOSE["services"]["backend"]
    assert b["ports"] == ["127.0.0.1:8759:8000"] and COMPOSE["services"]["frontend"]["ports"] == ["127.0.0.1:8758:3000"]
    assert b["mem_limit"] == "3g" and b["memswap_limit"] == "3g" and b["volumes"] == ["/data/shadowbroker:/app/data"]
    assert b["user"] == "${WORLD_UID:?}:${WORLD_GID:?}"
    assert "ADMIN_KEY" not in COMPOSE["services"]["frontend"]["environment"]
    text = (SB / "compose.yml").read_text()
    for forbidden in ("0.0.0.0", "network_mode", "privileged", "MESH_ARTI_ENABLED: \"true\"", "env_file", "SHODAN"):
        assert forbidden not in text, forbidden


@pytest.mark.parametrize("mutate,reason", [
    (lambda c: c["services"]["backend"]["environment"].pop("SHADOWBROKER_LAN_MODE"), "SHADOWBROKER_LAN_MODE"),
    (lambda c: c["services"]["backend"]["environment"].pop("SHADOWBROKER_UNTRUSTED_LOOPBACK"), "UNTRUSTED_LOOPBACK"),
    (lambda c: c["services"]["frontend"]["environment"].update(SHADOWBROKER_LAN_MODE="0"), "frontend: SHADOWBROKER_LAN_MODE"),
    (lambda c: c["services"]["frontend"]["environment"].update(ADMIN_KEY="a" * 48), "frontend: must not receive ADMIN_KEY"),
    (lambda c: c["services"]["backend"]["environment"].update(MESH_NODE_MODE="participant"), "MESH_NODE_MODE"),
    (lambda c: c["services"]["backend"]["environment"].update(SHODAN_API_KEY="x"), "SHODAN_API_KEY"),
    (lambda c: c["services"]["backend"]["ports"][0].update(host_ip="0.0.0.0"), "must bind 127.0.0.1"),
    (lambda c: c["services"]["frontend"]["ports"][0].pop("host_ip"), "must bind 127.0.0.1"),
    (lambda c: c["services"]["backend"].update(read_only=False), "read_only"),
    (lambda c: c["services"]["backend"].update(cap_add=["NET_ADMIN"]), "cap_drop"),
    (lambda c: c["services"]["frontend"].update(image="ghcr.io/bigbodycobain/shadowbroker-frontend:latest"), "pinned"),
    (lambda c: c["services"].update(relay={"environment": {}}), "exactly backend+frontend"),
    (lambda c: c["services"]["backend"].update(volumes=[{"source": "shadowbroker_backend_data", "target": "/app/data"}]),
     "/data/shadowbroker"),
])
def test_preflight_refuses_unsafe_configs(mutate, reason):
    cfg = as_config()
    mutate(cfg)
    bad = preflight.check_config(cfg, PINS)
    assert any(reason in b for b in bad), bad


def test_preflight_cli_exit_codes(tmp_path):
    import json
    (tmp_path / "PINS").write_text((SB / "PINS").read_text())
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(as_config()))
    cfg = as_config()
    cfg["services"]["backend"]["environment"].pop("SHADOWBROKER_UNTRUSTED_LOOPBACK")
    bad.write_text(json.dumps(cfg))
    assert preflight.main(["--dir", str(tmp_path), "--config-json", str(good)]) == 0
    assert preflight.main(["--dir", str(tmp_path), "--config-json", str(bad)]) == 1


def test_preflight_and_guard_agree_on_the_backend_settings():
    guard_text = GUARD.read_text()
    for key in ("SHADOWBROKER_LAN_MODE", "SHADOWBROKER_UNTRUSTED_LOOPBACK", "MESH_NODE_MODE", "MESH_RNS_ENABLED",
                "MESH_INFONET_FLEET_JOIN", "OPENCLAW_ACCESS_TIER"):
        assert key in guard_text and key in preflight.BACKEND_ENV
        assert str(COMPOSE["services"]["backend"]["environment"][key]) == preflight.BACKEND_ENV[key]


# ------------------------------------------------------------ unit and scripts
def test_unit_runs_the_preflight_and_does_not_loop_on_a_guard_refusal():
    assert "ExecStartPre=/usr/bin/python3 -I /opt/starlab-shadowbroker/world_preflight.py" in UNIT
    assert "up --no-build --pull never --abort-on-container-exit --exit-code-from backend" in UNIT
    assert "Restart=on-failure" in UNIT and "RestartPreventExitStatus=78" in UNIT
    assert "WantedBy=multi-user.target" in UNIT


def test_setup_keeps_secrets_out_of_output_and_leaves_other_things_alone():
    assert re.search(r'umask 077; touch "\$OPT/\.env"', SETUP) and 'chmod 600 "$OPT/.env"' in SETUP
    assert "values not shown" in SETUP
    for leak in ("cat \"$OPT/.env\"", "echo \"$ADMIN_KEY", "set -x"):
        assert leak not in SETUP
    for forbidden in ("tailscale serve", "tailscale set", "systemctl restart starlab.service", "docker volume rm",
                      "shadowbroker_backend_data", ":latest"):
        assert forbidden not in SETUP, forbidden
    assert "com.docker.compose.project=shadowbroker" in SETUP                  # refuses while the old install runs
    assert '"$DATA/tor_hidden_service"' in SETUP


def test_check_runs_the_tor_routes_only_on_a_throwaway_backend():
    body = CHECK[CHECK.index('if section routes'):CHECK.index('if section ports')]
    assert "--network none" in body and "world-probe" in body
    for verb in ("POST", "PUT"):
        for line in body.splitlines():
            if line.strip().startswith(f"call {verb}"):
                assert "starlab-world-backend" not in line
    assert "docker exec $B" not in body and "8759" not in body
    for route in ("/api/settings/tor/start", "/api/wormhole/join", "/api/settings/node", "/api/mesh/infonet/swarm/join",
                  "ensure_infonet_ready", "/api/ai/channel/ws"):
        assert route in body, route


def test_check_covers_the_s1_requirements():
    for needle in ("no tor process", "no tor binary", "no Wormhole process", "no tor_hidden_service",
                   "refuses without SHADOWBROKER_LAN_MODE", "refuses without SHADOWBROKER_UNTRUSTED_LOOPBACK",
                   "unit preflight refuses a config without", "refused on", "nothing listens on 3000 or 8000",
                   "From another machine", "only the World layers fetch", "2 GB budget", "frontend never receives ADMIN_KEY"):
        assert needle in CHECK, needle


@pytest.mark.parametrize("script", ["setup-world.sh", "check-world.sh"])
def test_scripts_parse(script):
    assert subprocess.run(["bash", "-n", str(SB / script)]).returncode == 0
    assert os.access(SB / script, os.X_OK)


def test_check_world_tests_the_shell_and_websockets_and_the_live_layers():
    check = (SB / "check-world.sh").read_text()
    assert "sections: install lockdown tor guard routes ports feeds shell gate" in check
    shell = check[check.index("if section shell; then"):check.index("# ---------------------------------------------------------------- view-only gate")]
    for must in ("/app/routers/agent_shell.py", "/api/agent-shell/settings is gone (404)", "no shell WebSocket on 127.0.0.1:8759",
                 "gate, signed in: WebSocket to $p refused", "any Upgrade header refused", "via Serve https:8446",
                 "grep -q ' 101 '"):
        assert must in shell, must
    for layer in ("telegram_osint", "global_incidents", "ukraine_frontline", "correlations", "ai_intel", "ships_cargo"):
        assert layer in check, layer
    for env in ("NEWS_ENABLED", "FINANCIAL_ENABLED", "PREDICTION_MARKETS_ENABLED", "TELEGRAM_OSINT_ENABLED", "MESH_RNS_ENABLED"):
        assert f"{env} " in check or f"{env}\n" in check or f" {env}" in check, env
    assert "outbound only to https (443) and http (80)" in check


@pytest.mark.parametrize("script", ["setup-world.sh", "check-world.sh"])
def test_inline_python_compiles(script):
    """Every single-quoted `python -c '...'` body must be valid Python as the shell passes it (check-world's session
    cookie used \\"session\\" inside an f-string expression: a SyntaxError on every Python, so every signed-in gate
    check got 401). Bodies inside a double-quoted `sh -c "..."` are skipped: that shell unescapes them first."""
    text = (SB / script).read_text()
    found = 0
    for m in re.finditer(r"python3?(?: -I)? -c '([^']*)'", text):
        line = text[text.rfind("\n", 0, m.start()) + 1:m.start()]
        if 'sh -c "' in line:
            continue
        compile(m.group(1), f"{script}:{text.count(chr(10), 0, m.start()) + 1}", "exec")
        found += 1
    assert found


def test_check_world_mints_the_session_cookie_once():
    assert CHECK.count('sign(c, "session", e)') == 1
    assert CHECK.count("$(session_cookie)") == 2
