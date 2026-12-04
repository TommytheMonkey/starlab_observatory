"""deploy/access: the Starlab lockdown script and its TOML editor."""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import tomllib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy" / "access"))
import toml_set  # noqa: E402

SCRIPT = (ROOT / "deploy" / "access" / "lockdown-starlab.sh").read_text()

LIVE_LIKE = """# Starlab
[site]
name = "Starlab Observatory"
host = "observatory"            # the site's name, not the listen address

[broker]
host = "0.0.0.0"                 # 0.0.0.0 = every network
port = 8751
allowed_clients = ["private"]
receivers = [
  "OBS-R05",
  "OBS-R08",
]
token_file = "/data/starlab/secrets/broker.token"

[brain]
url = "https://monkeybrain.example.ts.net:8444"
"""

LOCK = {"broker.host": "127.0.0.1", "broker.serve_socket": "/run/starlab/serve.sock",
        "web.allowed_logins": ["tommy@takeoffmonkey.com"]}


def test_lockdown_edit_touches_only_its_keys():
    out = toml_set.apply(LIVE_LIKE, LOCK)
    c = tomllib.loads(out)
    assert c["broker"]["host"] == "127.0.0.1" and c["site"]["host"] == "observatory"
    assert c["broker"]["serve_socket"] == "/run/starlab/serve.sock"
    assert c["web"] == {"allowed_logins": ["tommy@takeoffmonkey.com"]}
    assert c["broker"]["receivers"] == ["OBS-R05", "OBS-R08"] and c["brain"]["url"].endswith(":8444")
    assert "# the site's name, not the listen address" in out and out.startswith("# Starlab\n")
    # the new key sits in [broker], before [brain]
    assert out.index('serve_socket = "/run/starlab/serve.sock"') < out.index("[brain]")
    assert toml_set.apply(out, LOCK) == out                       # a second run changes nothing


def test_existing_web_section_and_multiline_value_are_replaced():
    text = LIVE_LIKE + '\n[web]\nallowed_logins = [\n  "old@example.com",\n]\ntheme = "dark"\n'
    c = tomllib.loads(toml_set.apply(text, LOCK))
    assert c["web"] == {"allowed_logins": ["tommy@takeoffmonkey.com"], "theme": "dark"}


def test_cli_writes_to_stdout_only(tmp_path):
    f = tmp_path / "starlab.toml"
    f.write_text(LIVE_LIKE)
    r = subprocess.run([sys.executable, "-I", str(ROOT / "deploy/access/toml_set.py"), str(f),
                        'broker.host="127.0.0.1"', 'web.allowed_logins=["a@b.c"]'], capture_output=True, text=True)
    assert r.returncode == 0 and tomllib.loads(r.stdout)["broker"]["host"] == "127.0.0.1"
    assert f.read_text() == LIVE_LIKE
    bad = subprocess.run([sys.executable, "-I", str(ROOT / "deploy/access/toml_set.py"), str(f), "nokey=1"],
                         capture_output=True, text=True)
    assert bad.returncode == 1 and "section.key" in bad.stderr


def test_refuses_a_file_that_does_not_parse():
    with pytest.raises(tomllib.TOMLDecodeError):
        toml_set.apply("[broker\nhost = 1\n", LOCK)


def test_script_never_changes_tailscale_config():
    for line in SCRIPT.splitlines():
        code = line.split("#", 1)[0]
        if re.search(r"\btailscale\b", code):
            assert ("serve status --json" in code or code.strip().startswith(("SERVE_ON=", "SERVE_OFF="))
                    or "say " in code or "warn " in code), line


def test_script_order_checks_before_restart_and_rolls_back_on_failure():
    apply = SCRIPT[re.search(r"^# -+ apply$", SCRIPT, re.M).start():]
    i_peers, i_quiet = apply.index("watching 8751"), apply.index("quiet_window 15")
    i_backup, i_restart = apply.index('cp -a "$CONF" "$bak"'), apply.index("systemctl restart starlab.service")
    assert i_peers < i_quiet < i_backup < i_restart
    assert apply.index("verify_local") > i_restart and '"$0" --rollback' in apply
    assert 'put_file "$DROPIN"' in apply[i_quiet:i_restart]          # nothing installed before the checks


def test_dropin_gives_the_socket_its_own_private_directory():
    d = (ROOT / "deploy/access/systemd/serve-socket.conf").read_text()
    assert "RuntimeDirectory=starlab" in d and "RuntimeDirectoryMode=0700" in d
    assert 'SOCK=/run/starlab/serve.sock' in SCRIPT


def test_script_refuses_an_installed_starlab_without_the_login_check_on_enrollment():
    assert 'assert not hasattr(a, "SERVE_OPEN_PATHS")' in SCRIPT
    from aobs.web import access
    assert not hasattr(access, "SERVE_OPEN_PATHS") and hasattr(access, "ServeSocket")


SSH = (ROOT / "deploy" / "access" / "ssh-keys-only.sh").read_text()


def test_ssh_keys_only_checks_everything_before_changing_anything():
    body = SSH[SSH.index("# ---" ):]
    first_write = body.index('echo "$CONTENT" > "$DROPIN"')
    for check in ("authorized_keys", "hop &&", "Accepted password for tommy", "starlab-agent", '[ $fail = 0 ] || die'):
        assert body.index(check) < first_write, check
    # --force waives only the device check
    assert '[ ${#locked[@]} -gt 0 ] && [ "$FORCE" = 0 ] && fail=1' in SSH and SSH.count("FORCE") == 3


def test_ssh_keys_only_arms_the_rollback_before_reloading_and_verifies_after():
    i_test, i_arm = SSH.index("sshd -t ||"), SSH.index('systemd-run -q --unit "$TIMER" --on-active')
    i_reload = SSH.index("act \"reload sshd")
    assert i_test < i_arm < i_reload
    after = SSH[i_reload:]
    assert '[ "$(offered)" = publickey ]' in after and "hop &&" in after and "rollback_now" in after
    assert "DROPIN=/etc/ssh/sshd_config.d/01-" in SSH          # read first: sshd keeps the first value
    assert "PasswordAuthentication no" in SSH and "KbdInteractiveAuthentication no" in SSH
    assert "systemctl restart ssh" not in SSH                    # reload only: open sessions stay
